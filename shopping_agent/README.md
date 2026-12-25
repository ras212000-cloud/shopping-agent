# Shopping order history -> frequent-buy watchlist

## Current pipeline (feeds `daily_price_agent`)

The price agent reads `output/watchlist_all.json`: **every** item bought **2 or more times in the last 12 months**, with no cap.

```powershell
cd "C:\Users\ras_2\OneDrive\Documents\Default Project\myproject\shopping_agent"
# 1) Parse the Amazon "Your Orders" export (Order History.csv) -> output/orders_from_export.csv
python build_watchlist_from_export.py --months 12 --min-count 2 --limit 40
# 2) Merge Amazon + Flipkart/Minutes full order data -> output/watchlist_all.json
python build_all_watchlist.py
```

`build_all_watchlist.py` groups order lines by product ID first (Amazon ASIN / Flipkart FSN), then merges groups that share the same normalised name (or a very similar name with compatible pack size) across platforms, drops service/fee lines (e.g. "Open Box Inspection", warranties) and averages the price actually paid. Inputs:
- Amazon: `output/orders_from_export.csv` (from the `Your Orders` CSV export)
- Flipkart: `output/flipkart_orders_full.json` (scraped from your logged-in My Orders page)

Current result: **201 frequent items** (33 on both platforms, 30 Amazon-only, 138 Flipkart/Minutes-only). One-time purchases are excluded by definition.

---

The rest of this file describes the older email-based scraper, kept as an optional alternative source.

It supports:
- **Outlook desktop (recommended for you)** — reads the mail already synced in Outlook on Windows. No password needed.
- **Gmail / Yahoo via IMAP** — uses an app password stored in a local `.env`.

Platforms parsed: **Amazon.in, Flipkart, Flipkart Minutes** (based on order email patterns).

## What it produces

- `output/orders.csv` — one row per detected order item (date, platform, item, order id, product link/ASIN when found)
- `output/watchlist.json` — items ranked by how often you bought them (this becomes the input to the price-check agent)
- `output/summary.txt` — quick human-readable summary

## Quick start (Outlook desktop — easiest)

Your order emails are already in Outlook, so this is the simplest path.

1. Install Python 3.10+ (you already have Python if other scripts in this workspace run).
2. Install the Outlook dependency:
   ```powershell
   pip install pywin32
   ```
3. Make sure Outlook desktop is open/signed in and has synced your mail.
4. Run the scraper (scans last 12 months of Inbox):
   ```powershell
   cd "C:\Users\ras_2\OneDrive\Documents\Default Project\myproject\shopping_agent"
   python scrape_order_emails.py --accounts outlook --months 12
   ```
5. Check the results:
   - `output/summary.txt`
   - `output/watchlist.json`

Useful options:
```powershell
# Scan a different Outlook folder
python scrape_order_emails.py --accounts outlook --outlook-folder "Inbox" --months 12

# Quick test (first 300 messages)
python scrape_order_emails.py --accounts outlook --months 12 --limit 300

# Only Amazon / only Flipkart
python scrape_order_emails.py --accounts outlook --platforms amazon
python scrape_order_emails.py --accounts outlook --platforms flipkart flipkart_minutes

# Go further back
python scrape_order_emails.py --accounts outlook --months 24
```

## Option B: Gmail / Yahoo via IMAP (app passwords)

1. Copy `.env.example` to `.env` and fill in credentials:
   - **Gmail:** enable IMAP, turn on 2-Step Verification, create an **App Password** (Google Account > Security > App passwords). Use that app password as `GMAIL_APP_PASSWORD`.
   - **Yahoo:** Account Security > **Generate app password**. Use it as `YAHOO_APP_PASSWORD`.
2. Run:
   ```powershell
   python scrape_order_emails.py --accounts gmail yahoo --months 12
   ```

Credentials stay in your local `.env` (do not commit/share it).

## Notes / limitations

- **Email parsing is best-effort.** Amazon order emails usually contain product links/ASINs; Flipkart/Minutes emails can be less structured. When a link is missing, the script still captures the item name and frequency so you can map it to a product URL once.
- **De-duplication is basic.** The same order may appear in multiple emails (confirmed/shipped/delivered). Review `watchlist.json` and remove anything you don't want tracked.
- **Flipkart "add to cart" links are not reliable.** For Amazon, the watchlist includes an add-to-cart URL when an ASIN is known (`.../gp/aws/cart/add.html?ASIN=...`). For Flipkart/Minutes, the watchlist keeps the product link (cart links are usually session/app-specific).
- **Privacy:** everything runs locally. The script only reads mail and writes files into `output/`.

## Next step (the daily price-check agent)

Once `output/watchlist.json` looks right, the next piece is a daily job that:
1. Reads the watchlist.
2. Checks current price/availability per platform (Playwright for location/login-gated quick-commerce pages).
3. Emails you a morning summary with the best deal and an add-to-cart/product link.
4. Runs on a schedule (Windows Task Scheduler).

Tell me which platform(s) to monitor for prices (Amazon / Flipkart / Minutes) and your pincode/city, and I can scaffold that agent on top of this watchlist.
