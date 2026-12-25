"""Daily price-check agent entry point.

Reads the unified frequent-buy watchlist, checks each platform's price with a
pluggable checker, picks the best available option, writes an HTML report and
(optionally) emails it via SMTP.

Usage:
  python main.py                      # file mode: write output/deal_report.html
  python main.py --limit 10           # check only top 10 items
  set EMAIL_MODE=smtp ...             # email mode: send via SMTP
"""
from __future__ import annotations

import argparse
import json
import smtplib
from datetime import date
from email.message import EmailMessage
from pathlib import Path

import config
from checker_runner import build_payload, check_items
from report import render_html, render_text


def load_watchlist() -> list[dict]:
    path = config.WATCHLIST_PATH
    if not path.exists():
        path = config.WATCHLIST_FALLBACK
    if not path.exists():
        raise FileNotFoundError(
            "No watchlist found. Run shopping_agent/build_all_watchlist.py first."
        )
    with path.open(encoding="utf-8") as f:
        data = json.load(f)
    # Normalize legacy Amazon-only watchlist into the unified shape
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


def run(limit: int) -> list[dict]:
    items = load_watchlist()
    if limit and limit > 0:
        items = items[:limit]
    output, errors = check_items(items, max_workers=8)
    for i, e in enumerate(output, 1):
        name = (e["item"].get("name") or "")[:40]
        best = e["best"]
        price = f"{best.final_price:.0f} ({best.platform}/{best.source})" if best else "none"
        print(f"[{i}/{len(output)}] {name:<42} best: {price}")

    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    (config.OUTPUT_DIR / "deal_report.html").write_text(
        render_html(output, errors), encoding="utf-8"
    )
    (config.OUTPUT_DIR / "deal_report.txt").write_text(render_text(output), encoding="utf-8")
    (config.OUTPUT_DIR / "last_run.json").write_text(
        json.dumps({
            "date": date.today().isoformat(),
            "pincode": config.PINCODE,
            "items": [
                {
                    "name": e["item"].get("name"),
                    "best_platform": e["best"].platform if e["best"] else None,
                    "best_price": e["best"].final_price if e["best"] else None,
                    "source": e["best"].source if e["best"] else None,
                }
                for e in output
            ],
            "errors": errors,
        }, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    # Rich per-platform data for the interactive shopping page
    (config.OUTPUT_DIR / "prices.json").write_text(
        json.dumps(build_payload(output, config.PINCODE, config.CITY, errors),
                   ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"\nWrote {config.OUTPUT_DIR / 'deal_report.html'}")
    print(f"Wrote {config.OUTPUT_DIR / 'prices.json'}")
    return output


def send_email(output: list[dict]) -> None:
    if not config.email_configured():
        print("Email not configured (EMAIL_MODE=file or SMTP settings missing). Report written to file.")
        return
    msg = EmailMessage()
    msg["Subject"] = f"Daily deals — {date.today().strftime('%d %b %Y')}"
    msg["From"] = config.EMAIL_FROM
    msg["To"] = ", ".join(config.EMAIL_TO)
    msg.set_content(render_text(output))
    msg.add_alternative(render_html(output, []), subtype="html")
    with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT) as smtp:
        smtp.starttls()
        smtp.login(config.SMTP_USER, config.SMTP_PASSWORD)
        smtp.send_message(msg)
    print(f"Emailed report to {', '.join(config.EMAIL_TO)}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=config.MAX_ITEMS, help="Check only top N items (0 = all)")
    ap.add_argument("--email", action="store_true", help="Force SMTP send if configured")
    args = ap.parse_args()
    output = run(args.limit)
    if args.email or config.EMAIL_MODE == "smtp":
        send_email(output)


if __name__ == "__main__":
    main()
