"""Swiggy Instamart catalogue index + product-page (PDP) parser/cache.

Instamart has no public search API for anonymous requests (the search endpoint
is rate-limited / returns 429 and the search page is client-rendered with no
data). What is public:

- a product sitemap with ~33k PDP URLs (``/p/<slug>-<itemId>``); each itemId is
  one variant/store listing for a slug;
- server-rendered PDPs containing ``window.___INITIAL_STATE___`` with the store
  for the delivery location, serviceability, product name/brand and variant
  price/stock.

Flow:
1. Download the sitemap chain (cached for several days in
   ``output/instamart_sitemap.json``).
2. Build an inverted ``CatalogIndex`` over the slugs (checkers/matching.py).
3. Fetch candidate PDPs with the ``userLocation`` cookie set to the configured
   Sector 56 coordinates (which selects the local store), parse the embedded
   state, and cache the parsed result in ``output/instamart_pdp_cache.json``.

The module only does network I/O for the sitemap; PDP requests are made by
``checkers/instamart.py`` using the parse/cache helpers here, so the pure
parsers are easy to unit test.
"""
from __future__ import annotations

import atexit
import gzip
import json
import os
import re
import tempfile
import threading
import time
from pathlib import Path

import requests

import config
from checkers.matching import CatalogIndex, slug_tokens

SITEMAP_ROOT = "https://instamart.in/sitemap.xml.gz"
PRODUCT_SITEMAP = "https://instamart.in/sitemap/pdp-sitemap.xml.gz"
SITEMAP_CACHE = config.OUTPUT_DIR / "instamart_sitemap.json"
PDP_CACHE = config.OUTPUT_DIR / "instamart_pdp_cache.json"

_LOC_RE = re.compile(r"<loc>\s*([^<\s]+)\s*</loc>", re.I)


# ---------------------------------------------------------------------------
# Sitemap download / cache
# ---------------------------------------------------------------------------

_sitemap_lock = threading.Lock()
_sitemap_mem: dict | None = None

_index_lock = threading.Lock()
_index_state: dict = {"key": None, "index": None, "slugs": None}


def _session() -> requests.Session:
    s = requests.Session()
    s.headers.update({
        "User-Agent": config.USER_AGENT,
        "Accept-Language": "en-IN,en;q=0.9",
    })
    return s


def _get_xml(session: requests.Session, url: str, timeout: int = 40) -> str:
    r = session.get(url, timeout=timeout)
    r.raise_for_status()
    content = r.content
    if content[:2] == b"\x1f\x8b" or url.endswith(".gz"):
        try:
            content = gzip.decompress(content)
        except OSError:
            pass
    return content.decode("utf-8", "ignore")


def _download_sitemap() -> dict:
    """Download the Instamart product sitemap chain -> {slug: [item_id, ...]}."""
    session = _session()
    # Step 1: root sitemap index -> pdp-sitemap.xml.gz
    pdp_index_url = PRODUCT_SITEMAP
    try:
        root = _get_xml(session, SITEMAP_ROOT)
        locs = _LOC_RE.findall(root)
        for loc in locs:
            if "pdp-sitemap" in loc:
                pdp_index_url = loc
                break
    except Exception:
        pass

    # Step 2: pdp sitemap index -> child sitemap(s)
    child_urls: list[str] = []
    try:
        idx_xml = _get_xml(session, pdp_index_url)
        child_urls = [u for u in _LOC_RE.findall(idx_xml) if "pdp-sitemap" in u]
    except Exception:
        child_urls = []
    if not child_urls:
        child_urls = [pdp_index_url.replace("pdp-sitemap.xml.gz", "pdp-sitemap-0.xml.gz")]

    slugs: dict[str, list[str]] = {}
    seen_pairs: set[tuple[str, str]] = set()
    for child in child_urls[:24]:
        xml = _get_xml(session, child, timeout=60)
        for loc in _LOC_RE.findall(xml):
            if "/p/" not in loc:
                continue
            tail = loc.split("/p/", 1)[1].strip("/")
            slug, sep, item_id = tail.rpartition("-")
            if not sep or not slug or not item_id:
                continue
            if not re.fullmatch(r"[A-Za-z0-9]+", item_id):
                continue
            pair = (slug.lower(), item_id)
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            slugs.setdefault(slug.lower(), []).append(item_id)
    if not slugs:
        raise RuntimeError("Instamart sitemap contained no product URLs")
    return {"fetched": time.time(), "slugs": slugs}


def _read_disk_sitemap() -> dict | None:
    try:
        if not SITEMAP_CACHE.exists():
            return None
        raw = json.loads(SITEMAP_CACHE.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("slugs"), dict) and raw.get("fetched"):
            return raw
    except Exception:
        pass
    return None


def _write_disk_sitemap(data: dict) -> None:
    try:
        SITEMAP_CACHE.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix="im_sitemap_", suffix=".json", dir=str(SITEMAP_CACHE.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, SITEMAP_CACHE)
        finally:
            try:
                if os.path.exists(tmp):
                    os.unlink(tmp)
            except OSError:
                pass
    except Exception:
        pass


def load_sitemap(force: bool = False) -> dict:
    """Return {slug: [item_id, ...]} from memory, disk cache or download."""
    global _sitemap_mem
    max_age = float(getattr(config, "INSTAMART_SITEMAP_MAX_AGE_DAYS", 7) or 7) * 86400
    with _sitemap_lock:
        now = time.time()
        if _sitemap_mem and not force and now - float(_sitemap_mem.get("fetched", 0)) <= max_age:
            return _sitemap_mem
        disk = _read_disk_sitemap()
        if disk and not force and now - float(disk.get("fetched", 0)) <= max_age:
            _sitemap_mem = disk
            return disk
        try:
            fresh = _download_sitemap()
            _write_disk_sitemap(fresh)
            _sitemap_mem = fresh
            return fresh
        except Exception:
            if disk:
                _sitemap_mem = disk
                return disk
            if _sitemap_mem:
                return _sitemap_mem
            return {"fetched": 0, "slugs": {}}


def get_index() -> tuple[CatalogIndex | None, dict[str, list[str]]]:
    """Return (CatalogIndex, slug->itemIds) built from the cached sitemap."""
    data = load_sitemap()
    key = (data.get("fetched"), len(data.get("slugs") or {}))
    with _index_lock:
        if _index_state.get("key") == key and _index_state.get("index") is not None:
            return _index_state["index"], _index_state["slugs"]
        slugs = data.get("slugs") or {}
        if not slugs:
            return None, {}
        index = CatalogIndex((slug, slug_tokens(slug)) for slug in slugs)
        _index_state.update({"key": key, "index": index, "slugs": slugs})
        return index, slugs


# ---------------------------------------------------------------------------
# AWS WAF challenge bootstrap (Instamart sits behind CloudFront + WAF)
# ---------------------------------------------------------------------------
#
# Anonymous requests from a new IP/browser fingerprint sometimes get HTTP 202
# with an AWS WAF JavaScript challenge instead of the PDP. A single headless
# Chrome page solves that challenge and yields the ``aws-waf-token`` cookie,
# which is then shared with the requests.Session of every checker worker.

_WAF_LAUNCH_ARGS = [
    "--disable-blink-features=AutomationControlled",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-extensions",
    "--mute-audio",
]
_waf_lock = threading.Lock()
_waf_cookies: list[dict] = []
_waf_version = 0
_waf_last_success = 0.0
_waf_last_failure = 0.0
_waf_last_error = ""


def _copy_waf_cookies(session: requests.Session, cookies: list[dict]) -> None:
    """Copy Instamart-domain browser cookies into a requests session."""
    for c in cookies or []:
        if not isinstance(c, dict):
            continue
        name = str(c.get("name") or "").strip()
        value = str(c.get("value") or "")
        domain = str(c.get("domain") or "").strip()
        path = str(c.get("path") or "/") or "/"
        if not name or "instamart.in" not in domain.lower():
            continue
        try:
            session.cookies.set(name, value, domain=domain, path=path)
        except Exception:
            pass


def apply_waf_cookies(session: requests.Session) -> int:
    """Apply the latest shared WAF cookies to a session; return their version."""
    with _waf_lock:
        cookies = list(_waf_cookies)
        version = _waf_version
    if cookies:
        _copy_waf_cookies(session, cookies)
    return version


def _bootstrap_waf_cookies(url: str, timeout: float = 40.0) -> list[dict]:
    """Open ``url`` in headless Chrome to solve the WAF challenge, return cookies."""
    from playwright.sync_api import sync_playwright

    location = json.dumps({
        "lat": config.LAT,
        "lng": config.LON,
        "address": getattr(config, "ADDRESS", ""),
    }, ensure_ascii=False)
    ua = str(getattr(config, "USER_AGENT", "") or "").strip()
    with sync_playwright() as pw:
        browser = None
        errors: list[str] = []
        launch_args = list(_WAF_LAUNCH_ARGS)
        if config.IS_TERMUX:
            launch_args += config.TERMUX_CHROMIUM_FLAGS
            attempts = [{"chromium_sandbox": False}]
        else:
            attempts = [{"channel": "chrome"}, {}]
        for extra in attempts:
            try:
                browser = pw.chromium.launch(headless=True, args=launch_args, **extra)
                break
            except Exception as exc:
                errors.append(f"{extra.get('channel', 'chromium')}: {exc}")
        if browser is None:
            raise RuntimeError("browser launch failed: " + "; ".join(errors)[:300])
        try:
            ctx_kwargs = {
                "viewport": {"width": 1366, "height": 900},
                "locale": "en-IN",
                "geolocation": {"latitude": config.LAT, "longitude": config.LON},
                "permissions": ["geolocation"],
            }
            if ua:
                ctx_kwargs["user_agent"] = ua
            ctx = browser.new_context(**ctx_kwargs)
            try:
                ctx.add_cookies([{
                    "name": "userLocation",
                    "value": location,
                    "domain": "instamart.in",
                    "path": "/",
                }])
            except Exception:
                pass
            page = ctx.new_page()
            page.set_default_timeout(20000)
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
            except Exception:
                # The challenge page reloads itself after solving; navigation
                # errors during that reload are harmless.
                pass
            deadline = time.time() + timeout
            cookies: list[dict] = []
            while time.time() < deadline:
                try:
                    cookies = ctx.cookies()
                except Exception:
                    cookies = []
                if any(c.get("name") == "aws-waf-token" and c.get("value") for c in cookies):
                    time.sleep(0.4)
                    try:
                        cookies = ctx.cookies()
                    except Exception:
                        pass
                    break
                time.sleep(0.5)
            if not any(c.get("name") == "aws-waf-token" and c.get("value") for c in cookies):
                raise RuntimeError("AWS WAF challenge did not complete")
            return cookies
        finally:
            try:
                browser.close()
            except Exception:
                pass


def refresh_waf_cookies(session: requests.Session, url: str, seen_version: int = 0) -> tuple[bool, int]:
    """Ensure the session holds fresh WAF cookies.

    If another worker already refreshed the shared cookie jar while this request
    was waiting, reuse that jar instead of launching another browser. Otherwise
    solve the challenge once in headless Chrome and share the new cookies.
    """
    global _waf_cookies, _waf_version, _waf_last_success, _waf_last_failure, _waf_last_error
    with _waf_lock:
        now = time.time()
        reuse = bool(
            _waf_cookies
            and _waf_version > seen_version
            and now - _waf_last_success < 180.0
        )
        if reuse:
            cookies = list(_waf_cookies)
            version = _waf_version
        elif _waf_cookies and now - _waf_last_failure < 8.0:
            # A bootstrap attempt just failed; reuse the old jar once so a
            # burst of worker threads does not launch browsers back-to-back.
            cookies = list(_waf_cookies)
            version = _waf_version
        else:
            try:
                cookies = _bootstrap_waf_cookies(url)
                _waf_cookies = cookies
                _waf_version += 1
                version = _waf_version
                _waf_last_success = time.time()
                _waf_last_error = ""
            except Exception as exc:
                _waf_last_failure = time.time()
                _waf_last_error = str(exc)[:300]
                return False, seen_version
    _copy_waf_cookies(session, cookies)
    return True, version


# ---------------------------------------------------------------------------
# PDP state parsing (pure)
# ---------------------------------------------------------------------------

def _money(m) -> float | None:
    if not isinstance(m, dict):
        return None
    try:
        units = float(m.get("units") or 0)
        nanos = float(m.get("nanos") or 0)
    except (TypeError, ValueError):
        return None
    value = units + nanos / 1_000_000_000
    return round(value, 2) if value > 0 else None


def _bool_field(obj: dict, key: str) -> bool | None:
    if not isinstance(obj, dict) or key not in obj:
        return None
    val = obj.get(key)
    return val if isinstance(val, bool) else None


def parse_pdp_state(html: str) -> dict | None:
    """Parse ``window.___INITIAL_STATE___`` from an Instamart PDP HTML page."""
    if not html:
        return None
    i = html.find("window.___INITIAL_STATE___")
    if i < 0:
        return None
    j = html.find("{", i)
    if j < 0:
        return None
    try:
        state, _ = json.JSONDecoder().raw_decode(html[j:])
    except Exception:
        return None
    if not isinstance(state, dict):
        return None
    store = state.get("storeDetailsV2") or {}
    if not isinstance(store, dict):
        store = {}
    store_id = str(store.get("storeId") or "").strip()
    primary = store.get("primaryStore") or {}
    if not isinstance(primary, dict):
        primary = {}
    order = primary.get("orderabilityDetails") or {}
    if not isinstance(order, dict):
        order = {}
    status = str(
        order.get("serviceabilityStatus")
        or store.get("serviceabilityStatus")
        or ""
    ).strip()
    up = status.upper()
    serviceable = bool(status) and ("SERVICEABLE" in up) and ("NON_SERVICEABLE" not in up) and ("INVALID" not in up)

    product_v2 = state.get("productV2") or {}
    item = product_v2.get("itemData") if isinstance(product_v2, dict) else None
    if not isinstance(item, dict):
        return {"store_id": store_id, "serviceable": serviceable, "status": status, "item": None}

    variations = item.get("variations") or []
    parsed_vars: list[dict] = []
    for v in variations:
        if not isinstance(v, dict):
            continue
        price_obj = v.get("price") or {}
        if not isinstance(price_obj, dict):
            price_obj = {}
        inv = v.get("inventory") or {}
        if not isinstance(inv, dict):
            inv = {}
        slot = v.get("slotInfo") or {}
        if not isinstance(slot, dict):
            slot = {}
        inv_flag = _bool_field(inv, "inStock")
        if inv_flag is None:
            inv_flag = _bool_field(v, "inStock")
        slot_flag = _bool_field(slot, "isAvail")
        if slot_flag is None:
            slot_flag = _bool_field(v, "isAvail")
        var_in_error = bool(v.get("inError")) if v.get("inError") is not None else False
        parsed_vars.append({
            "spin_id": str(v.get("spinId") or "").strip(),
            "pod_id": str(v.get("podId") or "").strip(),
            "quantity": str(v.get("quantityDescription") or v.get("quantity") or "").strip(),
            "price": _money(price_obj.get("offerPrice")),
            "mrp": _money(price_obj.get("mrp")),
            "inventory_in_stock": inv_flag,
            "slot_avail": slot_flag,
            "in_error": var_in_error,
        })

    item_in_stock = _bool_field(item, "inStock")
    item_is_avail = _bool_field(item, "isAvail")
    item_in_error = bool(item.get("inError")) if item.get("inError") is not None else False
    return {
        "store_id": store_id,
        "serviceable": serviceable,
        "status": status,
        "item": {
            "display_name": str(item.get("displayName") or "").strip(),
            "brand": str(item.get("brand") or "").strip(),
            "product_id": str(item.get("productId") or "").strip(),
            "in_stock": item_in_stock is not False,
            "is_avail": item_is_avail is not False,
            "in_error": item_in_error,
            "variations": parsed_vars,
        },
    }


def pick_variation(parsed: dict, item_id: str, store_id: str) -> dict | None:
    """Find the variation for the requested itemId at our store."""
    item = parsed.get("item") if isinstance(parsed, dict) else None
    if not item:
        return None
    variations = [v for v in (item.get("variations") or []) if isinstance(v, dict)]
    if not variations:
        return None
    target = (item_id or "").strip().upper()
    chosen = None
    for v in variations:
        if str(v.get("spin_id") or "").strip().upper() == target:
            chosen = v
            break
    if chosen is None and len(variations) == 1:
        chosen = variations[0]
    if chosen is None:
        return None
    pod = str(chosen.get("pod_id") or "").strip()
    # The variation must belong to the store serving this location.
    if store_id and pod and pod != str(store_id):
        return None
    if store_id and not pod:
        return None
    return chosen


# ---------------------------------------------------------------------------
# PDP cache
# ---------------------------------------------------------------------------

_pdp_lock = threading.Lock()
_pdp_cache: dict | None = None
_pdp_dirty = 0


def _pdp_ttl() -> float:
    try:
        return float(getattr(config, "INSTAMART_CACHE_TTL", 900) or 0)
    except (TypeError, ValueError):
        return 900.0


def _load_pdp_cache() -> dict:
    global _pdp_cache
    if _pdp_cache is not None:
        return _pdp_cache
    _pdp_cache = {}
    try:
        if PDP_CACHE.exists():
            raw = json.loads(PDP_CACHE.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and raw.get("lat") == config.LAT and raw.get("lon") == config.LON:
                pages = raw.get("pages")
                if isinstance(pages, dict):
                    _pdp_cache = pages
    except Exception:
        _pdp_cache = {}
    return _pdp_cache


def save_pdp_cache() -> None:
    global _pdp_dirty
    with _pdp_lock:
        if _pdp_cache is None:
            return
        ttl = _pdp_ttl()
        now = time.time()
        fresh = {
            k: v for k, v in _pdp_cache.items()
            if isinstance(v, dict) and now - float(v.get("ts", 0)) <= ttl and isinstance(v.get("data"), dict)
        }
        _pdp_cache.clear()
        _pdp_cache.update(fresh)
        _pdp_dirty = 0
        payload = {"lat": config.LAT, "lon": config.LON, "pages": fresh}
    try:
        PDP_CACHE.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix="im_pdp_", suffix=".json", dir=str(PDP_CACHE.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False)
            os.replace(tmp, PDP_CACHE)
        finally:
            try:
                if os.path.exists(tmp):
                    os.unlink(tmp)
            except OSError:
                pass
    except Exception:
        pass


def clear_pdp_cache(disk: bool = True) -> None:
    global _pdp_cache, _pdp_dirty
    with _pdp_lock:
        _pdp_cache = {}
        _pdp_dirty = 0
    if disk:
        try:
            PDP_CACHE.unlink()
        except OSError:
            pass


atexit.register(save_pdp_cache)


def get_cached_pdp(item_id: str) -> dict | None:
    ttl = _pdp_ttl()
    if ttl <= 0:
        return None
    with _pdp_lock:
        entry = _load_pdp_cache().get(item_id)
        if not isinstance(entry, dict):
            return None
        if time.time() - float(entry.get("ts", 0)) > ttl:
            return None
        data = entry.get("data")
        return data if isinstance(data, dict) else None


def put_cached_pdp(item_id: str, parsed: dict) -> None:
    global _pdp_dirty
    if not item_id or not isinstance(parsed, dict):
        return
    with _pdp_lock:
        _load_pdp_cache()[item_id] = {"ts": time.time(), "data": parsed}
        _pdp_dirty += 1
        should_save = _pdp_dirty >= 20
    if should_save:
        save_pdp_cache()
