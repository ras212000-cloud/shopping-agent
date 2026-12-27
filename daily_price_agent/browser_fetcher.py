"""Shared headless-browser page fetcher for sites that bot-block plain HTTP.

Amazon.in serves a small "automated access" interstitial to plain `requests`
from this network, but renders the full product page (with prices) to a real
Chrome browser. When the fast HTTP path is blocked, AmazonChecker falls back
to this module, which drives Chrome through Playwright.

Design:
- One dedicated worker thread owns an asyncio Playwright browser with N
  concurrent pages (default 3). Sync checker threads submit URLs and wait on a
  Future, so the parallel runner and the web server keep working.
- On launch it sets Amazon's delivery pincode to config.PINCODE (Gurgaon
  122011) so buybox prices/availability reflect the real delivery location.
- Images / CSS / fonts / media are blocked to make page loads faster (prices
  are in the server-rendered HTML).
- Uses the installed Chrome first (normal TLS + JS fingerprint), then
  Playwright's bundled Chromium. A persistent profile keeps cookies between
  runs; if that profile is locked (another process is using it), it falls back
  to a throwaway temp profile.
- If Playwright or a browser is unavailable, `fetch()` returns None and the
  checkers degrade to their historical fallback as before. Runtime browser
  failures are recovered automatically on the next call.
"""
from __future__ import annotations

import asyncio
import atexit
import os
import tempfile
import threading
import time
from concurrent.futures import Future
from pathlib import Path

import config

BASE = Path(__file__).resolve().parent
# Local-only profile dir (see config.py); migrated out of the OneDrive repo.
PROFILE_DIR = config.PROFILE_DIR

# Resource types we don't need for server-rendered prices.
_BLOCKED_RESOURCES = {"image", "media", "font", "stylesheet"}

LAUNCH_ARGS = [
    "--disable-blink-features=AutomationControlled",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-extensions",
    "--mute-audio",
]

DEFAULT_CONCURRENCY = int(os.environ.get("BROWSER_CONCURRENCY", "3") or "3")
# Pause each browser worker between page loads. Firing dozens of Amazon pages
# back-to-back with no pause makes Amazon start serving interstitials/captchas,
# after which most fetches fail. A short pause keeps the session healthy.
DEFAULT_DELAY = float(os.environ.get("BROWSER_DELAY", "1.5") or "0")
DEBUG = os.environ.get("BROWSER_DEBUG", "").strip() in ("1", "true", "yes")

# Amazon's lightweight anti-bot interstitial ("Click the button below to
# continue shopping"). Clicking its button sets a cookie and reloads the page.
_CONTINUE_MARKER = "click the button below to continue shopping"
_ROBOT_MARKERS = (
    "enter the characters you see below",
    "sorry, we just need to make sure you're not a robot",
    "type the characters you see in this image",
    "to discuss automated access to amazon data please contact",
)


async def _route_handler(route) -> None:
    try:
        if route.request.resource_type in _BLOCKED_RESOURCES:
            await route.abort()
        else:
            await route.continue_()
    except Exception:
        # Page/context may have closed mid-request; nothing to do.
        pass


class BrowserFetcher:
    def __init__(
        self,
        concurrency: int = DEFAULT_CONCURRENCY,
        wait_selector: str = "#corePrice_feature_div .a-offscreen, #buybox .a-price > .a-offscreen",
        selector_timeout_ms: int = 1500,
        delay: float = DEFAULT_DELAY,
        max_retries: int = 2,
    ) -> None:
        self._concurrency = max(1, min(int(concurrency), 8))
        self._wait_selector = wait_selector
        self._selector_timeout_ms = selector_timeout_ms
        self._delay = max(0.0, float(delay))
        self._max_retries = max(1, int(max_retries))
        self._thread: threading.Thread | None = None
        self._start_lock = threading.Lock()
        self._ready = threading.Event()
        self._init_error = ""          # sticky: playwright missing / launch failed
        self._loop: asyncio.AbstractEventLoop | None = None
        self._aqueue: asyncio.Queue | None = None
        self._stop: asyncio.Event | None = None
        self._location = ""
        self._location_error = ""

    # -- public API ---------------------------------------------------------
    @property
    def init_error(self) -> str:
        return self._init_error

    def fetch(self, url: str, timeout: float = 60.0) -> str | None:
        """Return the rendered HTML for `url`, or None if unavailable."""
        if self._init_error:
            return None
        self._ensure_started()
        if self._init_error:
            return None
        loop, aqueue = self._loop, self._aqueue
        if loop is None or aqueue is None:
            return None
        fut: Future = Future()
        try:
            loop.call_soon_threadsafe(self._enqueue, aqueue, url, fut)
        except Exception:
            return None
        try:
            return fut.result(timeout=timeout)
        except Exception:
            return None

    def close(self) -> None:
        thread = self._thread
        loop = self._loop
        if thread is not None and thread.is_alive():
            if loop is not None:
                try:
                    loop.call_soon_threadsafe(self._request_stop)
                except Exception:
                    pass
            thread.join(timeout=15)

    def status(self) -> dict:
        return {
            "started": self._thread is not None,
            "alive": bool(self._thread and self._thread.is_alive()),
            "error": self._init_error,
            "concurrency": self._concurrency,
            "location": self._location,
            "location_error": self._location_error,
        }

    # -- sync-side helpers --------------------------------------------------
    @staticmethod
    def _enqueue(aqueue: asyncio.Queue, url: str, fut: Future) -> None:
        if not fut.done():
            aqueue.put_nowait((url, fut))

    def _request_stop(self) -> None:
        if self._stop is not None:
            self._stop.set()

    def _ensure_started(self) -> None:
        with self._start_lock:
            alive = self._thread is not None and self._thread.is_alive()
            if not alive and not self._init_error:
                # Fresh start, or restart after a previous browser crash.
                self._ready.clear()
                self._loop = None
                self._aqueue = None
                self._thread = threading.Thread(
                    target=self._run, name="browser-fetcher", daemon=True
                )
                self._thread.start()
                atexit.register(self.close)
        # Phones can be slower than desktops on a cold Chromium start.
        self._ready.wait(timeout=90 if config.IS_TERMUX else 45)

    # -- async browser worker (runs in the dedicated thread) ----------------
    def _run(self) -> None:
        try:
            # Import/launch errors are recorded in _amain; runtime failures
            # leave _init_error empty so the next call restarts the browser.
            asyncio.run(self._amain())
        except Exception:
            pass
        finally:
            self._loop = None
            self._aqueue = None
            self._ready.set()

    async def _launch(self, playwright):
        """Launch a persistent Chrome/Chromium context, trying fallbacks."""
        errors: list[str] = []
        if config.IS_TERMUX:
            # Termux provides Chromium as a package; there is no Google Chrome
            # channel and its sandbox is not usable inside the Android app.
            attempts = [
                ("termux/profile", {"user_data_dir": str(PROFILE_DIR), "chromium_sandbox": False}),
                ("termux/temp", {"user_data_dir": None, "chromium_sandbox": False}),
            ]
        else:
            attempts = [
                ("chrome/profile", {"channel": "chrome", "user_data_dir": str(PROFILE_DIR)}),
                ("chrome/temp", {"channel": "chrome", "user_data_dir": None}),
                ("chromium/temp", {"user_data_dir": None}),
            ]
        for label, cfg in attempts:
            profile = cfg["user_data_dir"]
            try:
                if profile:
                    config.ensure_profile_dir()
                else:
                    profile = tempfile.mkdtemp(prefix="shopping_browser_")
                args = list(LAUNCH_ARGS)
                if config.IS_TERMUX:
                    args += config.TERMUX_CHROMIUM_FLAGS
                kwargs = dict(
                    user_data_dir=profile,
                    headless=True,
                    chromium_sandbox=cfg.get("chromium_sandbox", True),
                    viewport={"width": 1366, "height": 900},
                    args=args,
                )
                if cfg.get("channel"):
                    kwargs["channel"] = cfg["channel"]
                if config.IS_TERMUX:
                    # Keep Amazon on its desktop layout, like the PC run.
                    kwargs["user_agent"] = config.USER_AGENT
                    kwargs["locale"] = "en-IN"
                ctx = await playwright.chromium.launch_persistent_context(**kwargs)
                return ctx, profile
            except Exception as exc:
                errors.append(f"{label}: {exc}")
        raise RuntimeError("; ".join(errors)[:600])

    async def _ensure_location(self, ctx, profile_dir: str | Path) -> None:
        """Set Amazon's delivery pincode to config.PINCODE (persisted per profile)."""
        pincode = str(getattr(config, "PINCODE", "") or "").strip()
        if not pincode:
            return
        profile_path = Path(profile_dir)
        marker = profile_path / ".amazon_pincode"
        try:
            if marker.read_text(encoding="utf-8").strip() == pincode:
                self._location = pincode
                return
        except Exception:
            pass
        page = None
        try:
            page = await self._new_page(ctx)
            await page.goto(
                "https://www.amazon.in/", wait_until="domcontentloaded", timeout=30000
            )
            await page.wait_for_timeout(1200)
            loc = await page.query_selector("#glow-ingress-line2")
            text = (await loc.inner_text()) if loc else ""
            if pincode not in text:
                await page.click("#nav-global-location-popover-link", timeout=8000)
                await page.wait_for_selector("#GLUXZipUpdateInput", timeout=8000)
                await page.fill("#GLUXZipUpdateInput", pincode)
                await page.click("#GLUXZipUpdate input", timeout=8000)
                await page.wait_for_timeout(2500)
                # Close the modal if a confirm/close control exists (it can be
                # hidden when Amazon updates the location in-place).
                for sel in ["#GLUXConfirmClose", "button[name='glowDoneButton']", ".a-button-close"]:
                    try:
                        el = await page.query_selector(sel)
                        if el is not None:
                            await el.evaluate("e => e.click()")
                            await page.wait_for_timeout(600)
                            break
                    except Exception:
                        pass
                # Reload to confirm the new location stuck (cookie/session).
                await page.goto(
                    "https://www.amazon.in/", wait_until="domcontentloaded", timeout=30000
                )
                await page.wait_for_timeout(1200)
                loc = await page.query_selector("#glow-ingress-line2")
                text = (await loc.inner_text()) if loc else ""
            if pincode in text:
                self._location = " ".join(text.replace("\u200c", "").split())
                try:
                    marker.write_text(pincode, encoding="utf-8")
                except Exception:
                    pass
            else:
                self._location_error = f"location not set (page shows {text.strip()!r})"
        except Exception as exc:
            self._location_error = str(exc)[:200]
        finally:
            if page is not None:
                try:
                    await page.close()
                except Exception:
                    pass

    async def _amain(self) -> None:
        try:
            from playwright.async_api import async_playwright
        except Exception as exc:
            self._init_error = f"playwright not importable: {exc}"
            return

        pw = None
        ctx = None
        profile = None
        try:
            pw = await async_playwright().start()
            ctx, profile = await self._launch(pw)
        except Exception as exc:
            self._init_error = f"browser launch failed: {exc}"
            try:
                if pw is not None:
                    await pw.stop()
            except Exception:
                pass
            return

        # Make sure Amazon quotes prices for our delivery pincode.
        await self._ensure_location(ctx, profile)

        aqueue: asyncio.Queue = asyncio.Queue()
        stop = asyncio.Event()
        self._aqueue = aqueue
        self._stop = stop
        self._loop = asyncio.get_running_loop()
        self._ready.set()

        workers = [
            asyncio.create_task(self._worker(ctx, aqueue, stop))
            for _ in range(self._concurrency)
        ]
        try:
            await stop.wait()
        finally:
            for _ in workers:
                aqueue.put_nowait(None)
            await asyncio.gather(*workers, return_exceptions=True)
            # Fail anything still queued so callers don't wait for timeout.
            while not aqueue.empty():
                item = aqueue.get_nowait()
                if item is None:
                    continue
                _, fut = item
                if not fut.done():
                    fut.set_result(None)
            try:
                await ctx.close()
            except Exception:
                pass
            try:
                await pw.stop()
            except Exception:
                pass

    async def _new_page(self, ctx):
        page = await ctx.new_page()
        try:
            await page.route("**/*", _route_handler)
        except Exception:
            pass
        return page

    @staticmethod
    def _log(msg: str) -> None:
        if not DEBUG:
            return
        try:
            out = BASE / "output" / "_browser_debug.log"
            with out.open("a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%H:%M:%S')} {msg}\n")
        except Exception:
            pass

    @staticmethod
    def _blocked_kind(low: str) -> str:
        if _CONTINUE_MARKER in low:
            return "continue"
        for m in _ROBOT_MARKERS:
            if m in low:
                return "robot"
        return ""

    async def _drop_page(self, page) -> None:
        if page is not None:
            try:
                await page.close()
            except Exception:
                pass

    async def _worker(self, ctx, aqueue: asyncio.Queue, stop: asyncio.Event) -> None:
        page = None
        try:
            page = await self._new_page(ctx)
        except Exception:
            # Context is unusable; signal shutdown so the next call restarts.
            stop.set()
            return

        while True:
            item = await aqueue.get()
            if item is None:
                break
            url, fut = item
            if fut.done():
                continue
            if self._delay:
                await asyncio.sleep(self._delay)
            t0 = time.time()
            html = None
            try:
                for attempt in range(self._max_retries):
                    if page is None or page.is_closed():
                        page = await self._new_page(ctx)
                    await page.goto(url, wait_until="domcontentloaded", timeout=30000)
                    try:
                        content = await page.content()
                        if _CONTINUE_MARKER in content.lower():
                            # Pass through Amazon's cookie-setting "Continue shopping" gate.
                            try:
                                await page.click("button, input[type=submit]", timeout=3000)
                            except Exception:
                                try:
                                    await page.click("a:has-text('Continue')", timeout=3000)
                                except Exception:
                                    pass
                            try:
                                await page.wait_for_load_state("domcontentloaded", timeout=15000)
                            except Exception:
                                pass
                            await page.wait_for_timeout(700)
                    except Exception:
                        pass
                    try:
                        await page.wait_for_selector(
                            self._wait_selector, timeout=self._selector_timeout_ms
                        )
                    except Exception:
                        pass
                    html = await page.content()
                    kind = self._blocked_kind(html.lower())
                    if kind and attempt < self._max_retries - 1:
                        # Throttled / challenged: cool down on a fresh page and retry.
                        self._log(f"retry({kind}) {url} attempt={attempt + 1}")
                        await self._drop_page(page)
                        page = None
                        await asyncio.sleep(4.0 + 2.0 * attempt)
                        continue
                    if kind:
                        self._log(f"blocked({kind}) {url} after {attempt + 1} tries")
                    break
                self._log(
                    f"ok {time.time() - t0:.1f}s len={len(html or '')} {url}"
                )
                if not fut.done():
                    fut.set_result(html)
            except Exception as exc:
                self._log(f"error {time.time() - t0:.1f}s {url} {str(exc)[:120]}")
                if not fut.done():
                    fut.set_result(None)
                # If the page/browser died or timed out, rebuild the page; if
                # that fails, stop the loop so the next fetch restarts the browser.
                try:
                    await self._drop_page(page)
                    page = None
                    page = await self._new_page(ctx)
                except Exception:
                    stop.set()
                    break

        await self._drop_page(page)


_fetcher: BrowserFetcher | None = None
_fetcher_lock = threading.Lock()


def get_fetcher() -> BrowserFetcher:
    global _fetcher
    if _fetcher is None:
        with _fetcher_lock:
            if _fetcher is None:
                _fetcher = BrowserFetcher()
    return _fetcher


def fetch_with_browser(url: str, timeout: float = 100.0) -> str | None:
    """Fetch a page through the shared headless browser (None if unavailable)."""
    return get_fetcher().fetch(url, timeout=timeout)


def browser_status() -> dict:
    """Diagnostic info for notes/logs."""
    f = _fetcher
    if f is None:
        return {"started": False, "error": ""}
    return f.status()
