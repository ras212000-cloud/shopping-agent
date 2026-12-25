"""Base classes and shared HTTP helpers for price checkers.

Design goal: a checker must NEVER crash the whole run. Bot-blocks, captchas,
network errors and parse failures are expected on GitHub Actions / datacenter
IPs. Every checker returns a CheckResult with an explicit `source` telling the
report whether the price is live or a historical fallback.
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config  # noqa: E402

# Politeness: space requests to the same host so we don't trigger bot blocks.
MIN_REQUEST_INTERVAL = 0.8  # seconds between requests to the same host
_domain_locks: dict[str, threading.Lock] = {}
_domain_last: dict[str, float] = {}
_domain_guard = threading.Lock()


def _throttle(url: str) -> None:
    host = urlparse(url).netloc.lower()
    with _domain_guard:
        lock = _domain_locks.setdefault(host, threading.Lock())
    with lock:
        last = _domain_last.get(host, 0.0)
        wait = MIN_REQUEST_INTERVAL - (time.time() - last)
        if wait > 0:
            time.sleep(wait)
        _domain_last[host] = time.time()


@dataclass
class CheckResult:
    platform: str
    product_url: str = ""
    link_url: str = ""
    link_label: str = ""
    live_price: Optional[float] = None
    historical_price: Optional[float] = None
    final_price: Optional[float] = None
    currency: str = "INR"
    available: Optional[bool] = None
    source: str = "unavailable"  # live | historical | unavailable
    note: str = ""
    error: str = ""

    def __post_init__(self) -> None:
        if self.final_price is None:
            self.final_price = self.live_price if self.live_price is not None else self.historical_price
        if self.live_price is not None:
            self.source = "live"
        elif self.historical_price is not None:
            self.source = "historical"

    def set_live(self, price: float) -> None:
        """Record a successfully fetched live price and recompute the final price/source."""
        self.live_price = price
        self.final_price = price
        self.source = "live"


class BaseChecker:
    platform = "base"

    def __init__(self) -> None:
        self.session = requests.Session()
        # Keep the header set minimal: Flipkart serves its full (priced) page
        # to minimal headers and a stub variant to a full browser header set.
        self.session.headers.update({
            "User-Agent": config.USER_AGENT,
            "Accept-Language": "en-IN,en;q=0.9",
        })

    # -- to be implemented by subclasses ----------------------------------
    def check(self, item: dict) -> CheckResult:
        raise NotImplementedError

    # -- shared helpers ----------------------------------------------------
    def get(
        self,
        url: str,
        timeout: int | None = None,
        retry_blocked: bool = True,
    ) -> Optional[requests.Response]:
        """GET with per-host throttling and one soft retry on a block page.

        Set `retry_blocked=False` when the caller has its own fallback (e.g.
        Amazon switches to the headless browser) so we don't waste time
        re-hitting an IP-level block.
        """
        try:
            _throttle(url)
            r = self.session.get(
                url,
                timeout=timeout or config.REQUEST_TIMEOUT,
                allow_redirects=True,
            )
            if r.status_code == 200 and not self.looks_blocked(r.text):
                return r
            # A block page may be transient; back off once and retry.
            if retry_blocked and r.status_code == 200 and self.looks_blocked(r.text):
                time.sleep(2.0)
                _throttle(url)
                r = self.session.get(
                    url,
                    timeout=timeout or config.REQUEST_TIMEOUT,
                    allow_redirects=True,
                )
                if r.status_code == 200 and not self.looks_blocked(r.text):
                    return r
            return None
        except Exception as exc:  # network, timeout, TLS, etc.
            self.last_error = str(exc)
            return None

    @staticmethod
    def parse_price(text: str) -> Optional[float]:
        """Extract the first plausible INR price from a string."""
        if not text:
            return None
        text = text.replace(",", "")
        m = re.search(r"(?:₹|Rs\.?|INR)\s*([1-9]\d{0,5}(?:\.\d{1,2})?)", text, re.I)
        if not m:
            m = re.search(r"\b([1-9]\d{2,6}(?:\.\d{1,2})?)\b", text)
        if not m:
            return None
        try:
            value = float(m.group(1))
        except ValueError:
            return None
        return value if 5 <= value <= 1_000_000 else None

    @staticmethod
    def looks_blocked(html: str) -> bool:
        """Detect an actual block/challenge page, not inert captcha config flags."""
        low = (html or "").lower()
        title_markers = ["robot check", "access denied", "automated access"]
        body_markers = [
            "enter the characters you see below",
            "type the characters you see in this image",
            "sorry, we just need to make sure you're not a robot",
            "unusual traffic from your computer network",
            "your request has been blocked",
            "click the button below to continue shopping",
        ]
        title_start = low.find("<title>")
        title_end = low.find("</title>", title_start)
        title = low[title_start:title_end] if title_start >= 0 and title_end > title_start else low[:2000]
        return any(m in title for m in title_markers) or any(m in low for m in body_markers)

    @staticmethod
    def meta_content(soup: BeautifulSoup, key: str, attr: str = "name") -> Optional[str]:
        tag = soup.find("meta", attrs={attr: key})
        return tag.get("content") if tag else None

    @staticmethod
    def plausible_price(price: float, historical: float | None, tolerance: float = 4.0) -> bool:
        """Reject absurd live prices (wrong seller/variant/unit) using history as a bound."""
        if not historical or historical <= 0:
            return price <= 100_000
        return (historical / tolerance) <= price <= (historical * tolerance) and price <= 100_000


def history_from_item(item: dict) -> Optional[float]:
    """Closest reference price from the watchlist's Amazon/Flipkart history.

    Blinkit / Instamart have no purchase history of their own; the watchlist's
    best known historical price is only used to rank equally-good catalogue
    matches (e.g. pick the pack size usually bought), never as a fallback price.
    """
    values: list[float] = []
    for key in ("amazon", "flipkart"):
        try:
            p = float((item.get(key) or {}).get("avg_price_inr"))
        except (TypeError, ValueError):
            continue
        if p >= 10:
            values.append(p)
    try:
        p = float(item.get("historical_best_avg_price_inr"))
        if p >= 10:
            values.append(p)
    except (TypeError, ValueError):
        pass
    return min(values) if values else None
