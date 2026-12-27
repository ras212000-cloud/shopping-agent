"""Blinkit catalogue search through a real headless browser.

Blinkit's search endpoint (``POST /v1/layout/search``) needs the cookies and
origin of a normal blinkit.com page, so plain ``requests`` is blocked. This
module keeps one or two Playwright Chrome pages open on a dedicated worker
thread each and runs the in-page ``fetch`` for every search query. The queue is
shared by all checker threads (the parallel runner and the live web server), so
the browser is launched once per process and searches are politely spaced out.

Search results are cached on disk (``output/blinkit_cache.json``) for
``config.BLINKIT_CACHE_TTL`` seconds so a restart of the local server does not
re-query the same products; a forced refresh clears the cache.

If Playwright / Chrome is unavailable or Blinkit blocks the network, ``search``
returns None and the checker silently omits Blinkit for those items.
"""
from __future__ import annotations

import atexit
import json
import os
import queue
import re
import tempfile
import threading
import time
from concurrent.futures import Future
from pathlib import Path

import config

BASE = Path(__file__).resolve().parent
CACHE_PATH = config.OUTPUT_DIR / "blinkit_cache.json"
DEBUG = os.environ.get("BLINKIT_DEBUG", "").strip() in ("1", "true", "yes")

LAUNCH_ARGS = [
    "--disable-blink-features=AutomationControlled",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-extensions",
    "--mute-audio",
]

_JS_FETCH = """async (args) => {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), 12000);
  try {
    const r = await fetch(
      'https://blinkit.com/v1/layout/search?q=' + encodeURIComponent(args.q) + '&search_type=type_to_search',
      {
        method: 'POST',
        headers: {
          'content-type': 'application/json',
          'lat': args.lat,
          'lon': args.lon,
          'app_client': 'consumer_web',
          'accept': 'application/json'
        },
        body: '{}',
        signal: ctl.signal
      }
    );
    const t = await r.text();
    clearTimeout(timer);
    return {status: r.status, text: t};
  } catch (e) {
    clearTimeout(timer);
    return {status: 0, text: String(e)};
  }
}"""


def _log(msg: str) -> None:
    if not DEBUG:
        return
    try:
        out = config.OUTPUT_DIR / "_blinkit_debug.log"
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%H:%M:%S')} {msg}\n")
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------

_cache_lock = threading.Lock()
_cache: dict | None = None
_dirty_since_save = 0


def _cache_ttl() -> float:
    try:
        return float(getattr(config, "BLINKIT_CACHE_TTL", 900) or 0)
    except (TypeError, ValueError):
        return 900.0


def _load_cache() -> dict:
    global _cache
    if _cache is not None:
        return _cache
    _cache = {}
    try:
        if CACHE_PATH.exists():
            raw = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and raw.get("lat") == config.LAT and raw.get("lon") == config.LON:
                entries = raw.get("queries") or {}
                if isinstance(entries, dict):
                    _cache = entries
    except Exception:
        _cache = {}
    return _cache


def save_cache() -> None:
    """Persist the search cache (best effort, atomic replace)."""
    global _dirty_since_save
    with _cache_lock:
        if _cache is None:
            return
        ttl = _cache_ttl()
        now = time.time()
        fresh = {
            q: e for q, e in _cache.items()
            if isinstance(e, dict) and now - float(e.get("ts", 0)) <= ttl and e.get("cards")
        }
        _cache.clear()
        _cache.update(fresh)
        _dirty_since_save = 0
        payload = {"lat": config.LAT, "lon": config.LON, "queries": fresh}
    try:
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix="blinkit_cache_", suffix=".json", dir=str(CACHE_PATH.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False)
            os.replace(tmp, CACHE_PATH)
        finally:
            try:
                if os.path.exists(tmp):
                    os.unlink(tmp)
            except OSError:
                pass
    except Exception:
        pass


def clear_cache(disk: bool = True) -> None:
    """Drop cached search responses (called on a forced live refresh)."""
    global _cache, _dirty_since_save
    with _cache_lock:
        _cache = {}
        _dirty_since_save = 0
    if disk:
        try:
            CACHE_PATH.unlink()
        except OSError:
            pass


def _cache_key(query: str) -> str:
    return re.sub(r"\s+", " ", (query or "").strip().lower())


def get_cached(query: str) -> list[dict] | None:
    key = _cache_key(query)
    if not key:
        return None
    ttl = _cache_ttl()
    if ttl <= 0:
        return None
    with _cache_lock:
        entry = _load_cache().get(key)
        if not isinstance(entry, dict):
            return None
        if time.time() - float(entry.get("ts", 0)) > ttl:
            return None
        cards = entry.get("cards")
        return cards if isinstance(cards, list) else None


def put_cached(query: str, cards: list[dict]) -> None:
    global _dirty_since_save
    key = _cache_key(query)
    if not key:
        return
    with _cache_lock:
        _load_cache()[key] = {"ts": time.time(), "cards": cards}
        _dirty_since_save += 1
        should_save = _dirty_since_save >= 20
    if should_save:
        save_cache()


atexit.register(save_cache)


# ---------------------------------------------------------------------------
# Search-result parsing (pure function, easy to unit test)
# ---------------------------------------------------------------------------

def _text(value) -> str:
    if isinstance(value, dict):
        value = value.get("text")
    return str(value or "").strip()


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return s[:90].strip("-") or "product"


def blinkit_product_url(name: str, product_id: str) -> str:
    return f"https://blinkit.com/prn/{slugify(name)}/prid/{product_id}"


def parse_product_cards(payload: dict) -> list[dict]:
    """Turn a Blinkit search API JSON response into flat product cards."""
    from checkers.matching import parse_sizes
    from checkers.base import BaseChecker

    response = payload.get("response") if isinstance(payload, dict) else None
    snippets = (response or {}).get("snippets") if isinstance(response, dict) else None
    cards: list[dict] = []
    if not isinstance(snippets, list):
        return cards
    for idx, snippet in enumerate(snippets):
        if not isinstance(snippet, dict):
            continue
        if snippet.get("widget_type") != "product_card_snippet_type_2":
            continue
        data = snippet.get("data") or {}
        if not isinstance(data, dict):
            continue
        cart = (((data.get("atc_action") or {}).get("add_to_cart") or {}).get("cart_item") or {})
        identity = data.get("identity") or {}
        meta = data.get("meta") or {}
        click = data.get("click_action") or {}
        deeplink = (click.get("blinkit_deeplink") or {}).get("url") or ""

        product_id = str(
            identity.get("id")
            or meta.get("product_id")
            or data.get("product_id")
            or cart.get("product_id")
            or ""
        ).strip()
        if not product_id:
            m = re.search(r"product_id=(\d+)", str(deeplink))
            if m:
                product_id = m.group(1)
        if not product_id:
            continue

        name = _text(data.get("name")) or str(cart.get("product_name") or cart.get("display_name") or "").strip()
        if not name:
            continue
        variant = _text(data.get("variant")) or str(cart.get("unit") or "").strip()
        brand = _text(data.get("brand_name")) or str(cart.get("brand") or "").strip()

        price = BaseChecker.parse_price(_text(data.get("normal_price")))
        if price is None:
            try:
                price = float(cart.get("price")) if cart.get("price") is not None else None
            except (TypeError, ValueError):
                price = None
        if price is None:
            continue
        mrp = BaseChecker.parse_price(_text(data.get("mrp")))
        if mrp is None:
            try:
                mrp = float(cart.get("mrp")) if cart.get("mrp") is not None else None
            except (TypeError, ValueError):
                mrp = None

        inventory = data.get("inventory")
        if inventory is None:
            inventory = cart.get("inventory")
        try:
            inventory = int(inventory) if inventory is not None else None
        except (TypeError, ValueError):
            inventory = None
        state = str(data.get("product_state") or "").lower()
        sold_out = bool(data.get("is_sold_out")) or state in ("out_of_stock", "sold_out", "unavailable")
        in_stock = (not sold_out) and (inventory is None or inventory > 0)

        parts: list[str] = []
        if brand and brand.lower() not in name.lower():
            parts.append(brand)
        parts.append(name)
        if variant and variant.lower() not in name.lower():
            parts.append(variant)
        text = " ".join(parts)
        sizes = parse_sizes(variant)
        if not sizes:
            sizes = parse_sizes(text)
        if not sizes:
            sizes = []
        cards.append({
            "order": idx,
            "product_id": product_id,
            "name": name,
            "variant": variant,
            "brand": brand,
            "text": text,
            "price": float(price),
            "mrp": mrp,
            "inventory": inventory,
            "in_stock": bool(in_stock),
            "merchant_type": data.get("merchant_type") or "",
            "url": blinkit_product_url(name, product_id),
            "sizes": [{"base": s.base, "kind": s.kind, "packs": s.packs, "text": s.text} for s in sizes],
        })
    return cards


# ---------------------------------------------------------------------------
# Browser worker pool
# ---------------------------------------------------------------------------

class BlinkitFetcher:
    def __init__(self, workers: int | None = None, delay: float | None = None) -> None:
        try:
            default_workers = int(os.environ.get("BLINKIT_WORKERS", "2") or "2")
        except ValueError:
            default_workers = 2
        self._workers = max(1, min(int(workers or default_workers), 4))
        try:
            self._delay = float(os.environ.get("BLINKIT_DELAY", "0.7") or "0.7") if delay is None else float(delay)
        except ValueError:
            self._delay = 0.7
        self._delay = max(0.0, self._delay)
        self._q: queue.Queue = queue.Queue()
        self._start_lock = threading.Lock()
        self._started = False
        self._cond = threading.Condition()
        self._launched = 0
        self._failed = 0
        self._active = self._workers
        self._init_error = ""
        self._threads: list[threading.Thread] = []
        # Circuit breaker: if several searches in a row fail at the transport
        # level (blocked/blocked IP/API change), stop retrying every remaining
        # item and let the checker simply omit Blinkit for this run.
        self._fail_lock = threading.Lock()
        self._consecutive_fail = 0
        self._blocked = False

    # -- public API ---------------------------------------------------------
    @property
    def init_error(self) -> str:
        return self._init_error

    def search(self, query: str, timeout: float | None = None) -> dict | None:
        """Return the parsed JSON response for a search query, or None."""
        query = (query or "").strip()
        if not query or self._init_error:
            return None
        self._ensure_started()
        if self._init_error:
            return None
        fut: Future = Future()
        with self._fail_lock:
            if self._blocked or self._init_error:
                return None
            self._q.put((query, fut))
        if timeout is None:
            queued = self._q.qsize()
            timeout = 60.0 + queued * max(1.4, self._delay + 0.8) / max(1, self._workers)
        try:
            return fut.result(timeout=timeout)
        except Exception:
            return None

    def close(self) -> None:
        if not self._started:
            return
        for _ in self._threads:
            try:
                self._q.put(None)
            except Exception:
                pass
        for t in self._threads:
            t.join(timeout=8)

    # -- lifecycle ----------------------------------------------------------
    def _ensure_started(self) -> None:
        with self._start_lock:
            if self._started or self._init_error:
                return
            self._started = True
            for idx in range(self._workers):
                t = threading.Thread(target=self._run, args=(idx,), name=f"blinkit-{idx}", daemon=True)
                t.start()
                self._threads.append(t)
        deadline = time.time() + 60.0
        with self._cond:
            while self._launched == 0 and self._failed < self._workers:
                remaining = deadline - time.time()
                if remaining <= 0:
                    break
                self._cond.wait(timeout=remaining)
            if self._launched == 0:
                self._init_error = self._init_error or "blinkit browser launch failed"

    def _record_launch(self) -> None:
        with self._cond:
            self._launched += 1
            self._cond.notify_all()

    def _record_failure(self, message: str) -> None:
        with self._cond:
            self._failed += 1
            if not self._init_error and message:
                self._init_error = message[:300]
            self._cond.notify_all()

    def _drain_and_stop(self) -> None:
        """Resolve every queued search with None and wake idle workers."""
        while True:
            try:
                task = self._q.get_nowait()
            except queue.Empty:
                break
            if task is None:
                continue
            _, fut = task
            if not fut.done():
                fut.set_result(None)
        for _ in range(self._workers):
            try:
                self._q.put(None)
            except Exception:
                break

    def _note_result(self, ok: bool) -> bool:
        """Track consecutive transport failures; return True once blocked."""
        should_block = False
        with self._fail_lock:
            if self._blocked:
                return True
            if ok:
                self._consecutive_fail = 0
                return False
            self._consecutive_fail += 1
            if self._consecutive_fail >= 3:
                self._blocked = True
                if not self._init_error:
                    self._init_error = "blinkit searches blocked or unavailable"
                should_block = True
        if should_block:
            _log("circuit breaker tripped: 3 consecutive failed searches")
            self._drain_and_stop()
        return should_block

    def _worker_done(self) -> None:
        with self._cond:
            self._active -= 1
            if self._active <= 0 and not self._init_error:
                self._init_error = "all blinkit browser workers stopped"
            self._cond.notify_all()
        if self._active <= 0:
            # Unblock any caller still waiting on a queued future.
            self._drain_and_stop()

    # -- browser worker -----------------------------------------------------
    @staticmethod
    def _launch_browser(playwright):
        errors: list[str] = []
        args = list(LAUNCH_ARGS)
        if config.IS_TERMUX:
            # Termux's Playwright uses the system Chromium package; skip the
            # Google Chrome channel and disable the unusable sandbox.
            args += config.TERMUX_CHROMIUM_FLAGS
            attempts = [("termux-chromium", {"chromium_sandbox": False})]
        else:
            attempts = [
                ("chrome", {"channel": "chrome"}),
                ("chromium", {}),
            ]
        for label, extra in attempts:
            try:
                kwargs = dict(headless=True, args=args, **extra)
                return playwright.chromium.launch(**kwargs)
            except Exception as exc:
                errors.append(f"{label}: {exc}")
        raise RuntimeError("; ".join(errors)[:500])

    @staticmethod
    def _open_search_page(page) -> None:
        try:
            page.goto("https://blinkit.com/s/?q=bread", wait_until="domcontentloaded", timeout=45000)
        except Exception:
            page.goto("https://blinkit.com/", wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(3000)

    def _run(self, idx: int) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except Exception as exc:
            self._record_failure(f"playwright not importable: {exc}")
            self._worker_done()
            return
        browser = None
        page = None
        ctx = None
        launched = False
        try:
            pw_cm = sync_playwright()
            pw = pw_cm.start()
            try:
                browser = self._launch_browser(pw)
                ctx = browser.new_context(
                    user_agent=config.USER_AGENT,
                    viewport={"width": 1280, "height": 900},
                    locale="en-IN",
                    geolocation={"latitude": config.LAT, "longitude": config.LON},
                    permissions=["geolocation"],
                )
                page = ctx.new_page()
                page.set_default_timeout(15000)
                self._open_search_page(page)
                self._record_launch()
                launched = True
                self._loop(page, ctx)
            finally:
                try:
                    if browser is not None:
                        browser.close()
                except Exception:
                    pass
                try:
                    pw.stop()
                except Exception:
                    pass
        except Exception as exc:
            _log(f"worker {idx} failed: {str(exc)[:200]}")
            if not launched:
                self._record_failure(str(exc))
        finally:
            self._worker_done()

    def _recreate_page(self, ctx, page):
        try:
            if page is not None and not page.is_closed():
                page.close()
        except Exception:
            pass
        new_page = ctx.new_page()
        new_page.set_default_timeout(15000)
        self._open_search_page(new_page)
        return new_page

    def _loop(self, page, ctx) -> None:
        while True:
            task = self._q.get()
            if task is None:
                return
            query, fut = task
            if fut.done():
                continue
            if self._blocked:
                if not fut.done():
                    fut.set_result(None)
                return
            if self._delay:
                time.sleep(self._delay)
            result, page = self._search_once(page, ctx, query)
            if not isinstance(result, dict) and not self._blocked:
                # One retry on a fresh page (page timeout / aborted fetch).
                try:
                    page = self._recreate_page(ctx, page)
                    result, page = self._search_once(page, ctx, query)
                except Exception as exc:
                    _log(f"recreate failed: {str(exc)[:160]}")
                    result = None
            if not fut.done():
                fut.set_result(result if isinstance(result, dict) else None)
            if self._note_result(isinstance(result, dict)):
                return

    def _search_once(self, page, ctx, query: str) -> tuple[dict | None, object]:
        args = {"q": query, "lat": f"{config.LAT:.6f}", "lon": f"{config.LON:.6f}"}
        for attempt in range(2):
            try:
                if page is None or page.is_closed():
                    page = self._recreate_page(ctx, page)
                res = page.evaluate(_JS_FETCH, args)
            except Exception as exc:
                _log(f"evaluate failed for {query!r}: {str(exc)[:160]}")
                try:
                    page = self._recreate_page(ctx, page)
                    continue
                except Exception:
                    return None, page
            status = int(res.get("status") or 0) if isinstance(res, dict) else 0
            text = (res.get("text") or "") if isinstance(res, dict) else ""
            if status == 200:
                try:
                    data = json.loads(text)
                    return (data if isinstance(data, dict) else None), page
                except Exception:
                    _log(f"bad json for {query!r}: {text[:120]!r}")
                    return None, page
            if status in (429, 500, 502, 503, 504) and attempt == 0:
                time.sleep(2.5)
                continue
            _log(f"http {status} for {query!r}: {text[:140]!r}")
            return None, page
        return None, page


_fetcher: BlinkitFetcher | None = None
_fetcher_lock = threading.Lock()


def get_fetcher() -> BlinkitFetcher:
    global _fetcher
    if _fetcher is None:
        with _fetcher_lock:
            if _fetcher is None:
                _fetcher = BlinkitFetcher()
                atexit.register(_close_fetcher)
    return _fetcher


def _close_fetcher() -> None:
    f = _fetcher
    if f is not None:
        try:
            f.close()
        except Exception:
            pass


def search_cards(query: str) -> list[dict] | None:
    """Return parsed Blinkit product cards for a query (cache + browser)."""
    key = _cache_key(query)
    cached = get_cached(key)
    if cached is not None:
        return cached
    fetcher = get_fetcher()
    if fetcher.init_error:
        return None
    payload = fetcher.search(query)
    if not payload:
        return None
    cards = parse_product_cards(payload)
    put_cached(key, cards)
    return cards
