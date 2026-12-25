"""Encrypt / decrypt the frequent-buy watchlist for a public GitHub repository.

A public repo is required for free GitHub Pages. The page's data is encrypted
too, but the workflow also needs the watchlist to run: commit only the encrypted
file (`watchlist_all.json.enc`) and let the workflow decrypt it with the
PAGE_PASSPHRASE repository secret.

Usage:
  python secure_watchlist.py encrypt ../shopping_agent/output/watchlist_all.json ../shopping_agent/output/watchlist_all.json.enc
  python secure_watchlist.py decrypt ../shopping_agent/output/watchlist_all.json.enc ../shopping_agent/output/watchlist_all.json

Passphrase: --passphrase, the PAGE_PASSPHRASE environment variable, or a prompt.
Use the same passphrase as the page (PAGE_PASSPHRASE).
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from pathlib import Path

from secure_data import MIN_PASSPHRASE, decrypt_bytes, encrypt_bytes


def resolve_passphrase(explicit: str | None, confirm: bool) -> str:
    passphrase = explicit or os.environ.get("PAGE_PASSPHRASE", "")
    if not passphrase:
        passphrase = getpass.getpass("Passphrase: ")
        if confirm:
            again = getpass.getpass("Repeat passphrase: ")
            if passphrase != again:
                raise SystemExit("Passphrases do not match.")
    if len(passphrase) < MIN_PASSPHRASE:
        raise SystemExit(f"Use a passphrase of at least {MIN_PASSPHRASE} characters.")
    return passphrase


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Encrypt/decrypt the shopping watchlist.")
    ap.add_argument("mode", choices=["encrypt", "decrypt"])
    ap.add_argument("source", type=Path, help="input file")
    ap.add_argument("target", type=Path, help="output file")
    ap.add_argument("--passphrase", help="passphrase (or set PAGE_PASSPHRASE)")
    args = ap.parse_args(argv)

    if not args.source.exists():
        raise SystemExit(f"Input file not found: {args.source}")

    passphrase = resolve_passphrase(args.passphrase, confirm=args.mode == "encrypt")

    if args.mode == "encrypt":
        plain = args.source.read_bytes()
        try:
            json.loads(plain.decode("utf-8"))
        except Exception:
            raise SystemExit("Refusing to encrypt: the input is not valid JSON.")
        envelope = encrypt_bytes(plain, passphrase)
        args.target.parent.mkdir(parents=True, exist_ok=True)
        args.target.write_text(json.dumps(envelope), encoding="utf-8")
        # Sanity check: immediately decrypt what we wrote.
        if decrypt_bytes(json.loads(args.target.read_text(encoding="utf-8")), passphrase) != plain:
            args.target.unlink(missing_ok=True)
            raise SystemExit("Encryption check failed; output removed.")
        print(f"Encrypted {args.source} -> {args.target} ({args.target.stat().st_size:,} bytes)")
        print("Commit the .enc file. Keep the plain file out of git.")
    else:
        try:
            blob = json.loads(args.source.read_text(encoding="utf-8"))
            plain = decrypt_bytes(blob, passphrase)
            json.loads(plain.decode("utf-8"))
        except ValueError as exc:
            raise SystemExit(f"Cannot decrypt: {exc}")
        args.target.parent.mkdir(parents=True, exist_ok=True)
        args.target.write_bytes(plain)
        print(f"Decrypted {args.source} -> {args.target} ({args.target.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main(sys.argv[1:])
