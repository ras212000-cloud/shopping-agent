"""
Build a unified frequent-buy watchlist from BOTH exports:
  - Amazon: output/orders_from_export.csv (from your Amazon "Your Orders" export)
  - Flipkart: output/flipkart_orders_full.json (from the logged-in My Orders scrape)

Outputs:
  output/flipkart_orders.csv     - clean Flipkart/Minutes order lines
  output/flipkart_watchlist.json - frequent Flipkart/Minutes items (last 12 months)
  output/watchlist_all.json      - UNIFIED watchlist (Amazon + Flipkart + Minutes)
  output/summary_all.txt         - human-readable summary

Rules:
  - Last 12 months only; "frequent" = bought 2+ times in that window.
  - No cap on the number of items: every frequent item is kept.
  - Rows are grouped by product ID first (Amazon ASIN / Flipkart FSN), so title
    variants of the same product are one item, then groups with the same
    normalised name are merged (same item sold under two FSNs/ASINs).
  - Amazon and Flipkart are matched by name (exact normalised name first, then
    token similarity >= 0.5 with pack-size compatibility).
  - Service/fee lines (e.g. "Open Box Inspection", warranties) are excluded.
"""
from __future__ import annotations

import csv
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent
OUT = BASE / "output"

UNITS = {"kg", "g", "gm", "ml", "l", "litre", "liter", "pack", "pcs", "piece", "pieces", "count"}
STOP = {"fresh", "the", "and", "with", "original", "pack", "pouch", "bottle", "new", "premium", "1", "2"}

# Fee / service lines that appear in order histories but are not buyable products.
SERVICE_RE = re.compile(
    r"open box inspection|amazon pay balance|gift wrap|gift card|delivery charge|shipping charge|"
    r"installation|protection plan|extended warranty|late fee|service charge",
    re.I,
)

_SIZE_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(kg|gm|g|ml|l|litre|liter|pack|pcs|pieces?|count|bottle|pouch)\b", re.I
)


def norm(s: str) -> str:
    s = (s or "").lower()
    # remove quantity+unit phrases like "1kg", "500 gm", "1 L Pack"
    s = re.sub(r"\b\d+(?:\.\d+)?\s*(?:kg|gm|g|ml|l|litre|liter|pack|pcs|pieces?|count|bottle|pouch)\b", " ", s)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    toks = [t for t in s.split() if t not in UNITS and t not in STOP and not t.isdigit() and len(t) > 1]
    return " ".join(toks)


def tokens(s: str) -> set[str]:
    return set(norm(s).split())


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def key_for(name: str, ident: str) -> str:
    n = norm(name)
    if n:
        return n
    return (ident or "").lower()


def avg(xs):
    xs = [x for x in xs if x]
    return round(sum(xs) / len(xs), 2) if xs else None


def sizes(name: str) -> set[tuple[float, str]]:
    """Extract normalised pack sizes from a product name (e.g. 500 gm -> (500, 'g'))."""
    out: set[tuple[float, str]] = set()
    for num, unit in _SIZE_RE.findall(name or ""):
        u = unit.lower()
        u = {"gm": "g", "pieces": "pcs", "piece": "pcs", "litre": "l", "liter": "l"}.get(u, u)
        v = float(num)
        if u == "kg":
            v, u = v * 1000, "g"
        elif u == "l":
            v, u = v * 1000, "ml"
        out.add((round(v, 1), u))
    return out


def sizes_compatible(a: str, b: str) -> bool:
    """Reject fuzzy matches when both names state pack sizes and none agree."""
    sa, sb = sizes(a), sizes(b)
    if sa and sb and sa.isdisjoint(sb):
        return False
    return True


def load_flipkart() -> list[dict]:
    rows = json.load((OUT / "flipkart_orders_full.json").open(encoding="utf-8"))
    clean = []
    seen = set()
    for r in rows:
        k = (r.get("order_id", ""), r.get("fsn", ""), r.get("item_name", ""), r.get("order_date", ""))
        if k in seen:
            continue
        seen.add(k)
        clean.append(r)
    with (OUT / "flipkart_orders.csv").open("w", newline="", encoding="utf-8") as f:
        cols = ["platform", "order_id", "order_date", "status", "delivery_message", "item_name",
                "fsn", "quantity", "unit_amount", "order_amount", "product_url"]
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in clean:
            w.writerow({c: r.get(c, "") for c in cols})
    return clean


def group_items(rows: list[dict], ident_field: str, name_field: str, price_field: str, platform_of=None) -> list[dict]:
    """Group order lines into products.

    Pass 1 groups by product ID (ASIN/FSN), falling back to the normalised name
    when there is no ID. Pass 2 merges groups that share the same normalised
    name (the same product bought under different IDs gets one entry).
    """
    raw: dict[str, dict] = {}
    for r in rows:
        ident = str(r.get(ident_field, "") or "").strip()
        name = str(r.get(name_field, "") or "").strip()
        nk = key_for(name, ident)
        if not nk or nk.startswith("unknown"):
            continue
        has_id = bool(ident) and ident.lower() not in ("unknown", "nan", "none")
        k = ("id:" + ident.lower()) if has_id else ("nm:" + nk)
        g = raw.setdefault(k, {
            "names": Counter(), "count": 0, "units": 0, "prices": [], "last": "",
            "ids": set(), "platforms": set(), "idcount": Counter(), "urls": {},
        })
        g["count"] += 1
        try:
            g["units"] += int(r.get("quantity") or r.get("qty") or 1)
        except (ValueError, TypeError):
            g["units"] += 1
        if name:
            g["names"][name] += 1
        try:
            p = float(r.get(price_field) or 0)
            if p > 0:
                g["prices"].append(p)
        except (ValueError, TypeError):
            pass
        d = str(r.get("order_date") or "")[:10]
        if d > g["last"]:
            g["last"] = d
        if r.get("order_id"):
            g["ids"].add(str(r["order_id"]))
        if has_id:
            g["idcount"][ident] += 1
            if r.get("product_url"):
                g["urls"].setdefault(ident, r["product_url"])
        if platform_of:
            g["platforms"].add(platform_of(r))

    merged: dict[str, dict] = {}
    for g in raw.values():
        nm = g["names"].most_common(1)[0][0] if g["names"] else ""
        nk = key_for(nm, "")
        m = merged.setdefault(nk, {
            "names": Counter(), "count": 0, "units": 0, "prices": [], "last": "",
            "ids": set(), "platforms": set(), "idcount": Counter(), "urls": {},
        })
        m["names"].update(g["names"])
        m["count"] += g["count"]
        m["units"] += g["units"]
        m["prices"] += g["prices"]
        m["last"] = max(m["last"], g["last"])
        m["ids"] |= g["ids"]
        m["platforms"] |= g["platforms"]
        m["idcount"].update(g["idcount"])
        for k, v in g["urls"].items():
            m["urls"].setdefault(k, v)

    out = []
    for nk, g in merged.items():
        ident = g["idcount"].most_common(1)[0][0] if g["idcount"] else ""
        out.append({
            "key": nk,
            "name": g["names"].most_common(1)[0][0] if g["names"] else nk,
            "name_key": nk,
            "buy_count": g["count"],
            "units": g["units"],
            "avg_price": avg(g["prices"]),
            "lowest_price": round(min(g["prices"]), 2) if g["prices"] else None,
            "highest_price": round(max(g["prices"]), 2) if g["prices"] else None,
            "last_order_date": g["last"],
            "sample_order_ids": sorted(g["ids"])[:5],
            "platforms": sorted(g["platforms"]),
            "ident": ident,
            "url": g["urls"].get(ident, next(iter(g["urls"].values()), "")),
        })
    out.sort(key=lambda x: (-x["buy_count"], -x["units"], x["name"].lower()))
    return out


def main() -> None:
    fk = load_flipkart()
    cutoff = (datetime.now() - timedelta(days=365)).date().isoformat()
    fk_recent = [r for r in fk if r.get("order_date", "") >= cutoff]

    fk_all = group_items(fk, "fsn", "item_name", "unit_amount",
                         platform_of=lambda r: r.get("platform", "flipkart"))
    fk_recent_g = group_items(fk_recent, "fsn", "item_name", "unit_amount",
                              platform_of=lambda r: r.get("platform", "flipkart"))
    fk_frequent = [
        g for g in fk_recent_g
        if g["buy_count"] >= 2 and not SERVICE_RE.search(g["name"])
    ]
    with (OUT / "flipkart_watchlist.json").open("w", encoding="utf-8") as f:
        json.dump(fk_frequent, f, ensure_ascii=False, indent=2)

    # Amazon from its export-derived order lines
    amazon_rows = []
    p = OUT / "orders_from_export.csv"
    if p.exists():
        with p.open(encoding="utf-8", newline="") as f:
            amazon_rows = [dict(r) for r in csv.DictReader(f)]
    amazon_recent = [r for r in amazon_rows if r.get("order_date", "") >= cutoff]
    amz_all = group_items(amazon_rows, "asin", "product_name", "unit_price")
    amz_recent_g = group_items(amazon_recent, "asin", "product_name", "unit_price")

    # Unified: all frequent Amazon items first, then attach Flipkart items by
    # exact normalised name or token similarity (size-compatible).
    unified: dict[str, dict] = {}
    name_index: dict[str, str] = {}
    for g in amz_recent_g:
        if g["buy_count"] < 2 or SERVICE_RE.search(g["name"]):
            continue
        unified[g["key"]] = {
            "name": g["name"],
            "amazon": {
                "asin": g["ident"], "buy_count": g["buy_count"], "avg_price_inr": g["avg_price"],
                "product_url": f"https://www.amazon.in/dp/{g['ident']}" if g["ident"] else "",
                "add_to_cart_url": f"https://www.amazon.in/gp/aws/cart/add.html?ASIN={g['ident']}&Quantity.SS.1=1" if g["ident"] else "",
            },
            "flipkart": None,
        }
        name_index.setdefault(g["name_key"], g["key"])

    for g in fk_frequent:
        target = name_index.get(g["name_key"])
        if target is None:
            gt = tokens(g["name"])
            best_key, best_score = None, 0.0
            for uk, uv in unified.items():
                if uv["flipkart"] is not None:
                    continue
                if not sizes_compatible(g["name"], uv["name"]):
                    continue
                ut = tokens(uv["name"])
                score = len(gt & ut) / len(gt | ut) if gt and ut else 0.0
                if score > best_score:
                    best_key, best_score = uk, score
            if best_score >= 0.5:
                target = best_key
        if target is None or unified[target]["flipkart"] is not None:
            key = "fk:" + (g["ident"] or g["key"])
            unified[key] = {"name": g["name"], "amazon": None, "flipkart": None}
            target = key
        platforms = g["platforms"] or ["flipkart"]
        unified[target]["flipkart"] = {
            "fsn": g["ident"],
            "platform": "flipkart_minutes" if "flipkart_minutes" in platforms else "flipkart",
            "buy_count": g["buy_count"],
            "avg_price_inr": g["avg_price"],
            "lowest_price": g["lowest_price"],
            "product_url": g["url"],
        }

    final = []
    for k, u in unified.items():
        ab = u["amazon"]["buy_count"] if u["amazon"] else 0
        fb = u["flipkart"]["buy_count"] if u["flipkart"] else 0
        best_price = None
        best_platform = None
        candidates = []
        if u["amazon"] and u["amazon"]["avg_price_inr"]:
            candidates.append((u["amazon"]["avg_price_inr"], "amazon"))
        if u["flipkart"] and u["flipkart"]["avg_price_inr"]:
            candidates.append((u["flipkart"]["avg_price_inr"], u["flipkart"]["platform"]))
        if candidates:
            best_price, best_platform = min(candidates)
        final.append({
            "key": k,
            "name": u["name"],
            "total_buy_count_12m": ab + fb,
            "amazon": u["amazon"],
            "flipkart": u["flipkart"],
            "historical_best_avg_platform": best_platform,
            "historical_best_avg_price_inr": best_price,
        })
    final.sort(key=lambda x: -x["total_buy_count_12m"])

    with (OUT / "watchlist_all.json").open("w", encoding="utf-8") as f:
        json.dump(final, f, ensure_ascii=False, indent=2)

    both = sum(1 for x in final if x["amazon"] and x["flipkart"])
    lines = [
        f"Flipkart/Minutes: {len(fk)} lines, {len(set(r['order_id'] for r in fk))} orders, {len(fk_recent)} in last 12 months",
        f"Amazon: {len(amazon_rows)} order lines, {len(amazon_recent)} in last 12 months",
        f"Unified watchlist: {len(final)} items (2+ buys in last 12 months, no cap)",
        f"Items on both Amazon and Flipkart: {both}",
        f"Amazon-only: {sum(1 for x in final if x['amazon'] and not x['flipkart'])} | Flipkart/Minutes-only: {sum(1 for x in final if x['flipkart'] and not x['amazon'])}",
        "",
        "Top frequent items (unified):",
    ]
    for x in final[:25]:
        a = x["amazon"]["avg_price_inr"] if x["amazon"] else None
        f = x["flipkart"]["avg_price_inr"] if x["flipkart"] else None
        lines.append(f"  - [{x['total_buy_count_12m']}x] {x['name'][:70]} | Amazon {a} | Flipkart {f}")
    (OUT / "summary_all.txt").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    print(f"\nWrote: {OUT / 'flipkart_orders.csv'}")
    print(f"Wrote: {OUT / 'flipkart_watchlist.json'}")
    print(f"Wrote: {OUT / 'watchlist_all.json'}")


if __name__ == "__main__":
    main()
