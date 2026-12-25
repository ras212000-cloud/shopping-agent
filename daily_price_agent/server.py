"""Local live-price web server for the shopping page.

Runs with Python's standard library only (no Flask). It serves the shopping
page and a JSON API that fetches prices LIVE from Amazon / Flipkart / Minutes
and the quick-commerce catalogues (Blinkit / Instamart) when the page is opened
or when "Refresh" is pressed.

Run:
  python server.py                       # checks ALL watchlist items (limit 0), localhost only
  python server.py --port 8765 --limit 25 --workers 8   # or only the top N
  python server.py --host 0.0.0.0        # also expose to your Wi-Fi (NO auth - trusted LAN only)

Then open http://localhost:8765. From a phone on the same Wi-Fi, start with
--host 0.0.0.0 and open http://<your-PC-IP>:8765 (the server prints the URL).

Why a server is needed: browsers cannot scrape Amazon/Flipkart directly (CORS
and bot protection), so the page asks this server for live prices.

API:
  GET /api/prices            -> cached data + refresh status (starts a refresh
                                if the cache is older than --ttl seconds)
  GET /api/prices?refresh=1  -> force a refresh, returns immediately
  GET /api/health            -> status
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import config
from checker_runner import build_payload, check_items, clear_live_caches

BASE = Path(__file__).resolve().parent
PAGE = BASE / "output" / "shopping_page.html"
PRICES = BASE / "output" / "prices.json"

STATE = {
    "data": None,
    "updated": 0.0,       # epoch seconds of last successful live refresh
    "refreshing": False,
    "progress": 0,
    "total": 0,
    "error": "",
    "last_started": 0.0,
}
LOCK = threading.Lock()
SETTINGS = {"limit": 0, "workers": 8, "ttl": 1800}  # limit 0 = all watchlist items


def load_watchlist() -> list[dict]:
    path = config.WATCHLIST_PATH
    if not path.exists():
        path = config.WATCHLIST_FALLBACK
    with path.open(encoding="utf-8") as f:
        data = json.load(f)
    normalized = []
    for row in data:
        if "amazon" in row or "flipkart" in row:
            normalized.append(row)
        else:
            asin = row.get("asin", "")
            normalized.append({
                "name": row.get("name", ""),
                "total_buy_count_12m": row.get("buy_count", 0),
                "amazon": {
                    "asin": asin,
                    "avg_price_inr": row.get("avg_price"),
                    "product_url": row.get("url") or f"https://www.amazon.in/dp/{asin}",
                    "add_to_cart_url": row.get("add_to_cart_url", ""),
                },
                "flipkart": None,
            })
    return normalized


def _refresh_worker(limit: int, workers: int, force: bool = False) -> None:
    try:
        if force:
            clear_live_caches()
        all_items = load_watchlist()
        items = all_items if limit <= 0 else all_items[:limit]
        with LOCK:
            STATE["total"] = len(items)
            STATE["progress"] = 0
        output, errors = check_items(
            items, max_workers=workers,
            progress_cb=lambda done, total: STATE.update(progress=done, total=total),
        )
        payload = build_payload(output, config.PINCODE, config.CITY, errors)
        with LOCK:
            STATE["data"] = payload
            STATE["updated"] = time.time()
            STATE["error"] = ""
        PRICES.parent.mkdir(parents=True, exist_ok=True)
        PRICES.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as exc:
        with LOCK:
            STATE["error"] = str(exc)
    finally:
        with LOCK:
            STATE["refreshing"] = False


def start_refresh(limit: int | None = None, workers: int | None = None, force: bool = False) -> bool:
    """Start a background refresh if one is not already running."""
    with LOCK:
        if STATE["refreshing"]:
            return False
        STATE["refreshing"] = True
        STATE["progress"] = 0
        STATE["last_started"] = time.time()
    eff_limit = SETTINGS["limit"] if limit is None else limit
    eff_workers = SETTINGS["workers"] if not workers else workers
    threading.Thread(
        target=_refresh_worker,
        args=(eff_limit, eff_workers, force),
        daemon=True,
    ).start()
    return True


def snapshot() -> dict:
    with LOCK:
        data = STATE["data"]
        updated = STATE["updated"]
        age = int(time.time() - updated) if updated else None
        return {
            "status": "ok",
            "refreshing": STATE["refreshing"],
            "progress": STATE["progress"],
            "total": STATE["total"],
            "error": STATE["error"],
            "updated": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(updated)) if updated else None,
            "age_seconds": age,
            "data": data,
        }


class Handler(BaseHTTPRequestHandler):
    server_version = "ShoppingAgent/1.0"

    def log_message(self, fmt, *args):  # quieter console
        if "/api/" in (args[0] if args else ""):
            return
        super().log_message(fmt, *args)

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        # Same-origin only: never expose the API to arbitrary websites via CORS.
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj: dict) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _static(self, path: str) -> bool:
        """Serve the PWA assets (manifest, service worker, icons) from output/."""
        if path == "/favicon.ico":
            rel = "icons/favicon.ico"
        elif path == "/manifest.webmanifest":
            rel = "manifest.webmanifest"
        elif path == "/sw.js":
            rel = "sw.js"
        elif path.startswith("/icons/"):
            rel = path.lstrip("/")
        else:
            return False
        root = PAGE.parent.resolve()
        target = (root / rel).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            return False
        if not target.is_file():
            return False
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if rel == "manifest.webmanifest":
            ctype = "application/manifest+json"
        elif rel == "sw.js":
            ctype = "text/javascript; charset=utf-8"
        self._send(200, target.read_bytes(), ctype)
        return True

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path in ("/", "/index.html", "/shopping_page.html"):
            if not PAGE.exists():
                self._send(500, b"Shopping page not built. Run: python build_shopping_page.py", "text/plain")
                return
            self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            return

        if path == "/api/health":
            self._json(200, snapshot())
            return

        if path == "/api/prices":
            force = qs.get("refresh", ["0"])[0] in ("1", "true", "yes")
            snap = snapshot()
            age = snap["age_seconds"]
            stale = age is None or age > SETTINGS["ttl"]
            if force or (stale and not snap["refreshing"]):
                start_refresh(force=force)
                snap = snapshot()
            self._json(200, snap)
            return

        if self._static(path):
            return

        self._send(404, b"Not found", "text/plain")


def local_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--host",
        default="127.0.0.1",
        help="Bind address. Default 127.0.0.1 = this PC only. "
             "Use 0.0.0.0 to expose to your Wi-Fi/LAN (no authentication - trusted networks only).",
    )
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--limit", type=int, default=config.MAX_ITEMS, help="Max items per refresh (0 = all)")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--ttl", type=int, default=1800, help="Seconds before cached prices are considered stale")
    ap.add_argument("--no-warmup", action="store_true", help="Do not fetch prices on startup")
    args = ap.parse_args()
    SETTINGS.update(limit=args.limit, workers=args.workers, ttl=args.ttl)

    # Load the last saved snapshot so the page has instant data.
    if PRICES.exists():
        try:
            STATE["data"] = json.loads(PRICES.read_text(encoding="utf-8"))
            STATE["updated"] = PRICES.stat().st_mtime
        except Exception:
            pass

    if not args.no_warmup:
        # Only fetch on startup when there is no snapshot yet or it is stale;
        # a fresh prices.json (e.g. just written by main.py) is reused as-is.
        age = (time.time() - STATE["updated"]) if STATE["updated"] else None
        if age is None or age > SETTINGS["ttl"]:
            start_refresh()

    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    print("=" * 60)
    print("  Shopping live-price server running")
    print(f"  On this PC : http://localhost:{args.port}")
    if args.host in ("0.0.0.0", "::", ""):
        print(f"  On Wi-Fi   : http://{local_ip()}:{args.port}   (phone/tablet)")
        print("  WARNING: exposed to your LAN with NO password - use trusted Wi-Fi only.")
    else:
        print(f"  Bound to {args.host} only (not reachable from other devices).")
        print("  Phone on same Wi-Fi? Restart with: --host 0.0.0.0  (no auth, trusted Wi-Fi only)")
    print(f"  Items/refresh: {args.limit} · workers: {args.workers} · cache TTL: {args.ttl}s")
    print("  Press Ctrl+C to stop.")
    print("=" * 60)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
