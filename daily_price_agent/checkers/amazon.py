"""Amazon.in price checker by ASIN.

Strategy:
1. Fast plain HTTP request to the product page.
2. If Amazon serves its "automated access" interstitial (common for this
   network / datacenter IPs), fetch the page through the shared headless
   Chrome browser (browser_fetcher.py), which renders the full page.
3. Last resort: the AJAX offer endpoint.
4. If everything fails, degrade gracefully to the historical average price.

Prices are read ONLY from the product's buybox / core price area. A product
page is full of "Customers who viewed this item also viewed" and sponsored
carousel cards for *other* products, so a global price selector returns wrong
prices (e.g. a Rs 99 packet of onion seeds on the Fresh Onion page).

Many frequent grocery buys are Amazon Fresh items. On the main Amazon.in
product page those show "No featured offers available" / "Currently
unavailable" for the delivery pincode (they are bought through the Fresh
storefront, which needs a signed-in session). In that case there is no live
price to read; the result is marked unavailable and falls back to the
historical average.
"""
from __future__ import annotations

import re
import threading
import time
from typing import Optional

from bs4 import BeautifulSoup

from browser_fetcher import fetch_with_browser
from .base import BaseChecker, CheckResult

# Selectors that point at the actual buybox / current price, in priority order.
# These are scoped to the product's own price area, never site-wide carousels.
_BUYBOX_PRICE_SELECTORS = [
    "#corePrice_feature_div .a-offscreen",
    "#corePriceDisplay_desktop_feature_div .a-offscreen",
    "#apex_desktop .a-offscreen",
    ".priceToPay span.a-offscreen",
    "#priceblock_ourprice",
    "#priceblock_dealprice",
    "#priceblock_saleprice",
    "#price_inside_buybox",
    "#desktop_unifiedPrice .a-price:not(.a-text-price) > span.a-offscreen",
    "#buybox .a-price:not(.a-text-price) > span.a-offscreen",
]

_UNAVAILABLE_MARKERS = (
    "currently unavailable",
    "out of stock",
    "we don't know when or if this item will be back in stock",
)
_NO_OFFER_MARKERS = (
    "no featured offers available",
    "see all buying options",
)


class AmazonChecker(BaseChecker):
    platform = "amazon"

    # Circuit breaker for the plain-HTTP path: once Amazon blocks this IP
    # twice in a row, skip HTTP for a cool-down and go straight to the browser.
    HTTP_BLOCK_THRESHOLD = 2
    HTTP_BLOCK_COOLDOWN = 600.0  # seconds
    _http_lock = threading.Lock()
    _http_consec_blocks = 0
    _http_blocked_until = 0.0

    @classmethod
    def _http_should_try(cls) -> bool:
        with cls._http_lock:
            return time.time() >= cls._http_blocked_until

    @classmethod
    def _http_record_block(cls) -> None:
        with cls._http_lock:
            cls._http_consec_blocks += 1
            if cls._http_consec_blocks >= cls.HTTP_BLOCK_THRESHOLD:
                cls._http_blocked_until = time.time() + cls.HTTP_BLOCK_COOLDOWN

    @classmethod
    def _http_record_ok(cls) -> None:
        with cls._http_lock:
            cls._http_consec_blocks = 0
            cls._http_blocked_until = 0.0

    def check(self, item: dict) -> CheckResult:
        a = item.get("amazon") or {}
        asin = (a.get("asin") or "").strip()
        hist = a.get("avg_price_inr")
        product_url = a.get("product_url") or (f"https://www.amazon.in/dp/{asin}" if asin else "")
        cart = a.get("add_to_cart_url") or (
            f"https://www.amazon.in/gp/aws/cart/add.html?ASIN={asin}&Quantity.SS.1=1" if asin else ""
        )

        res = CheckResult(
            platform=self.platform,
            product_url=product_url,
            link_url=cart or product_url,
            link_label="Add to cart" if cart else "View product",
            historical_price=hist,
        )

        if not asin:
            res.note = "No ASIN for this item"
            return res

        price, note, available = self._fetch_price(asin, hist)
        if price is not None:
            res.set_live(price)
            res.available = True
        else:
            if available is not None:
                res.available = available
            res.note = note or (
                "Live price unavailable (bot-block or parse failure); showing historical avg"
            )
        return res

    # -- price acquisition --------------------------------------------------
    def _fetch_price(self, asin: str, hist: float | None) -> tuple[Optional[float], str, Optional[bool]]:
        """Return (plausible_price, note, available)."""
        url = f"https://www.amazon.in/dp/{asin}"

        # 1) Fast plain HTTP (skipped during a known IP block)
        http_note = ""
        if self._http_should_try():
            r = self.get(url, retry_blocked=False)
            if r is not None and not self.looks_blocked(r.text):
                self._http_record_ok()
                price, anomalous, unavailable, note = self._analyze_page(r.text, hist)
                if price is not None:
                    return price, "", True
                if anomalous is not None:
                    return None, (
                        f"Live price Rs {anomalous:.0f} looked anomalous vs your average; "
                        "showing historical avg"
                    ), unavailable
                http_note = note
            else:
                self._http_record_block()

        # 2) Headless browser (passes Amazon's bot interstitial)
        try:
            html = fetch_with_browser(url)
        except Exception:
            html = None
        if html and not self.looks_blocked(html):
            price, anomalous, unavailable, note = self._analyze_page(html, hist)
            if price is not None:
                return price, "", True
            if anomalous is not None:
                return None, (
                    f"Live price Rs {anomalous:.0f} looked anomalous vs your average; "
                    "showing historical avg"
                ), unavailable
            if note:
                return None, note, unavailable

        # 3) AJAX offer endpoint (cheap last chance, e.g. no browser available)
        endpoint_price = self._from_price_endpoint(asin)
        if endpoint_price is not None:
            if self.plausible_price(endpoint_price, hist):
                return endpoint_price, "", True
            return None, (
                f"Live price Rs {endpoint_price:.0f} looked anomalous vs your average; "
                "showing historical avg"
            ), None
        return None, http_note, None

    def _analyze_page(self, html: str, hist: float | None):
        """Inspect a product page.

        Returns (price, anomalous_price, available, note):
        - price: first plausible buybox price, or None
        - anomalous_price: first buybox price rejected as implausible, or None
        - available: False when the page clearly says unavailable / no offer
        - note: human-readable reason when no price was found
        """
        price, anomalous, page_state = self._extract_buybox_price(html, hist)
        if price is not None:
            return price, None, True, ""
        if anomalous is not None:
            return None, anomalous, None, ""
        if page_state == "unavailable":
            return None, None, False, (
                "Currently unavailable on Amazon at your pincode; showing historical avg"
            )
        if page_state == "no_offer":
            return None, None, False, (
                "No Amazon buybox offer at your pincode (Fresh grocery items need the "
                "Amazon Fresh storefront / signed-in session); showing historical avg"
            )
        return None, None, None, ""

    def _extract_buybox_price(
        self, html: str, hist: float | None
    ) -> tuple[Optional[float], Optional[float], str]:
        """Return (plausible_price, anomalous_price, page_state)."""
        soup = BeautifulSoup(html, "html.parser")

        candidates: list[float] = []
        for sel in _BUYBOX_PRICE_SELECTORS:
            for el in soup.select(sel):
                p = self.parse_price(el.get_text(" ", strip=True))
                if p is not None and p not in candidates:
                    candidates.append(p)

        if candidates:
            for price in candidates:
                if self.plausible_price(price, hist):
                    return price, None, "ok"
            return None, candidates[0], "ok"

        # No buybox price: work out why.
        buybox = soup.select_one("#buybox")
        buybox_text = buybox.get_text(" ", strip=True).lower() if buybox else ""
        availability = soup.select_one("#availability")
        availability_text = availability.get_text(" ", strip=True).lower() if availability else ""
        low = html.lower()

        state_text = f"{buybox_text} {availability_text}"
        if any(m in state_text for m in _UNAVAILABLE_MARKERS):
            return None, None, "unavailable"
        if any(m in state_text for m in _NO_OFFER_MARKERS) or "no featured offers available" in low:
            return None, None, "no_offer"
        return None, None, "unknown"

    # Backwards-compatible helpers -----------------------------------------
    def _from_product_page(self, url: str) -> Optional[float]:
        r = self.get(url, retry_blocked=False)
        if r and not self.looks_blocked(r.text):
            price, _, _ = self._extract_buybox_price(r.text, None)
            if price is not None:
                return price
        html = fetch_with_browser(url)
        if html and not self.looks_blocked(html):
            price, _, _ = self._extract_buybox_price(html, None)
            if price is not None:
                return price
        return None

    def _from_price_endpoint(self, asin: str) -> Optional[float]:
        url = (
            "https://www.amazon.in/gp/product/ajax/ref=aod_Ajax"
            f"?asin={asin}&pc=dp_seeAll"
        )
        r = self.get(url, retry_blocked=False)
        if not r or self.looks_blocked(r.text):
            return None
        return self.parse_price(r.text[:5000])
