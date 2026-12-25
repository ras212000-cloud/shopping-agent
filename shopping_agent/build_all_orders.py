"""Build one combined order list from BOTH full histories.

Sources:
  - Amazon: full 'Order History.csv' export (all years, real purchases only)
  - Flipkart: full 'flipkart_orders_full.json' scrape (regular + Minutes)

Outputs:
  output/all_orders.csv  - normalized, one row per item line
  output/all_orders.html - browsable table with platform filter + search
"""
from __future__ import annotations

import csv
import html
import json
from collections import Counter
from pathlib import Path

from build_watchlist_from_export import DEFAULT_EXPORT, load_orders

BASE = Path(__file__).resolve().parent
OUT = BASE / "output"


def load_amazon() -> list[dict]:
    path = DEFAULT_EXPORT / "Order History.csv"
    rows = load_orders(path)  # closed/authorized, qty > 0, valid dates
    out = []
    for r in rows:
        price = r.get("unit_price")
        out.append({
            "platform": "amazon",
            "order_id": r.get("order_id", ""),
            "order_date": r.get("order_date", ""),
            "item_name": r.get("product_name", ""),
            "quantity": r.get("qty", 1),
            "unit_price_inr": round(price, 2) if price is not None else "",
            "order_total_inr": round(price * r.get("qty", 1), 2) if price is not None else "",
            "status": "Purchased",
            "identifier": r.get("asin", ""),
            "product_url": f"https://www.amazon.in/dp/{r['asin']}" if r.get("asin") else "",
        })
    return out


def load_flipkart() -> list[dict]:
    raw = json.load((OUT / "flipkart_orders_full.json").open(encoding="utf-8"))
    out = []
    seen = set()
    for r in raw:
        key = (r.get("order_id", ""), r.get("fsn", ""), r.get("item_name", ""), r.get("order_date", ""))
        if key in seen:
            continue
        seen.add(key)
        status = r.get("status") or ""
        if "cancel" in status.lower():
            continue
        try:
            amount = float(r.get("unit_amount") or 0)
        except (ValueError, TypeError):
            amount = 0.0
        out.append({
            "platform": r.get("platform", "flipkart"),
            "order_id": r.get("order_id", ""),
            "order_date": r.get("order_date", ""),
            "item_name": r.get("item_name", ""),
            "quantity": r.get("quantity", 1),
            "unit_price_inr": round(amount, 2) if amount else "",
            "order_total_inr": r.get("order_amount", ""),
            "status": status or "Purchased",
            "identifier": r.get("fsn", ""),
            "product_url": r.get("product_url", ""),
        })
    return out


COLS = ["platform", "order_id", "order_date", "item_name", "quantity",
        "unit_price_inr", "order_total_inr", "status", "identifier", "product_url"]


def render_html(rows: list[dict]) -> str:
    counts = Counter(r["platform"] for r in rows)
    dates = sorted(r["order_date"] for r in rows if r["order_date"])
    tbody = []
    for r in rows:
        link = (
            f'<a href="{html.escape(r["product_url"])}" target="_blank" rel="noopener">open ↗</a>'
            if r["product_url"] else ""
        )
        tbody.append(
            "<tr>"
            f'<td class="plat" data-p="{html.escape(r["platform"])}">{html.escape(r["platform"])}</td>'
            f"<td>{html.escape(r['order_date'])}</td>"
            f"<td class='name'>{html.escape(r['item_name'][:110])}</td>"
            f"<td>{html.escape(str(r['quantity']))}</td>"
            f"<td class='num'>{html.escape(str(r['unit_price_inr']))}</td>"
            f"<td class='num'>{html.escape(str(r['order_total_inr']))}</td>"
            f"<td>{html.escape(str(r['status']))}</td>"
            f"<td class='mono'>{html.escape(str(r['identifier']))}</td>"
            f"<td>{html.escape(str(r['order_id']))}</td>"
            f"<td>{link}</td>"
            "</tr>"
        )
    return f"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>All orders — Amazon + Flipkart</title>
<style>
body{{font-family:-apple-system,Segoe UI,Roboto,Arial,sans-serif;margin:0;padding:20px;background:#fafafa;color:#222}}
h1{{font-size:22px;margin:0 0 6px}}.sub{{color:#666;margin-bottom:14px}}
.controls{{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px}}
button{{padding:6px 12px;border:1px solid #ccc;background:#fff;border-radius:6px;cursor:pointer;font-size:13px}}
button.active{{background:#111;color:#fff;border-color:#111}}
input{{padding:6px 10px;border:1px solid #ccc;border-radius:6px;font-size:13px;min-width:220px}}
table{{border-collapse:collapse;width:100%;background:#fff;font-size:12px;box-shadow:0 1px 3px rgba(0,0,0,.08)}}
th,td{{border:1px solid #e5e5e5;padding:6px 8px;text-align:left;vertical-align:top;white-space:nowrap}}
th{{background:#eee;position:sticky;top:0;cursor:pointer}}
td.name{{white-space:normal;min-width:260px;max-width:420px}}
td.num{{text-align:right}}td.mono{{font-family:monospace;font-size:11px;color:#666}}
.plat{{font-weight:600}}.plat[data-p="amazon"]{{color:#b5651d}}
.plat[data-p="flipkart"]{{color:#0a7}}
.plat[data-p="flipkart_minutes"]{{color:#c0392b}}
a{{color:#06c;text-decoration:none}}
</style></head><body>
<h1>All orders — Amazon + Flipkart</h1>
<div class="sub">{len(rows):,} item lines · Amazon {counts.get('amazon',0):,} · Flipkart {counts.get('flipkart',0):,} · Minutes {counts.get('flipkart_minutes',0):,} · {dates[0] if dates else ''} → {dates[-1] if dates else ''}</div>
<div class="controls">
<button class="f active" data-f="all">All ({len(rows):,})</button>
<button class="f" data-f="amazon">Amazon ({counts.get('amazon',0):,})</button>
<button class="f" data-f="flipkart">Flipkart ({counts.get('flipkart',0):,})</button>
<button class="f" data-f="flipkart_minutes">Minutes ({counts.get('flipkart_minutes',0):,})</button>
<input id="q" placeholder="Search item / order ID / product ID…">
</div>
<table id="t"><thead><tr>
<th onclick="s(1)">Platform</th><th onclick="s(2)">Date</th><th onclick="s(3)">Item</th>
<th onclick="s(4)">Qty</th><th onclick="s(5)">Unit ₹</th><th onclick="s(6)">Total ₹</th>
<th onclick="s(7)">Status</th><th>Product ID</th><th>Order ID</th><th>Link</th>
</tr></thead><tbody>
{chr(10).join(tbody)}
</tbody></table>
<script>
const rows=[...document.querySelectorAll('#t tbody tr')];
function apply(){{const f=document.querySelector('.f.active').dataset.f;const q=document.getElementById('q').value.toLowerCase();
rows.forEach(r=>{{const p=r.querySelector('.plat').dataset.p;const ok=(f==='all'||p===f)&&(!q||r.innerText.toLowerCase().includes(q));r.style.display=ok?'':'none';}});}}
document.querySelectorAll('.f').forEach(b=>b.onclick=()=>{{document.querySelectorAll('.f').forEach(x=>x.classList.remove('active'));b.classList.add('active');apply();}});
document.getElementById('q').oninput=apply;
let dir={{}};
function s(i){{dir[i]=!dir[i];const tb=document.querySelector('#t tbody');
[...tb.children].sort((a,b)=>{{const x=a.children[i].innerText,y=b.children[i].innerText;return dir[i]?x.localeCompare(y):y.localeCompare(x);}}).forEach(r=>tb.appendChild(r));}}
</script></body></html>"""


def main() -> None:
    amazon = load_amazon()
    flipkart = load_flipkart()
    rows = amazon + flipkart
    rows.sort(key=lambda r: (r["order_date"], r["platform"]), reverse=True)

    with (OUT / "all_orders.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLS)
        w.writeheader()
        for r in rows:
            w.writerow({c: r.get(c, "") for c in COLS})

    (OUT / "all_orders.html").write_text(render_html(rows), encoding="utf-8")

    counts = Counter(r["platform"] for r in rows)
    print(f"Total item lines: {len(rows):,}")
    for p, c in counts.most_common():
        print(f"  {p}: {c:,}")
    print(f"Wrote {OUT / 'all_orders.csv'}")
    print(f"Wrote {OUT / 'all_orders.html'}")


if __name__ == "__main__":
    main()
