"""Build the morning deal report as HTML (and a plain-text summary).

The report compares today's best price on each platform against the user's
historical average and highlights good deals. Every item keeps a clickable
product/cart link so the user can act immediately.
"""
from __future__ import annotations

import html
from datetime import date
from pathlib import Path

import config
from checkers.base import CheckResult


PLATFORM_LABELS = {
    "amazon": "Amazon",
    "flipkart": "Flipkart",
    "flipkart_minutes": "Flipkart Minutes",
    "blinkit": "Blinkit",
    "instamart": "Instamart",
}
PLATFORM_ORDER = ["amazon", "flipkart", "flipkart_minutes", "blinkit", "instamart"]


def inr(value) -> str:
    if value is None:
        return "—"
    try:
        return f"₹{float(value):.0f}"
    except (TypeError, ValueError):
        return "—"


def _source_badge(res: CheckResult) -> str:
    if res.source == "live":
        return '<span class="badge live">live</span>'
    if res.source == "historical":
        return '<span class="badge hist">historical</span>'
    return '<span class="badge none">unavailable</span>'


def build_rows(checked: list[dict]) -> str:
    rows = []
    for entry in checked:
        item, results = entry["item"], entry["results"]
        best = entry["best"]
        name = html.escape(item.get("name", ""))
        buy_count = item.get("total_buy_count_12m", 0)

        # historical best on record across platforms (reference for the user)
        hist_results = [r for r in results if r.historical_price is not None]
        hist_best_res = min(hist_results, key=lambda r: r.historical_price, default=None)
        hist_best = hist_best_res.historical_price if hist_best_res else None

        deal = ""
        if best and hist_best and best.final_price is not None:
            if best.final_price <= hist_best * config.GOOD_DEAL_RATIO:
                deal = '<span class="deal">good deal</span>'

        by_platform = {r.platform: r for r in results}
        platform_cells = []
        for plat in PLATFORM_ORDER:
            r = by_platform.get(plat)
            if not r or (r.final_price is None and not r.link_url):
                platform_cells.append("<td>—</td>")
                continue
            label = PLATFORM_LABELS.get(r.platform, r.platform)
            link = (
                f'<a href="{html.escape(r.link_url)}" target="_blank" rel="noopener">'
                f"{html.escape(r.link_label or 'Open')} ↗</a>"
                if r.link_url else "—"
            )
            note = html.escape(r.note) if r.note else ""
            platform_cells.append(
                "<td>"
                f"<strong>{inr(r.final_price)}</strong> {_source_badge(r)}<br>"
                f"<small>{label}</small><br>{link}"
                + (f"<br><small class='muted'>{note}</small>" if note else "")
                + "</td>"
            )

        best_label = PLATFORM_LABELS.get(best.platform, best.platform) if best else "—"
        usual_note = ""
        if best and best.final_price is not None and hist_best_res and hist_best < best.final_price:
            lbl = PLATFORM_LABELS.get(hist_best_res.platform, hist_best_res.platform)
            usual_note = (
                f"<br><small class='muted'>usual: {inr(hist_best)} on {lbl}</small>"
            )

        rows.append(
            "<tr>"
            f"<td class='item'><strong>{name}</strong><br><small class='muted'>{buy_count}x in 12 months</small></td>"
            f"<td class='best'>{inr(best.final_price) if best else '—'}<br><small>{best_label}</small> {deal}{usual_note}</td>"
            + "".join(platform_cells)
            + "</tr>"
        )
    return "\n".join(rows)


def render_html(checked: list[dict], errors: list[str]) -> str:
    today = date.today().strftime("%A, %d %b %Y")
    rows = build_rows(checked)
    live_count = sum(1 for e in checked if e["best"] and e["best"].source == "live")
    fallback_count = sum(1 for e in checked if e["best"] and e["best"].source != "live")

    error_html = ""
    if errors:
        error_html = (
            "<div class='warn'><strong>Notes</strong><ul>"
            + "".join(f"<li>{html.escape(e)}</li>" for e in errors)
            + "</ul></div>"
        )

    return f"""<!doctype html>
<html><head><meta charset='utf-8'>
<meta name='viewport' content='width=device-width,initial-scale=1'>
<title>Daily deals — {html.escape(today)}</title>
<style>
  body {{ font-family: -apple-system, Segoe UI, Roboto, Arial, sans-serif; color:#1a1a1a; margin:0; padding:24px; background:#fafafa; }}
  h1 {{ margin:0 0 4px; font-size:24px; }}
  .sub {{ color:#666; margin-bottom:18px; }}
  .stats {{ margin-bottom:18px; color:#444; }}
  table {{ border-collapse:collapse; width:100%; background:#fff; box-shadow:0 1px 3px rgba(0,0,0,.08); }}
  th,td {{ border:1px solid #e5e5e5; padding:10px 12px; text-align:left; vertical-align:top; font-size:13px; }}
  th {{ background:#f0f0f0; position:sticky; top:0; }}
  td.item {{ min-width:180px; }}
  td.best {{ background:#fff8e1; font-size:15px; }}
  a {{ color:#0b6; text-decoration:none; }}
  .muted {{ color:#888; }}
  .badge {{ font-size:10px; padding:1px 6px; border-radius:8px; }}
  .badge.live {{ background:#e6f4ea; color:#137333; }}
  .badge.hist {{ background:#fef7e0; color:#b06000; }}
  .badge.none {{ background:#f1f1f1; color:#888; }}
  .deal {{ background:#d93025; color:#fff; font-size:10px; padding:1px 6px; border-radius:8px; }}
  .warn {{ margin-top:18px; background:#fff3cd; border:1px solid #ffeeba; padding:12px 16px; border-radius:6px; font-size:12px; }}
</style></head><body>
<h1>Daily deals — {html.escape(today)}</h1>
<div class='sub'>Pincode {html.escape(config.PINCODE)} ({html.escape(config.CITY)}) · top {len(checked)} frequent items</div>
<div class='stats'>{live_count} live prices · {fallback_count} historical fallbacks · {errors and len(errors) or 0} notes</div>
<table>
<thead><tr><th>Item</th><th>Best today</th><th>Amazon</th><th>Flipkart</th><th>Minutes</th><th>Blinkit</th><th>Instamart</th></tr></thead>
<tbody>{rows}</tbody>
</table>
{error_html}
</body></html>"""


def render_text(checked: list[dict]) -> str:
    lines = [f"Daily deals — {date.today().strftime('%A, %d %b %Y')}", ""]
    for e in checked:
        best = e["best"]
        name = e["item"].get("name", "")
        if best:
            label = PLATFORM_LABELS.get(best.platform, best.platform)
            lines.append(f"- {name}: {inr(best.final_price)} on {label} ({best.source})")
        else:
            lines.append(f"- {name}: no price available")
    return "\n".join(lines)
