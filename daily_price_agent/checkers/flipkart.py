"""Flipkart price checker by product URL (from purchase history).

Flipkart product pages can be bot-blocked too; failures degrade to the
historical average. Product/deep links from the order export are stable and
open the product page for manual carting.

The page's embedded ``window.__INITIAL_STATE__`` holds the buy-box state
(``psi.ppd`` price, ``psi.pls`` availability, ``psi.nb`` buyability) for the
exact listing in the URL. We read the price only from that state, never from
loose regex matches (which can belong to a recommendation card or another
seller listing).

Flipkart prices and stock depend on the delivery location. Each worker thread
keeps one ``requests.Session`` whose location is set to the configured pincode
through Flipkart's location/update endpoint. After that the original URL
(including ``lid`` and ``marketplace=HYPERLOCAL``) returns the pincode-specific
product state. Only in-stock, deliverable listings are reported as live.
"""
from __future__ import annotations

import json
import re
import threading
import time
from typing import Optional
from urllib.parse import parse_qs, urlparse

import requests

import config
from .base import BaseChecker, CheckResult, _throttle

_INITIAL_STATE_RE = re.compile(r"window\.__INITIAL_STATE__\s*=\s*")
_LOCATION_URL = "https://1.rome.api.flipkart.com/api/4/location/update"
_LOCATION_TTL = 1800.0  # re-apply the delivery pincode every 30 minutes

_thread_local = threading.local()


def _thread_session() -> requests.Session:
    """One session per worker thread so the delivery location is set once."""
    session = getattr(_thread_local, "session", None)
    if session is None:
        session = requests.Session()
        # Keep the header set minimal: Flipkart serves its full (priced) page
        # to minimal headers and a stub variant to a full browser header set.
        session.headers.update({
            "User-Agent": config.USER_AGENT,
            "Accept-Language": "en-IN,en;q=0.9",
        })
        _thread_local.session = session
        _thread_local.location_pincode = None
        _thread_local.location_set_at = 0.0
    return session


class FlipkartChecker(BaseChecker):
    platform = "flipkart"

    def __init__(self) -> None:
        super().__init__()
        self.session = _thread_session()

    # -- delivery location -------------------------------------------------
    def _ensure_location(self, force: bool = False) -> bool:
        """Set the Flipkart session delivery pincode to ``config.PINCODE``."""
        now = time.time()
        if (
            not force
            and getattr(_thread_local, "location_pincode", None) == config.PINCODE
            and now - getattr(_thread_local, "location_set_at", 0.0) < _LOCATION_TTL
        ):
            return True

        body = {
            "geoLocation": {"latitude": config.LAT, "longitude": config.LON},
            "addressInfo": {
                "addressLine1": config.ADDRESS,
                "city": config.CITY,
                "state": getattr(config, "STATE", "Haryana"),
                "pincode": config.PINCODE,
            },
            "redirectionUrl": "",
            "marketplace": "FLIPKART",
        }
        ok = False
        try:
            _throttle(_LOCATION_URL)
            r = self.session.post(
                _LOCATION_URL,
                json=body,
                timeout=config.REQUEST_TIMEOUT,
                headers={
                    "x-user-agent": f"{config.USER_AGENT} FKUA/website/41/website/Desktop",
                    "referer": "https://www.flipkart.com/",
                    "origin": "https://www.flipkart.com",
                },
            )
            ok = r.status_code == 200
            if ok:
                try:
                    current = ((r.json().get("RESPONSE") or {}).get("currentPincode"))
                    if current is not None and str(current) != str(config.PINCODE):
                        ok = False
                except ValueError:
                    pass
        except Exception as exc:
            self.last_error = str(exc)
            ok = False

        if ok:
            _thread_local.location_pincode = config.PINCODE
            _thread_local.location_set_at = time.time()
        else:
            _thread_local.location_pincode = None
            _thread_local.location_set_at = 0.0
        return ok

    # -- URL + state parsing ----------------------------------------------
    @staticmethod
    def _clean_url(url: str, keep_lid: bool = True) -> str:
        """Drop marketplace/tracking params but keep the exact listing (lid)."""
        parsed = urlparse(url)
        query = parse_qs(parsed.query)
        keys = ("pid", "lid") if keep_lid else ("pid",)
        params: list[str] = []
        for key in keys:
            for value in query.get(key, []):
                params.append(f"{key}={value}")
        if not params:
            return url
        return f"{parsed.scheme}://{parsed.netloc}{parsed.path}?{'&'.join(params)}"

    @classmethod
    def _url_variants(cls, url: str) -> list[str]:
        """Prefer the original URL (with lid + hyperlocal), then clean variants.

        We never drop ``lid`` when it is present: the clean ``?pid=`` page can
        select a different, out-of-stock seller listing and show its price.
        """
        variants = [url]
        query = parse_qs(urlparse(url).query)
        if "lid" in query:
            variants.append(cls._clean_url(url, keep_lid=True))
        elif "pid" in query:
            variants.append(cls._clean_url(url, keep_lid=False))
        return list(dict.fromkeys(variants))

    @staticmethod
    def _parse_state(html: str) -> Optional[dict]:
        """Read the main product's buy-box state from the embedded page state."""
        match = _INITIAL_STATE_RE.search(html or "")
        if not match:
            return None
        try:
            state, _ = json.JSONDecoder().raw_decode(html[match.end():])
        except (ValueError, TypeError):
            return None
        root = state.get("multiWidgetState") if isinstance(state, dict) else None
        if not isinstance(root, dict):
            return None
        page_data = root.get("pageDataResponse") or {}
        psi = (
            (page_data.get("pageContext") or {})
            .get("fdpEventTracking", {})
            .get("events", {})
            .get("psi", {})
        )
        if not isinstance(psi, dict) or not psi:
            return None

        pls = psi.get("pls") if isinstance(psi.get("pls"), dict) else {}
        ppd = psi.get("ppd") if isinstance(psi.get("ppd"), dict) else {}
        nb = psi.get("nb") if isinstance(psi.get("nb"), dict) else {}

        schema = (page_data.get("seoData") or {}).get("schema") or []
        offer: dict = {}
        if isinstance(schema, list) and schema and isinstance(schema[0], dict):
            raw_offer = schema[0].get("offers")
            if isinstance(raw_offer, dict):
                offer = raw_offer
            elif isinstance(raw_offer, list) and raw_offer and isinstance(raw_offer[0], dict):
                offer = raw_offer[0]

        def _number(value) -> Optional[float]:
            try:
                number = float(value)
            except (TypeError, ValueError):
                return None
            return number if number > 0 else None

        price = _number(ppd.get("finalPrice"))
        if price is None:
            price = _number(ppd.get("fsp"))
        if price is None:
            price = _number(offer.get("price"))

        availability = str(pls.get("availabilityStatus") or "").upper()
        schema_availability = str(offer.get("availability") or "")
        unserviceable = str(pls.get("unserviceabilityReason") or "")
        nonbuyable = str(
            nb.get("nonBuyablilityReason") or nb.get("nonBuyabillityReason") or ""
        )
        reasons = {r.lower() for r in (unserviceable, nonbuyable) if r}
        in_stock = (
            availability == "IN_STOCK"
            and "outofstock" not in schema_availability.lower()
        ) or (
            not availability and "instock" in schema_availability.lower()
        )
        serviceable = pls.get("serviceable")
        return {
            "price": price,
            "availability": availability,
            "schema_availability": schema_availability,
            "in_stock": in_stock,
            "serviceable": serviceable if isinstance(serviceable, bool) else None,
            "non_buyable": bool(nb.get("nonBuyable")),
            "unserviceable_reason": unserviceable,
            "nonbuyable_reason": nonbuyable,
            "reasons": reasons,
            "needs_pin": "no_pincode" in reasons or "no_pincode" in unserviceable.lower(),
            "listing_id": pls.get("listingId") or "",
            "store": pls.get("hlStoreInfo") or {},
        }

    def _fetch_first_state(self, candidates: list[str]) -> tuple[Optional[dict], Optional[str]]:
        for candidate in candidates:
            r = self.get(candidate)
            if not r:
                continue
            info = self._parse_state(r.text)
            if info is not None:
                return info, candidate
        return None, None

    def _fetch_info(self, url: str) -> Optional[dict]:
        candidates = self._url_variants(url)
        self._ensure_location()
        info, source_url = self._fetch_first_state(candidates)
        if info is not None and info.get("needs_pin"):
            # Session cookies can expire or a fresh worker may have missed the
            # location; re-apply the pincode once and retry.
            if self._ensure_location(force=True):
                retry, retry_url = self._fetch_first_state(candidates)
                if retry is not None:
                    info, source_url = retry, retry_url
        if info is not None:
            info["source_url"] = source_url
        return info

    # -- price assessment --------------------------------------------------
    def _lookup(self, url: str) -> tuple[Optional[float], str, Optional[bool], Optional[dict]]:
        """Return (live_price, note, available, state_info).

        A price is only returned when the exact listing is in stock and
        deliverable at the configured pincode.
        """
        info = self._fetch_info(url)
        if info is None:
            return None, (
                "Live price unavailable (no product data / bot-block); showing historical avg"
            ), None, None
        if not info.get("in_stock"):
            return None, (
                f"Out of stock at pincode {config.PINCODE}; showing historical avg"
            ), False, info
        if info.get("serviceable") is True and not info.get("non_buyable"):
            price = info.get("price")
            if price is None:
                return None, (
                    "Live price unavailable (no price in product data); showing historical avg"
                ), None, info
            return price, "", True, info
        if info.get("needs_pin"):
            return None, (
                "Could not set delivery pincode on Flipkart; showing historical avg"
            ), None, info
        reason = info.get("unserviceable_reason") or info.get("nonbuyable_reason") or ""
        if info.get("serviceable") is False or info.get("non_buyable") or reason:
            detail = f" ({reason})" if reason else ""
            return None, (
                f"Not deliverable at pincode {config.PINCODE}{detail}; showing historical avg"
            ), False, info
        return None, (
            "Delivery pincode could not be verified for this listing; showing historical avg"
        ), None, info

    def _live_price_plausible(self, price: float, historical: float | None) -> bool:
        """Reject wrong-listing outliers, but don't let a tiny promo history
        (e.g. a Rs 1 add-on) reject a normal live price.

        Mirrors matching.MIN_HISTORY_PRICE: historical averages under Rs 10
        are promotional outliers and are not a usable plausibility bound.
        """
        reference = historical if (historical or 0) >= 10.0 else None
        return self.plausible_price(price, reference)

    def check(self, item: dict) -> CheckResult:
        f = item.get("flipkart") or {}
        hist = f.get("avg_price_inr")
        product_url = f.get("product_url") or ""
        res = CheckResult(
            platform=self.platform,
            product_url=product_url,
            link_url=product_url,
            link_label="View on Flipkart",
            historical_price=hist,
        )
        if not product_url:
            res.note = "No Flipkart product URL for this item"
            return res

        price, note, available, _ = self._lookup(product_url)
        if price is not None and not self._live_price_plausible(price, hist):
            res.note = (
                f"Live price Rs {price:.0f} looked anomalous vs your average; showing historical avg"
            )
            price = None
        elif price is None:
            res.available = available
            res.note = note or (
                "Live price unavailable (bot-block or parse failure); showing historical avg"
            )
        if price is not None:
            res.set_live(price)
            res.available = True
        return res

    # -- backwards-compatible helpers -------------------------------------
    def _from_page(self, url: str) -> Optional[float]:
        price, _, _, _ = self._lookup(url)
        return price

    def _extract_price(self, html: str) -> Optional[float]:
        info = self._parse_state(html)
        if not info or not info.get("in_stock"):
            return None
        return info.get("price")
