"""
Scrape Flipkart 'My Orders' using YOUR logged-in Chrome profile (one-time import).

Because Flipkart has no order-history export, this opens a browser with your
existing Chrome profile (so you stay logged in), walks the My Orders page,
loads all pages, and writes:

  output/flipkart_orders.csv   - structured order lines
  output/flipkart_orders_raw.json - raw captured API responses (for debugging)

Usage:
  1. CLOSE Google Chrome completely (the script needs the profile unlocked).
  2. Run: python scrape_flipkart_orders.py
  3. A Chrome window opens with your profile. If Flipkart asks you to log in,
     do it once in that window; the script continues automatically.
  4. Reopen Chrome when done.

Options:
  python scrape_flipkart_orders.py --headless
  python scrape_flipkart_orders.py --user-data-dir "C:\\Users\\ras_2\\AppData\\Local\\Google\\Chrome\\User Data"
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"
DEFAULT_USER_DATA = Path(r"C:\Users\ras_2\AppData\Local\Google\Chrome\User Data")
ORDERS_URL = "https://www.flipkart.com/account/orders"

ORDER_ID_RE = re.compile(r"\bOD\d{8,}\b")
DATE_RE = re.compile(r"\b(\d{1,2}\s+[A-Za-z]{3},?\s+\d{4})\b")
PRICE_RE = re.compile(r"(?:Rs\.?|₹)\s*([\d,]+(?:\.\d{1,2})?)")


def extract_orders_js() -> str:
    return r"""
() => {
  const out = [];
  const seen = new Set();
  const nodes = Array.from(document.querySelectorAll('div,li,section,article'));
  for (const el of nodes) {
    const txt = (el.innerText || '').trim();
    const idm = txt.match(/Order\s*ID\s*[:\-]?\s*(OD\d{8,})/i) || txt.match(/\b(OD\d{10,})\b/);
    if (!idm) continue;
    const oid = idm[1];
    if (seen.has(oid)) continue;
    // choose the smallest element that contains a product link
    const links = Array.from(el.querySelectorAll('a[href*="/p/"], a[href*="/product/"]'));
    if (!links.length) continue;
    seen.add(oid);
    const priceMatch = txt.match(/(?:Rs\.?|₹)\s*([\d,]+(?:\.\d{1,2})?)/);
    const dateMatch = txt.match(/\b(\d{1,2}\s+[A-Za-z]{3},?\s+\d{4})\b/);
    const statuses = ['Delivered','Shipped','Cancelled','Returned','Out for delivery','Pending','Placed'];
    const status = statuses.find(s => txt.includes(s)) || '';
    const items = links.map(a => ({
      name: (a.innerText || a.getAttribute('title') || '').trim().slice(0,200),
      url: a.href.startsWith('http') ? a.href : ('https://www.flipkart.com' + a.getAttribute('href'))
    })).filter(x => x.name && /flipkart\.com/.test(x.url));
    out.push({
      order_id: oid,
      date: dateMatch ? dateMatch[1] : '',
      status,
      price: priceMatch ? priceMatch[1].replace(/,/g,'') : '',
      items,
      raw_text: txt.slice(0, 1200)
    });
  }
  return out;
}
"""


def flatten_orders(records: list[dict]) -> list[dict]:
    rows = []
    for r in records:
        items = r.get("items") or []
        if not items:
            items = [{"name": "(item link not captured)", "url": ""}]
        for it in items:
            rows.append({
                "platform": "flipkart_minutes" if "minutes" in (r.get("raw_text", "") + " " + it.get("name", "")).lower() else "flipkart",
                "order_id": r.get("order_id", ""),
                "order_date": r.get("date", ""),
                "status": r.get("status", ""),
                "item_name": it.get("name", ""),
                "price_inr": r.get("price", ""),
                "product_url": it.get("url", ""),
            })
    return rows


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--user-data-dir", type=Path, default=DEFAULT_USER_DATA)
    ap.add_argument("--profile-directory", default="Default")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--max-scrolls", type=int, default=60, help="Max times to scroll/click 'Load more'.")
    ap.add_argument("--timeout", type=int, default=120, help="Seconds to wait for initial login/load.")
    args = ap.parse_args()

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    api_responses: list[dict] = []

    def on_response(response) -> None:
        try:
            if response.request.resource_type not in ("xhr", "fetch"):
                return
            url = response.url
            if "order" not in url.lower() and "orders" not in url.lower():
                return
            body = response.json()
            api_responses.append({"url": url, "body": body})
        except Exception:
            pass

    with sync_playwright() as p:
        print(f"Launching Chrome with profile: {args.user_data_dir} ({args.profile_directory})")
        ctx = p.chromium.launch_persistent_context(
            user_data_dir=str(args.user_data_dir),
            channel="chrome",
            headless=args.headless,
            args=["--profile-directory=" + args.profile_directory],
            viewport={"width": 1400, "height": 1000},
            timeout=args.timeout * 1000,
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.on("response", on_response)

        print(f"Opening {ORDERS_URL} ...")
        page.goto(ORDERS_URL, wait_until="domcontentloaded", timeout=args.timeout * 1000)

        # Wait until orders are visible or login is needed
        deadline = time.time() + args.timeout
        while time.time() < deadline:
            try:
                if page.locator("text=Order ID").count() > 0 or page.locator("text=OD").count() > 0:
                    break
            except Exception:
                pass
            time.sleep(2)
        else:
            print("WARNING: no order text detected after timeout. Check the browser window; log in if needed.")
            if not args.headless:
                input("Press Enter here once you are logged in and My Orders is showing ...")

        print("Scrolling / loading all orders ...")
        last_count = 0
        stable = 0
        for i in range(args.max_scrolls):
            try:
                page.mouse.wheel(0, 4000)
                time.sleep(0.7)
                # click 'Load more' / 'Next' if present
                for sel in ["text=Load More", "text=Load more", "button:has-text('Next')", "a:has-text('Next')"]:
                    try:
                        loc = page.locator(sel)
                        if loc.count() > 0 and loc.first.is_visible():
                            loc.first.click(timeout=2000)
                            time.sleep(1.0)
                            break
                    except Exception:
                        pass
                cnt = len(page.evaluate(extract_orders_js()))
            except Exception:
                cnt = 0
            if cnt == last_count:
                stable += 1
            else:
                stable = 0
                last_count = cnt
            if i % 5 == 0:
                print(f"  scroll {i+1}/{args.max_scrolls}: {cnt} orders captured")
            if stable >= 4:
                print("  no more orders loading; stopping")
                break

        records = page.evaluate(extract_orders_js())
        ctx.close()

    # de-dupe
    dedup = {}
    for r in records:
        dedup[r["order_id"]] = r
    records = list(dedup.values())
    rows = flatten_orders(records)

    with (OUTPUT_DIR / "flipkart_orders.csv").open("w", newline="", encoding="utf-8") as f:
        cols = ["platform", "order_id", "order_date", "status", "item_name", "price_inr", "product_url"]
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow(r)

    with (OUTPUT_DIR / "flipkart_orders_raw.json").open("w", encoding="utf-8") as f:
        json.dump({"dom_records": records, "api_responses": api_responses}, f, ensure_ascii=False, indent=2)

    print(f"\nCaptured {len(records)} orders / {len(rows)} item lines")
    print(f"Wrote {OUTPUT_DIR / 'flipkart_orders.csv'}")
    print(f"Wrote {OUTPUT_DIR / 'flipkart_orders_raw.json'} ({len(api_responses)} API responses)")
    if not records:
        print("No orders found. Re-run with --headless removed and check the browser window; paste any error here.")


if __name__ == "__main__":
    main()
