"""Swiggy Instamart price checker via public sitemap + server-rendered PDPs.

Instamart has no useful anonymous search API, so a watchlist item is matched
against the public product sitemap (via checkers/matching.py), then the
candidate product pages are fetched with a ``userLocation`` cookie for the
configured Sector 56 coordinates. Each sitemap itemId is one variant/store
listing; candidate itemIds are tried until one belongs to the local store,
is serviceable, size-compatible and priced. Only confident matches with a live
price are passed to the shopping page; an out-of-stock match keeps its link in
the report but no price.

An optional ``item["instamart"]`` dict takes precedence:
``{"product_url": "https://instamart.in/p/<slug>-<itemId>", "price": 42}`` or
``{"slug": ..., "item_id": ...}``.
"""
from __future__ import annotations

import json
import threading
import time
from typing import Optional

import config
import instamart_catalog as im_catalog
from .base import CheckResult, history_from_item
from .matching import (
    Candidate,
    MatchSpec,
    evaluate_candidates,
    parse_sizes,
    slug_to_text,
)
from .base import BaseChecker

_IM_THROTTLE_LOCK = threading.Lock()
_IM_LAST_REQUEST = 0.0

# Circuit breaker: many consecutive transport failures / 429s mean the runner
# is blocked or rate-limited; skip Instamart for a while instead of hammering.
_IM_FAIL_LOCK = threading.Lock()
_IM_CONSECUTIVE_FAILS = 0
_IM_DISABLED_UNTIL = 0.0
_IM_DISABLED_REASON = ""
_IM_FAIL_THRESHOLD = 12
_IM_COOLDOWN_SECONDS = 600.0


def _im_disabled_reason() -> str:
    global _IM_CONSECUTIVE_FAILS, _IM_DISABLED_UNTIL, _IM_DISABLED_REASON
    with _IM_FAIL_LOCK:
        if _IM_DISABLED_UNTIL:
            if time.time() < _IM_DISABLED_UNTIL:
                return _IM_DISABLED_REASON or "Instamart temporarily unavailable"
            _IM_DISABLED_UNTIL = 0.0
            _IM_CONSECUTIVE_FAILS = 0
            _IM_DISABLED_REASON = ""
    return ""


def _im_note(ok: bool) -> None:
    global _IM_CONSECUTIVE_FAILS, _IM_DISABLED_UNTIL, _IM_DISABLED_REASON
    with _IM_FAIL_LOCK:
        if ok:
            _IM_CONSECUTIVE_FAILS = 0
            return
        _IM_CONSECUTIVE_FAILS += 1
        if _IM_CONSECUTIVE_FAILS >= _IM_FAIL_THRESHOLD and not _IM_DISABLED_UNTIL:
            _IM_DISABLED_UNTIL = time.time() + _IM_COOLDOWN_SECONDS
            _IM_DISABLED_REASON = "Instamart rate-limited/unavailable; skipped temporarily"


def _im_throttle() -> None:
    """Space PDP requests to instamart.in across all checker threads."""
    global _IM_LAST_REQUEST
    try:
        interval = float(getattr(config, "INSTAMART_REQUEST_INTERVAL", 0.35) or 0.35)
    except (TypeError, ValueError):
        interval = 0.35
    interval = max(0.0, interval)
    with _IM_THROTTLE_LOCK:
        wait = interval - (time.time() - _IM_LAST_REQUEST)
        if wait > 0:
            time.sleep(wait)
        _IM_LAST_REQUEST = time.time()


def _parse_explicit_url(url: str) -> tuple[str, str]:
    """Return (slug, item_id) from an instamart.in/p/... URL."""
    if not url or "/p/" not in url:
        return "", ""
    tail = url.split("/p/", 1)[1].split("?", 1)[0].split("#", 1)[0].strip("/")
    slug, sep, item_id = tail.rpartition("-")
    if not sep:
        return "", ""
    return slug.lower(), item_id


class InstamartChecker(BaseChecker):
    platform = "instamart"

    def __init__(self) -> None:
        super().__init__()
        self.last_error = ""
        self.session.headers.update({
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Upgrade-Insecure-Requests": "1",
        })
        try:
            location = json.dumps({
                "lat": config.LAT,
                "lng": config.LON,
                "address": getattr(config, "ADDRESS", ""),
            }, ensure_ascii=False)
            self.session.cookies.set("userLocation", location, domain="instamart.in")
        except Exception:
            pass
        # Reuse the WAF token solved by an earlier checker/request, if any.
        self._waf_version = im_catalog.apply_waf_cookies(self.session)

    # -- PDP fetch ----------------------------------------------------------
    @staticmethod
    def _is_waf_challenge(resp) -> bool:
        if resp is None:
            return False
        if resp.status_code == 202:
            return True
        if resp.status_code != 403:
            return False
        try:
            if resp.headers.get("x-amzn-waf-action"):
                return True
            text = resp.text[:4000]
            return ("awsWafCookieDomainList" in text) or ("AwsWafIntegration" in text) or ("challenge.js" in text)
        except Exception:
            return False

    def _fetch_parsed(self, slug: str, item_id: str) -> Optional[dict]:
        cached = im_catalog.get_cached_pdp(item_id)
        if cached is not None:
            return cached
        url = f"https://instamart.in/p/{slug}-{item_id}"
        attempt = 0
        waf_retries = 0
        while attempt < 2:
            try:
                _im_throttle()
                r = self.session.get(url, timeout=config.REQUEST_TIMEOUT, allow_redirects=True)
            except Exception as exc:
                self.last_error = str(exc)
                attempt += 1
                if attempt < 2:
                    time.sleep(1.0)
                    continue
                _im_note(False)
                return None
            if r.status_code == 200:
                _im_note(True)
                parsed = im_catalog.parse_pdp_state(r.text)
                if parsed is not None:
                    im_catalog.put_cached_pdp(item_id, parsed)
                    return parsed
                return None
            if self._is_waf_challenge(r):
                if waf_retries >= 2:
                    self.last_error = "Instamart WAF challenge could not be cleared"
                    _im_note(False)
                    return None
                waf_retries += 1
                ok, version = im_catalog.refresh_waf_cookies(self.session, url, self._waf_version)
                if not ok:
                    self.last_error = "Instamart WAF challenge could not be cleared"
                    _im_note(False)
                    return None
                self._waf_version = version
                # Retry the same URL with the new browser cookies; don't count
                # this against normal transport attempts.
                continue
            if r.status_code == 429:
                attempt += 1
                if attempt < 2:
                    time.sleep(3.0)
                    continue
                _im_note(False)
                return None
            if r.status_code in (404, 410):
                _im_note(True)
                return None
            attempt += 1
            if attempt < 2:
                time.sleep(1.0)
                continue
            _im_note(False)
            return None
        return None

    # -- main ---------------------------------------------------------------
    def check(self, item: dict) -> CheckResult:
        explicit = item.get("instamart") or {}
        if not isinstance(explicit, dict):
            explicit = {}
        name = item.get("name", "")
        res = CheckResult(platform=self.platform)
        hist = history_from_item(item)

        # -- explicit watchlist entry (takes precedence) --------------------
        exp_url = str(explicit.get("product_url") or explicit.get("url") or "").strip()
        exp_slug = str(explicit.get("slug") or "").strip().lower()
        exp_iid = str(explicit.get("item_id") or explicit.get("spin_id") or "").strip()
        if exp_url:
            url_slug, url_iid = _parse_explicit_url(exp_url)
            if url_slug:
                exp_slug = exp_slug or url_slug
            if url_iid:
                exp_iid = exp_iid or url_iid
        exp_price = explicit.get("price", explicit.get("avg_price_inr"))
        if exp_url and exp_price is not None:
            try:
                price = float(exp_price)
            except (TypeError, ValueError):
                price = None
            if price is not None and 1 <= price <= 100_000:
                res.product_url = exp_url
                res.link_url = exp_url
                res.link_label = "Open in Instamart"
                res.historical_price = price
                res.available = True
                res.note = "Explicit Instamart price from watchlist"
                return res

        if not getattr(config, "INSTAMART_ENABLED", True):
            res.note = "Instamart checks disabled"
            return res
        disabled = _im_disabled_reason()
        if disabled:
            res.note = disabled
            return res

        spec = MatchSpec.from_name(name)
        if not spec.tokens:
            res.note = "No Instamart match (empty item name)"
            return res

        index, slugs_map = im_catalog.get_index()
        if index is None:
            res.note = "Instamart catalogue unavailable (sitemap download failed)"
            return res

        try:
            max_ids = max(1, int(__import__("os").environ.get("INSTAMART_MAX_IDS_PER_SLUG", "12")))
        except ValueError:
            max_ids = 12

        # Build the slug plan: explicit entry first, then the index's best slugs.
        plan: list[tuple[str, list[str]]] = []
        seen_plan: set[str] = set()
        if exp_slug:
            ids = [exp_iid] if exp_iid else list(slugs_map.get(exp_slug) or [])[:max_ids]
            if ids:
                plan.append((exp_slug, ids))
                seen_plan.add(exp_slug)
        top = index.top_spec(spec, limit=3)
        for slug, nm in top:
            if slug in seen_plan:
                continue
            ids = list(slugs_map.get(slug) or [])[:max_ids]
            if not ids:
                continue
            plan.append((slug, ids))
            seen_plan.add(slug)
            if len(plan) >= (4 if exp_slug else 3):
                break

        if not plan:
            res.note = "No confident Instamart match"
            return res

        fallback: Optional[Candidate] = None
        for slug, ids in plan:
            candidates: list[Candidate] = []
            for order, iid in enumerate(ids):
                parsed = self._fetch_parsed(slug, iid)
                if not parsed:
                    continue
                if not parsed.get("serviceable"):
                    continue
                store_id = str(parsed.get("store_id") or "").strip()
                item_data = parsed.get("item")
                if not store_id or not isinstance(item_data, dict):
                    continue
                variation = im_catalog.pick_variation(parsed, iid, store_id)
                if not variation:
                    continue
                price = variation.get("price")
                if price is None:
                    continue
                if hist is not None and not self.plausible_price(float(price), hist):
                    continue
                qty = str(variation.get("quantity") or "").strip()
                in_stock = bool(
                    item_data.get("in_stock", True)
                    and item_data.get("is_avail", True)
                    and not item_data.get("in_error", False)
                    and variation.get("inventory_in_stock") is not False
                    and variation.get("slot_avail") is not False
                    and not variation.get("in_error", False)
                )
                sizes = parse_sizes(qty) or parse_sizes(str(item_data.get("display_name") or ""))
                link = f"https://instamart.in/p/{slug}-{iid}"
                if exp_url and slug == exp_slug and (not exp_iid or exp_iid == iid):
                    link = exp_url
                payload = {
                    "slug": slug,
                    "item_id": iid,
                    "product_id": item_data.get("product_id") or "",
                    "display_name": item_data.get("display_name") or "",
                    "brand": item_data.get("brand") or "",
                    "quantity": qty,
                    "price": float(price),
                    "mrp": variation.get("mrp"),
                    "store_id": store_id,
                    "in_stock": in_stock,
                    "url": link,
                }
                candidates.append(Candidate(
                    text=slug_to_text(slug) + (" combo" if "combo" in qty.lower() else ""),
                    sizes=sizes,
                    price=float(price),
                    in_stock=in_stock,
                    order=order,
                    payload=payload,
                ))

            if not candidates:
                continue
            ranked = evaluate_candidates(spec, candidates, hist)
            if not ranked:
                continue
            in_stock_priced = [c for c in ranked if c.in_stock and c.price is not None]
            if in_stock_priced:
                return self._live_result(res, in_stock_priced[0], exp_url, exp_slug, exp_iid)
            if fallback is None:
                fallback = ranked[0]
            # A confident slug matched; stop instead of hammering more slugs.

        if fallback is not None:
            payload = fallback.payload
            url = str(payload.get("url") or "")
            res.product_url = url
            res.link_url = url
            res.link_label = "Open in Instamart"
            res.available = False
            res.note = "Out of stock on Instamart at this location"
            return res

        res.note = "No confident Instamart match"
        return res

    @staticmethod
    def _live_result(res: CheckResult, cand: Candidate, exp_url: str,
                     exp_slug: str, exp_iid: str) -> CheckResult:
        payload = cand.payload
        url = str(payload.get("url") or "")
        slug = str(payload.get("slug") or "")
        iid = str(payload.get("item_id") or "")
        if exp_url and slug == exp_slug and (not exp_iid or exp_iid == iid):
            url = exp_url
        res.product_url = url
        res.link_url = url
        res.link_label = "Open in Instamart"
        res.available = True
        if cand.price is not None:
            res.set_live(float(cand.price))
        qty = str(payload.get("quantity") or "").strip()
        res.note = "Live price on Instamart" + (f" ({qty})" if qty else "")
        return res
