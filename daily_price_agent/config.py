"""Configuration for the daily price-check agent.

Values come from environment variables / .env (GitHub Actions: repository secrets).
No credentials are hardcoded.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"


def is_termux() -> bool:
    """True when running inside Termux on Android (native, not proot)."""
    if os.environ.get("TERMUX_VERSION") or "com.termux" in os.environ.get("PREFIX", ""):
        return True
    if sys.platform.startswith("android"):
        return True
    return Path("/data/data/com.termux/files/usr").is_dir()


IS_TERMUX = is_termux()

# Chromium flags needed by Termux's Chromium build (no usable sandbox, small /dev/shm).
TERMUX_CHROMIUM_FLAGS = ["--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage"]

# The headless-browser profile holds the Amazon session cookies. Keep it on
# this PC (LocalAppData), NOT in OneDrive/Documents: cloud-synced browser
# profiles leak session cookies into backups and can be corrupted by sync.
LEGACY_PROFILE_DIR = BASE_DIR / ".browser_profile"


def _local_appdata() -> Path:
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"])
    return Path.home() / ".local" / "share"


PROFILE_DIR = _local_appdata() / "daily_price_agent" / "browser_profile"


def ensure_profile_dir() -> Path:
    """Return the local browser-profile dir, migrating the old in-repo one once."""
    if not PROFILE_DIR.exists() and LEGACY_PROFILE_DIR.exists():
        PROFILE_DIR.parent.mkdir(parents=True, exist_ok=True)
        try:
            LEGACY_PROFILE_DIR.rename(PROFILE_DIR)
        except OSError:
            import shutil

            shutil.copytree(LEGACY_PROFILE_DIR, PROFILE_DIR, dirs_exist_ok=True)
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    return PROFILE_DIR
# Unified watchlist (Amazon + Flipkart + Minutes purchase history; Blinkit and
# Instamart are matched from their live catalogues), built by build_all_watchlist.py
WATCHLIST_PATH = BASE_DIR.parent / "shopping_agent" / "output" / "watchlist_all.json"
# Legacy fallback (Amazon only) if the unified file has not been generated yet
WATCHLIST_FALLBACK = BASE_DIR.parent / "shopping_agent" / "output" / "watchlist.json"

def _env_bool(name: str, default: bool = True) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off")


# Delivery location for availability + quick-commerce pricing
PINCODE = os.environ.get("PINCODE", "122011")
CITY = os.environ.get("CITY", "Gurgaon")
STATE = os.environ.get("STATE", "Haryana")
# Coordinates + address label for Sector 56, Gurgaon (Blinkit / Instamart)
LAT = float(os.environ.get("LAT", "28.4253"))
LON = float(os.environ.get("LON", "77.0985"))
ADDRESS = os.environ.get("ADDRESS", "Sector 56, Gurugram, Haryana, India")

# Email (decided later by the user). SMTP sender config is optional.
SMTP_HOST = os.environ.get("SMTP_HOST", "")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587"))
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
EMAIL_TO = [x.strip() for x in os.environ.get("EMAIL_TO", "").split(",") if x.strip()]
EMAIL_FROM = os.environ.get("EMAIL_FROM", SMTP_USER)
EMAIL_MODE = os.environ.get("EMAIL_MODE", "file")  # "file" = write HTML locally, "smtp" = send

# Which platforms to check
PLATFORMS = ["amazon", "flipkart", "flipkart_minutes", "blinkit", "instamart"]

# Quick-commerce catalogue matching (no purchase history on these platforms)
BLINKIT_ENABLED = _env_bool("BLINKIT_ENABLED", True)
INSTAMART_ENABLED = _env_bool("INSTAMART_ENABLED", True)
# Seconds a cached Blinkit search response / Instamart product page is reused
BLINKIT_CACHE_TTL = float(os.environ.get("BLINKIT_CACHE_TTL", "900"))
INSTAMART_CACHE_TTL = float(os.environ.get("INSTAMART_CACHE_TTL", "900"))
# Days before the Instamart product sitemap is re-downloaded
INSTAMART_SITEMAP_MAX_AGE_DAYS = float(os.environ.get("INSTAMART_SITEMAP_MAX_AGE_DAYS", "7"))
# Politeness delay between PDP requests to instamart.in
INSTAMART_REQUEST_INTERVAL = float(os.environ.get("INSTAMART_REQUEST_INTERVAL", "0.35"))

# How many top frequent items to check per run (0 = ALL items in the watchlist)
MAX_ITEMS = int(os.environ.get("MAX_ITEMS", "0"))

# Mark an item a "good deal" if current price <= this fraction of your avg seen price
GOOD_DEAL_RATIO = float(os.environ.get("GOOD_DEAL_RATIO", "0.9"))

# HTTP behavior
REQUEST_TIMEOUT = int(os.environ.get("REQUEST_TIMEOUT", "15"))
USER_AGENT = os.environ.get(
    "USER_AGENT",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
)


def email_configured() -> bool:
    return EMAIL_MODE == "smtp" and bool(SMTP_HOST and SMTP_USER and SMTP_PASSWORD and EMAIL_TO)
