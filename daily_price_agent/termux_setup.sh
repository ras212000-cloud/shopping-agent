#!/data/data/com.termux/files/usr/bin/bash
# One-time (and safe to re-run) setup for running the shopping agent on an
# always-on Android phone inside Termux.
#
# Usage (inside Termux):
#   bash ~/termux_setup.sh
#
# What it does:
#   - installs Termux packages (Python, Git, GitHub CLI, Chromium, Playwright)
#   - clones/updates the repository
#   - signs in to GitHub (device flow) so the phone can push to gh-pages
#   - stores PAGE_PASSPHRASE in the gitignored daily_price_agent/.env and
#     decrypts the watchlist (so a wrong passphrase fails immediately)
#   - tests headless Chromium
#   - schedules daily home_publish.py via cronie (default 11:30 local time)
#   - creates a Termux:Boot script for auto-start after a reboot
set -euo pipefail

PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"
export PATH="$PREFIX/bin:$PATH"
HOME="${HOME:-/data/data/com.termux/files/home}"

if [ ! -d "$PREFIX" ] || { [ -z "${TERMUX_VERSION:-}" ] && [ ! -d /data/data/com.termux/files/usr ]; }; then
  echo "This script must be run inside Termux on Android." >&2
  exit 1
fi

REPO_URL="${REPO_URL:-https://github.com/ras212000-cloud/shopping-agent.git}"
REPO_SLUG="${REPO_SLUG:-ras212000-cloud/shopping-agent}"
REPO_DIR="${REPO_DIR:-$HOME/shopping-agent}"
CRON_SCHEDULE="${PUBLISH_CRON_SCHEDULE:-30 11 * * *}"

echo "============================================================"
echo " Shopping agent - Termux setup"
echo "============================================================"
echo
echo "== Step 1/7: Install Termux packages =="
echo "First run downloads Chromium and Playwright (~500 MB). Use Wi-Fi."
echo "This can take several minutes."
export DEBIAN_FRONTEND=noninteractive
pkg update -y
pkg upgrade -y
pkg install -y x11-repo
pkg update -y
pkg install -y \
  python python-pip git gh nodejs-lts \
  chromium playwright python-playwright python-cryptography \
  cronie termux-x11-nightly

echo
echo "== Step 2/7: Get the repository =="
if [ ! -d "$REPO_DIR/.git" ]; then
  git clone "$REPO_URL" "$REPO_DIR"
else
  git -C "$REPO_DIR" fetch origin main
  git -C "$REPO_DIR" checkout main
  git -C "$REPO_DIR" pull --ff-only origin main
fi
AGENT_DIR="$REPO_DIR/daily_price_agent"
WATCH_ENC="$REPO_DIR/shopping_agent/output/watchlist_all.json.enc"
WATCH_PLAIN="$REPO_DIR/shopping_agent/output/watchlist_all.json"
ENV_FILE="$AGENT_DIR/.env"
if [ ! -f "$WATCH_ENC" ]; then
  echo "Encrypted watchlist not found at $WATCH_ENC" >&2
  exit 1
fi

echo
echo "== Step 3/7: Install Python libraries =="
python -m pip install --no-cache-dir -r "$AGENT_DIR/requirements-termux.txt"

echo
echo "== Step 4/7: GitHub login (needed to publish to GitHub Pages) =="
if ! gh auth status -h github.com >/dev/null 2>&1; then
  echo "Sign in as the GitHub account that owns $REPO_SLUG."
  echo "gh prints a one-time code: open https://github.com/login/device and enter it."
  echo
  gh auth login --hostname github.com --git-protocol https --web
  echo
fi
gh auth setup-git
PUSH_OK="$(gh api "repos/$REPO_SLUG" --jq '.permissions.push' 2>/dev/null || true)"
if [ "$PUSH_OK" != "true" ]; then
  echo "This GitHub account cannot push to $REPO_SLUG." >&2
  echo "Log in with the repository owner account and run the setup again." >&2
  exit 1
fi
echo "GitHub push access: OK"

echo
echo "== Step 5/7: Passphrase and watchlist =="
validate_passphrase() {
  local candidate="$1"
  (cd "$AGENT_DIR" && PAGE_PASSPHRASE="$candidate" \
    python secure_watchlist.py decrypt "$WATCH_ENC" "$WATCH_PLAIN" >/dev/null 2>&1)
}

update_env_file() {
  ENV_PASSPHRASE="$1" python - "$ENV_FILE" <<'PY'
import os
import sys
from pathlib import Path

path = Path(sys.argv[1])
passphrase = os.environ.pop("ENV_PASSPHRASE")
lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
out, found = [], False
for line in lines:
    if line.strip().startswith("PAGE_PASSPHRASE="):
        if not found:
            out.append("PAGE_PASSPHRASE=" + passphrase)
            found = True
    else:
        out.append(line)
if not found:
    out.append("PAGE_PASSPHRASE=" + passphrase)
existing = {
    line.split("=", 1)[0].strip()
    for line in out
    if "=" in line and not line.lstrip().startswith("#")
}
# Phones have less RAM and Android limits child processes, so run one Amazon
# headless page and one Blinkit browser worker by default. Tune in .env later
# if the phone handles more.
for key, value in (("BROWSER_CONCURRENCY", "1"), ("BLINKIT_WORKERS", "1")):
    if key not in existing:
        out.append(f"{key}={value}")
path.parent.mkdir(parents=True, exist_ok=True)
tmp = path.with_name(path.name + ".tmp")
tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
os.replace(tmp, path)
PY
  chmod 600 "$ENV_FILE"
}

EXISTING_PASS=""
if [ -f "$ENV_FILE" ]; then
  EXISTING_PASS="$(grep -E '^PAGE_PASSPHRASE=' "$ENV_FILE" 2>/dev/null | tail -n 1 | cut -d= -f2- | tr -d '\r')"
  case "$EXISTING_PASS" in
    \"*\") EXISTING_PASS="${EXISTING_PASS#\"}"; EXISTING_PASS="${EXISTING_PASS%\"}" ;;
    \'*\') EXISTING_PASS="${EXISTING_PASS#\'}"; EXISTING_PASS="${EXISTING_PASS%\'}" ;;
  esac
fi

PASS=""
if [ -n "$EXISTING_PASS" ] && validate_passphrase "$EXISTING_PASS"; then
  PASS="$EXISTING_PASS"
  echo "Using PAGE_PASSPHRASE from $ENV_FILE and decrypting the watchlist: OK"
else
  if [ -n "$EXISTING_PASS" ]; then
    echo "The saved passphrase did not decrypt the watchlist; please enter it again."
  fi
  for _attempt in 1 2 3; do
    read -r -s -p "Enter PAGE_PASSPHRASE (same passphrase as the app): " CANDIDATE
    echo
    if [ -n "$CANDIDATE" ] && validate_passphrase "$CANDIDATE"; then
      PASS="$CANDIDATE"
      break
    fi
    echo "That passphrase did not decrypt the watchlist. Try again."
  done
  if [ -z "$PASS" ]; then
    echo "Too many attempts. Re-run the setup when you have the passphrase." >&2
    exit 1
  fi
  echo "Passphrase verified and watchlist decrypted: OK"
fi
update_env_file "$PASS"
chmod 600 "$WATCH_PLAIN" 2>/dev/null || true
echo "Saved settings to $ENV_FILE (gitignored): PAGE_PASSPHRASE plus phone-safe browser defaults"

echo
echo "== Step 6/7: Test headless Chromium =="
(
  cd "$AGENT_DIR"
  python - <<'PY'
import sys
sys.path.insert(0, ".")
import config
from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.launch(
        headless=True,
        chromium_sandbox=False,
        args=config.TERMUX_CHROMIUM_FLAGS,
    )
    page = browser.new_page()
    page.set_content("<html><head><title>ok</title></head><body>ok</body></html>")
    assert page.title() == "ok", page.title()
    browser.close()
print("Headless Chromium smoke test: OK")
PY
)

echo
echo "== Step 7/7: Daily schedule and boot script =="
mkdir -p "$AGENT_DIR/output"
RUNNER="$HOME/.termux/shopping-agent-daily.sh"
mkdir -p "$HOME/.termux"
mkdir -p "$PREFIX/tmp"
cat > "$RUNNER" <<EOF
#!/data/data/com.termux/files/usr/bin/bash
# Generated by termux_setup.sh - runs the daily refresh + publish from cron.
export HOME="$HOME"
export PREFIX="$PREFIX"
export PATH="$PREFIX/bin:/system/bin:/system/xbin"
export TMPDIR="$PREFIX/tmp"
export LANG="en_US.UTF-8"
export ANDROID_ROOT="/system"
export ANDROID_DATA="/data"
export PYTHONUNBUFFERED=1
export PYTHONUTF8=1
cd "$AGENT_DIR" || exit 1
mkdir -p output "$PREFIX/tmp"
if pgrep -f 'python.*home_publish\.py' >/dev/null 2>&1; then
  echo "skipping: another home_publish.py is already running" >> output/home_publish.log
  exit 0
fi
termux-wake-lock 2>/dev/null || true
exec "$PREFIX/bin/python" home_publish.py >> output/home_publish.log 2>&1
EOF
chmod 700 "$RUNNER"

CRON_LINE="$CRON_SCHEDULE $RUNNER # shopping-agent-daily"
TMP_CRON="$(mktemp)"
{
  echo "SHELL=$PREFIX/bin/bash"
  echo "PATH=$PREFIX/bin:/system/bin:/system/xbin"
  echo "HOME=$HOME"
  crontab -l 2>/dev/null | grep -v 'shopping-agent-daily' | grep -vE '^(SHELL|PATH|HOME)=' || true
  echo "$CRON_LINE"
} > "$TMP_CRON"
crontab "$TMP_CRON"
rm -f "$TMP_CRON"

if ! pgrep -x crond >/dev/null 2>&1; then
  crond
  sleep 1
fi
termux-wake-lock 2>/dev/null || true
if pgrep -x crond >/dev/null 2>&1; then
  echo "crond running: OK"
else
  echo "Warning: crond is not running; scheduled runs will not start until it is started." >&2
fi

mkdir -p "$HOME/.termux/boot"
cat > "$HOME/.termux/boot/start-shopping-agent.sh" <<EOF
#!/data/data/com.termux/files/usr/bin/sh
export HOME="$HOME"
export PREFIX="$PREFIX"
export PATH="$PREFIX/bin:/system/bin:/system/xbin"
termux-wake-lock
sleep 10
crond
EOF
chmod 700 "$HOME/.termux/boot/start-shopping-agent.sh"

echo
echo "============================================================"
echo " Setup complete."
echo "============================================================"
echo "Daily refresh + publish schedule (phone local time): $CRON_SCHEDULE"
echo "Schedule saved in crontab; crond is running now."
echo
echo "Run the first full refresh + publish now (takes 15-45 min; keep Termux open):"
echo "  termux-wake-lock"
echo "  cd $AGENT_DIR"
echo "  python home_publish.py"
echo
echo "Follow the scheduled-run log later with:"
echo "  tail -f $AGENT_DIR/output/home_publish.log"
echo
echo "Android tips:"
echo "  - Keep the phone charging; disable battery optimization for Termux"
echo "    (Settings > Apps > Termux > Battery > Unrestricted)."
echo "  - Install the Termux:Boot app from F-Droid and open it once so crond"
echo "    starts automatically after a reboot."
echo "  - Android 12+: disable child-process restrictions for Termux if your"
echo "    phone has Developer options > 'Disable child process restrictions'"
echo "    (prevents Android killing Chromium helpers)."
echo "  - For Amazon Fresh live prices, sign in once with Termux:X11:"
echo "    bash $AGENT_DIR/termux_amazon_login.sh"
echo "    (Install the Termux:X11 app APK first; see README.)"
