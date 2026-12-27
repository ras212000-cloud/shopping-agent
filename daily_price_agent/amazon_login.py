"""Open a visible browser window with the agent's browser profile so you can
sign in to Amazon.in once (including OTP).

The cookies stay in the local browser-profile folder, which is the same profile
the price checkers use for live Amazon prices (including Amazon Fresh once
signed in).

Usage:
  python amazon_login.py                    # opens Amazon.in sign-in
  python amazon_login.py --url https://www.amazon.in/fresh

On Android/Termux use the helper instead (needs Termux:X11):
  bash termux_amazon_login.sh

Close the browser window when you are done. Stop the server first if it is
running (`Ctrl+C` in its window), because Chrome locks the profile folder.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

import config

BASE = Path(__file__).resolve().parent
# Local-only profile dir (see config.py); migrated out of the OneDrive repo.
PROFILE_DIR = config.PROFILE_DIR

LAUNCH_ARGS = [
    "--disable-blink-features=AutomationControlled",
    "--no-first-run",
    "--no-default-browser-check",
    "--mute-audio",
]


def _is_signed_in(page) -> bool:
    try:
        if "amazon." not in ((page.url or "").lower()):
            return False
        txt = page.inner_text("#nav-link-accountList-nav-line-1", timeout=1000)
        low = txt.strip().lower()
        return "hello" in low and "sign in" not in low
    except Exception:
        return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--url",
        default="https://www.amazon.in/gp/css/order-history",
        help="Amazon page to open (order-history forces the sign-in page)",
    )
    args = ap.parse_args()

    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        print(f"Playwright is not installed: {exc}")
        print("Run: pip install -r requirements.txt")
        return 1

    data_dir = config.ensure_profile_dir()
    if config.IS_TERMUX and not os.environ.get("DISPLAY"):
        print("Termux needs a local X display for the interactive Amazon sign-in.")
        print("1. Install the Termux:X11 app APK from")
        print("   https://github.com/termux/termux-x11/releases/tag/nightly")
        print("2. Run this in Termux:")
        print("     bash ~/shopping-agent/daily_price_agent/termux_amazon_login.sh")
        return 1

    with sync_playwright() as p:
        if config.IS_TERMUX:
            launch_kwargs = dict(
                user_data_dir=str(PROFILE_DIR),
                headless=False,
                viewport={"width": 1280, "height": 900},
                chromium_sandbox=False,
                args=LAUNCH_ARGS + config.TERMUX_CHROMIUM_FLAGS,
                user_agent=config.USER_AGENT,
                locale="en-IN",
            )
        else:
            launch_kwargs = dict(
                user_data_dir=str(PROFILE_DIR),
                channel="chrome",
                headless=False,
                viewport={"width": 1280, "height": 900},
                chromium_sandbox=True,
                args=LAUNCH_ARGS,
            )
        try:
            ctx = p.chromium.launch_persistent_context(**launch_kwargs)
        except Exception as exc:
            print("Could not open the browser with the agent profile.")
            print(f"The server or another browser may still be using {data_dir}.")
            print(f"Details: {str(exc)[:400]}")
            return 1

        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            page.goto(args.url, wait_until="domcontentloaded", timeout=45000)
        except Exception as exc:
            print(f"Navigation warning: {str(exc)[:200]}")

        print("=" * 62, flush=True)
        print("  Browser window opened.", flush=True)
        print("  1. Sign in to Amazon.in in that window (OTP if asked).", flush=True)
        print("  2. When done, CLOSE the browser window.", flush=True)
        print(f"  The login stays saved in {PROFILE_DIR} for the agent.", flush=True)
        print("=" * 62, flush=True)

        last_signed_in = False
        try:
            while True:
                try:
                    pages = [pg for pg in ctx.pages if not pg.is_closed()]
                except Exception:
                    break  # context closed (window closed)
                if not pages:
                    break
                signed_in = any(_is_signed_in(pg) for pg in pages)
                if signed_in and not last_signed_in:
                    print(
                        "Signed-in detected. You can close the Chrome window now.",
                        flush=True,
                    )
                last_signed_in = signed_in
                time.sleep(2)
        except KeyboardInterrupt:
            pass
        finally:
            try:
                ctx.close()
            except Exception:
                pass

        if last_signed_in:
            print(f"Done: Amazon login saved in {PROFILE_DIR}.", flush=True)
        else:
            print("Window closed. (No signed-in Amazon session was detected.)", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
