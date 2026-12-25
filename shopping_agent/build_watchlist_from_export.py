"""
Build a frequent-buy watchlist from the Amazon 'Your Orders' data export.

Input:  C:\\Users\\ras_2\\Downloads\\Your Orders\\Your Amazon Orders\\Order History.csv
        (and optionally Cart History.csv)
Output: output/watchlist.json  (+ output/orders_from_export.csv, output/summary_export.txt)

The watchlist is the input to the daily price-check agent.
Usage:
  python build_watchlist_from_export.py                 # last 12 months
  python build_watchlist_from_export.py --months 24
  python build_watchlist_from_export.py --months 0      # all history
  python build_watchlist_from_export.py --min-count 3   # only items bought 3+ times
"""

from __future__ import annotations

import argparse
import csv
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"
DEFAULT_EXPORT = Path(r"C:\Users\ras_2\Downloads\Your Orders\Your Amazon Orders")


def norm(s: str) -> str:
    s = (s or "").lower().strip()
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return re.sub(r"\s+", " ", s)


def clean_name(s: str) -> str:
    return " ".join((s or "").split())[:200]


def parse_float(s: str):
    try:
        return float((s or "").replace(",", "").strip())
    except (ValueError, TypeError):
        return None


def load_orders(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    out = []
    for r in rows:
        status = (r.get("Order Status") or "").strip().lower()
        qty = parse_float(r.get("Original Quantity")) or 0
        # keep real purchases only: closed/authorized & qty > 0
        if status not in ("closed", "authorized"):
            continue
        if qty <= 0:
            continue
        date_raw = (r.get("Order Date") or "")[:10]
        try:
            dt = datetime.strptime(date_raw, "%Y-%m-%d").date()
        except ValueError:
            continue
        out.append({
            "asin": (r.get("ASIN") or "").strip().upper(),
            "product_name": clean_name(r.get("Product Name")),
            "order_date": date_raw,
            "order_id": (r.get("Order ID") or "").strip(),
            "qty": int(qty),
            "unit_price": parse_float(r.get("Unit Price")),
            "currency": (r.get("Currency") or "").strip(),
            "department": (r.get("Department") or "").strip(),
            "website": (r.get("Website") or "").strip(),
        })
    return out


def build(orders: list[dict], min_count: int, label: str) -> list[dict]:
    groups: dict[str, dict] = {}
    for o in orders:
        if not o["asin"]:
            continue
        g = groups.setdefault(o["asin"], {
            "asin": o["asin"],
            "names": Counter(),
            "orders": 0,
            "units": 0,
            "prices": [],
            "last_date": "",
            "departments": Counter(),
            "order_ids": set(),
            "websites": set(),
        })
        g["orders"] += 1
        g["units"] += o["qty"]
        if o["product_name"]:
            g["names"][o["product_name"]] += 1
        if o["unit_price"] is not None and o["currency"] == "INR":
            g["prices"].append(o["unit_price"])
        if o["order_date"] > g["last_date"]:
            g["last_date"] = o["order_date"]
        if o["department"] and o["department"] != "Not Available":
            g["departments"][o["department"]] += 1
        if o["order_id"]:
            g["order_ids"].add(o["order_id"])
        g["websites"].add(o["website"])

    watch = []
    for asin, g in groups.items():
        if g["orders"] < min_count:
            continue
        name = g["names"].most_common(1)[0][0] if g["names"] else f"Amazon ASIN {asin}"
        prices = g["prices"]
        avg = round(sum(prices) / len(prices), 2) if prices else None
        lowest = round(min(prices), 2) if prices else None
        highest = round(max(prices), 2) if prices else None
        watch.append({
            "asin": asin,
            "name": name,
            "buy_count": g["orders"],
            "units": g["units"],
            "last_order_date": g["last_date"],
            "avg_price_inr": avg,
            "lowest_price_seen_inr": lowest,
            "highest_price_seen_inr": highest,
            "department": g["departments"].most_common(1)[0][0] if g["departments"] else "",
            "amazon_url": f"https://www.amazon.in/dp/{asin}",
            "amazon_add_to_cart_url": f"https://www.amazon.in/gp/aws/cart/add.html?ASIN={asin}&Quantity.SS.1=1",
            "sample_order_ids": sorted(g["order_ids"])[:5],
            "window": label,
        })
    watch.sort(key=lambda x: (-x["buy_count"], -x["units"], x["name"].lower()))
    return watch


def write_outputs(orders: list[dict], watch: list[dict], summary_lines: list[str]) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    with (OUTPUT_DIR / "orders_from_export.csv").open("w", newline="", encoding="utf-8") as f:
        cols = ["asin", "product_name", "order_date", "order_id", "qty", "unit_price", "currency", "department", "website"]
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for o in orders:
            w.writerow({k: o[k] for k in cols})
    with (OUTPUT_DIR / "watchlist.json").open("w", encoding="utf-8") as f:
        json.dump(watch, f, ensure_ascii=False, indent=2)
    (OUTPUT_DIR / "summary_export.txt").write_text("\n".join(summary_lines), encoding="utf-8")
    print(f"Wrote {OUTPUT_DIR / 'orders_from_export.csv'} ({len(orders)} rows)")
    print(f"Wrote {OUTPUT_DIR / 'watchlist.json'} ({len(watch)} items)")
    print(f"Wrote {OUTPUT_DIR / 'summary_export.txt'}")


def main() -> None:
    ap = argparse.ArgumentParser(description="Build frequent-buy watchlist from Amazon order-history export.")
    ap.add_argument("--export-dir", type=Path, default=DEFAULT_EXPORT)
    ap.add_argument("--months", type=int, default=12, help="Look-back window in months; 0 = all history.")
    ap.add_argument("--min-count", type=int, default=2, help="Min number of orders to include.")
    ap.add_argument("--limit", type=int, default=40, help="Max items in watchlist.json.")
    args = ap.parse_args()

    orders = load_orders(args.export_dir / "Order History.csv")
    if not orders:
        raise SystemExit("No valid orders found in Order History.csv")

    all_dates = [o["order_date"] for o in orders]
    cutoff = (datetime.now() - timedelta(days=args.months * 30)).date().isoformat() if args.months > 0 else "0000-00-00"
    recent = [o for o in orders if o["order_date"] >= cutoff]
    label = f"last {args.months} months" if args.months > 0 else "all history"

    watch = build(recent, args.min_count, label)
    watch = watch[:args.limit]

    # also compute all-time frequent items for context
    alltime = build(orders, 3, "all history")[:15]

    lines = []
    lines.append(f"Source: Order History.csv ({len(orders)} valid purchase lines)")
    lines.append(f"Full date range: {min(all_dates)} to {max(all_dates)}")
    lines.append(f"Window used: {label} (from {cutoff}) -> {len(recent)} purchase lines")
    lines.append(f"Frequent items (>= {args.min_count} orders): {len(watch)} (top {args.limit} kept)")
    lines.append("")
    lines.append(f"Top frequent buys ({label}):")
    for w in watch[:25]:
        p = f" | avg Rs {w['avg_price_inr']}, seen Rs {w['lowest_price_seen_inr']}-{w['highest_price_seen_inr']}" if w["avg_price_inr"] else ""
        lines.append(f"  - [{w['buy_count']}x / {w['units']} units] {w['name'][:90]}{p}")
    lines.append("")
    lines.append("All-time top buys (3+ orders), for reference:")
    for w in alltime[:15]:
        lines.append(f"  - [{w['buy_count']}x] {w['name'][:90]}")
    write_outputs(recent, watch, lines)
    print()
    print("\n".join(lines[:30]))


if __name__ == "__main__":
    main()
