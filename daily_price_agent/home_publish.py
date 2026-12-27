"""Run the daily price check on this always-on home device and publish the
encrypted shopping PWA to the repository's ``gh-pages`` branch.

Why this exists
---------------
GitHub's cloud runners use datacenter IPs: Blinkit blocks them, Amazon starts
logged out, and Instamart's WAF sometimes trips. Running the same agent on a
device at home (residential IP + a one-time Amazon login) gives full live
prices. The phone only opens the same GitHub Pages link; it never talks to this
device directly.

What it does
------------
1. Loads local settings from ``daily_price_agent/.env`` (gitignored), including
   ``PAGE_PASSPHRASE``.
2. Decrypts ``../shopping_agent/output/watchlist_all.json.enc`` with the same
   passphrase into the gitignored plain watchlist, so a fresh clone on an
   Android phone (Termux) works without copying files from a PC.
3. Runs ``main.py --email`` to refresh prices (unless ``--skip-refresh``).
4. Runs ``build_shopping_page.py`` to write the encrypted PWA files.
5. Refuses to publish unless the generated page is encrypted.
6. Force-pushes a single-commit site (``index.html``, manifest, service worker,
   icons) to the ``gh-pages`` branch. GitHub Pages serves that branch.

On Android, run this inside Termux (see README.md and termux_setup.sh).

Usage
-----
    python home_publish.py                   # refresh + build + publish
    python home_publish.py --skip-refresh    # republish current prices.json
    python home_publish.py --no-push         # refresh + build, don't push

Auth: run ``git push`` once manually (or ``gh auth setup-git`` / SSH deploy
key) so this device has permission to push to the repository. The script uses
the ``origin`` remote URL (or ``--remote`` / ``PUBLISH_REMOTE``).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"
DEFAULT_ENV_FILE = BASE_DIR / ".env"
SITE_FILES = ("manifest.webmanifest", "sw.js")
SITE_ICON_DIR = "icons"


def load_env_file(path: Path) -> None:
    """Load KEY=VALUE lines into os.environ without overriding existing vars."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            os.environ.setdefault(key, value)


def ensure_watchlist(
    passphrase: str,
    plain: Path | None = None,
    encrypted: Path | None = None,
) -> Path:
    """Make the plain watchlist available on a fresh clone (e.g. Termux).

    Only the encrypted ``watchlist_all.json.enc`` is committed. Whenever it is
    present, decrypt it with PAGE_PASSPHRASE so the local plain file matches the
    latest watchlist. A wrong passphrase fails immediately, before the long
    price check starts.
    """
    watch_dir = BASE_DIR.parent / "shopping_agent" / "output"
    plain = plain or (watch_dir / "watchlist_all.json")
    encrypted = encrypted or (watch_dir / "watchlist_all.json.enc")

    if encrypted.exists():
        from secure_data import decrypt_bytes

        try:
            blob = json.loads(encrypted.read_text(encoding="utf-8"))
            raw = decrypt_bytes(blob, passphrase)
            json.loads(raw.decode("utf-8"))
        except ValueError as exc:
            raise SystemExit(
                f"Cannot decrypt {encrypted} with PAGE_PASSPHRASE: {exc}. "
                "Use the same passphrase that unlocks the shopping app."
            )
        except Exception as exc:
            raise SystemExit(f"Cannot read encrypted watchlist {encrypted}: {exc}")
        plain.parent.mkdir(parents=True, exist_ok=True)
        plain.write_bytes(raw)
        try:
            os.chmod(plain, 0o600)
        except OSError:
            pass
        print(f"Decrypted watchlist -> {plain} ({len(raw):,} bytes)", flush=True)
        return plain

    if not plain.exists() or plain.stat().st_size == 0:
        raise SystemExit(
            f"Missing watchlist: neither {plain} nor {encrypted} exists."
        )
    return plain


def run(cmd: list[str], *, cwd: Path, env: dict[str, str], label: str) -> None:
    print(f"\n== {label} ==", flush=True)
    print("$ " + " ".join(cmd), flush=True)
    result = subprocess.run(cmd, cwd=str(cwd), env=env)
    if result.returncode != 0:
        raise SystemExit(f"{label} failed with exit code {result.returncode}")


def _git_output(args: list[str], cwd: Path) -> str:
    try:
        p = subprocess.run(
            ["git", *args], cwd=str(cwd), capture_output=True, text=True, check=False
        )
    except FileNotFoundError:
        return ""
    return (p.stdout or "").strip() if p.returncode == 0 else ""


def git_remote_url(project_root: Path, explicit: str | None) -> str:
    if explicit:
        return explicit
    env_remote = os.environ.get("PUBLISH_REMOTE", "").strip()
    if env_remote:
        return env_remote
    url = _git_output(["remote", "get-url", "origin"], project_root)
    if not url:
        # Running from a copied folder without a .git directory? Fall back to
        # the public repo URL if it is the project origin.
        url = "https://github.com/ras212000-cloud/shopping-agent.git"
    return url


def git_identity(project_root: Path) -> tuple[str, str]:
    name = os.environ.get("PUBLISH_GIT_NAME") or _git_output(
        ["config", "--get", "user.name"], project_root
    ) or "Shopping Agent"
    email = os.environ.get("PUBLISH_GIT_EMAIL") or _git_output(
        ["config", "--get", "user.email"], project_root
    ) or "shopping-agent@users.noreply.github.com"
    return name, email


def verify_encrypted_page(path: Path) -> None:
    if not path.exists():
        raise SystemExit(f"Generated page missing: {path}")
    html = path.read_text(encoding="utf-8", errors="replace")
    if '<script id="ENC"' not in html or '<script id="DATA"' in html:
        raise SystemExit(
            "Refusing to publish: shopping_page.html is not encrypted. "
            "Check PAGE_PASSPHRASE in daily_price_agent/.env."
        )


def publish_site(project_root: Path, output_dir: Path, remote: str, branch: str) -> None:
    required = [output_dir / "shopping_page.html"]
    required += [output_dir / name for name in SITE_FILES]
    icon_dir = output_dir / SITE_ICON_DIR
    if not icon_dir.is_dir():
        required.append(icon_dir)
    missing = [str(p) for p in required if not p.exists()]
    if missing:
        raise SystemExit("Missing built PWA files: " + ", ".join(missing))

    name, email = git_identity(project_root)
    tmp = Path(tempfile.mkdtemp(prefix="shopping-site-"))
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        run(["git", "init"], cwd=tmp, env=env, label="Init publish repo")
        run(["git", "symbolic-ref", "HEAD", f"refs/heads/{branch}"], cwd=tmp, env=env,
            label="Set publish branch")
        shutil.copy2(output_dir / "shopping_page.html", tmp / "index.html")
        for filename in SITE_FILES:
            shutil.copy2(output_dir / filename, tmp / filename)
        shutil.copytree(icon_dir, tmp / SITE_ICON_DIR)
        (tmp / ".nojekyll").write_text("", encoding="utf-8")

        run(["git", "add", "-A"], cwd=tmp, env=env, label="Stage site files")
        run(
            ["git", "-c", f"user.name={name}", "-c", f"user.email={email}",
             "commit", "-m", "Publish daily encrypted deals snapshot"],
            cwd=tmp, env=env, label="Commit site",
        )
        run(["git", "remote", "add", "origin", remote], cwd=tmp, env=env,
            label="Add publish remote")
        run(
            ["git", "push", "--force", "origin", f"HEAD:refs/heads/{branch}"],
            cwd=tmp, env=env, label=f"Force-push site to {branch}",
        )
        print(
            f"\nPublished site to {branch}. Keep GitHub Pages source set to "
            f"branch '{branch}' / (root).",
            flush=True,
        )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--skip-refresh", action="store_true",
                    help="Reuse existing output/prices.json instead of re-checking prices")
    ap.add_argument("--no-push", action="store_true",
                    help="Refresh and build only; do not push to GitHub")
    ap.add_argument("--env-file", type=Path, default=DEFAULT_ENV_FILE,
                    help="Local .env file with PAGE_PASSPHRASE and optional settings")
    ap.add_argument("--remote", default=None,
                    help="Git remote URL to push to (default: origin remote)")
    ap.add_argument("--branch", default=os.environ.get("PUBLISH_BRANCH", "gh-pages"),
                    help="GitHub Pages branch (default: gh-pages)")
    args = ap.parse_args()

    load_env_file(args.env_file)
    passphrase = os.environ.get("PAGE_PASSPHRASE", "").strip()
    if not passphrase:
        raise SystemExit(
            f"PAGE_PASSPHRASE is not set. Add it to {args.env_file} "
            "(gitignored) or set the environment variable."
        )

    project_root = BASE_DIR.parent
    env = dict(os.environ)
    env["PAGE_PASSPHRASE"] = passphrase

    ensure_watchlist(passphrase)

    if not args.skip_refresh:
        run([sys.executable, str(BASE_DIR / "main.py"), "--email"],
            cwd=BASE_DIR, env=env, label="Check live prices")
    else:
        print("Skipping price refresh; using existing output/prices.json", flush=True)

    if not (OUTPUT_DIR / "prices.json").exists():
        raise SystemExit("output/prices.json is missing; run without --skip-refresh first.")

    run([sys.executable, str(BASE_DIR / "build_shopping_page.py")],
        cwd=BASE_DIR, env=env, label="Build encrypted shopping PWA")

    page = OUTPUT_DIR / "shopping_page.html"
    verify_encrypted_page(page)
    print(f"Encrypted page verified: {page} ({page.stat().st_size:,} bytes)", flush=True)

    if args.no_push:
        print("--no-push set; not publishing.", flush=True)
        return 0

    remote = git_remote_url(project_root, args.remote)
    publish_site(project_root, OUTPUT_DIR, remote, args.branch)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        raise SystemExit(130)
