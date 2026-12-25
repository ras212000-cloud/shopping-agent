# Daily Price Check Agent

Checks today's prices for your most frequently bought items across **Amazon**, **Flipkart**, **Flipkart Minutes**, **Blinkit** and **Swiggy Instamart**, picks the best option, and writes an HTML deal report you can act on (clickable product / add-to-cart links).

## How it works
1. Reads `../shopping_agent/output/watchlist_all.json` (built from your Amazon export + logged-in Flipkart order history).
2. For each item, a pluggable checker tries to fetch the live price:
   - **Amazon** — by ASIN. Tries plain HTTP first; when Amazon serves its bot interstitial, it fetches the page through a real headless Chrome (Playwright) with the delivery pincode set to yours. Reads **only the buybox / core price area**, never carousel cards for other products. Add-to-cart link always works.
   - **Flipkart** — by product URL from your order history. Keeps the URL's `lid` (seller listing) and sets the delivery pincode (`PINCODE`) on a per-worker session, then reads the embedded buy-box state (`finalPrice`, availability, buyability, deliverability) for that exact listing. A listing is shown as `live` only when it is in stock and deliverable at your pincode; out-of-stock, non-deliverable or unverified listings fall back to the historical average. (The old clean `?pid=` URL could pick a different, out-of-stock seller listing and report its price.)
   - **Flipkart Minutes** — hyperlocal product URL; uses the same pincode-aware Flipkart check without login (the `lid` + `marketplace=HYPERLOCAL` link is fetched with the Sector 56 delivery location set), so the live price is the actual Minutes listing price when in stock and deliverable.
   - **Blinkit** — no purchase history exists on Blinkit, so for every item the agent searches Blinkit's public catalogue at your saved location (`LAT`/`LON`, Sector 56 Gurgaon), matches product names with pack-size awareness (pack size must be compatible, brand/item words must match, bulk packs outside the historical price range are rejected) and fetches the product card price. Searches run inside a real browser (installed Chrome first, bundled Playwright Chromium as fallback) because Blinkit needs its own web client headers. Only confident, in-stock matches are shown.
   - **Swiggy Instamart** — also matched from the public catalogue: the product sitemap is indexed once (cached for 7 days), the best-matching product pages are opened with your Sector 56 location cookie, and the variant sold by your local store is read from the page's embedded state. Matching requires the exact local store (`podId`), serviceability, in-stock status and a compatible pack size; items with no confident match or no local stock are left out.
3. If a live price is blocked (bot protection/captcha/datacenter IP) or the product has no buyable offer at your pincode, it falls back to your **historical average price** from the watchlist and labels the price `historical`. Live prices are labelled `live`. **Blinkit and Instamart have no purchase history**, so they never use a historical fallback: they show only a live, confidently matched price and are omitted from an item's options otherwise (their report rows may still show an out-of-stock link).
4. Picks the best available price, flags good deals (≤ 90% of historical best by default), and renders `output/deal_report.html`.
5. Optionally emails the report via SMTP.

> **Amazon Fresh note:** many frequent grocery buys (onion, milk, bread, vegetables…) are Amazon Fresh items whose prices are only shown to a signed-in Amazon session at your pincode. Sign in **once** in the agent's browser profile (`python amazon_login.py`, see below); the login is saved in `%LOCALAPPDATA%\daily_price_agent\browser_profile\` (outside OneDrive) and Fresh items then show live Amazon prices. Out-of-stock / genuinely unavailable items are marked `historical` + `no offer` with the reason on hover. Fresh login can expire after a long time — rerun `amazon_login.py` if Fresh items drop back to `historical`. The profile lives on this PC only; GitHub Actions runs logged-out, so Fresh items show historical prices in the daily email run.

> Live price fetching from Amazon/Flipkart is inherently fragile on servers. The agent never fails the run — it degrades to historical prices with clear labels.

## Run locally
```bash
pip install -r requirements.txt
python -m playwright install chromium   # only needed if Google Chrome is not installed
python main.py                 # checks ALL watchlist items; writes output/deal_report.html + output/prices.json
python build_shopping_page.py  # writes output/shopping_page.html
python main.py --limit 10      # check only top 10 items (optional; 0 or unset = all)
python amazon_login.py         # one-time: sign in to Amazon (incl. Amazon Fresh) in the agent's browser profile
```

The Amazon browser fallback uses your installed Google Chrome (`channel="chrome"`). It keeps a dedicated profile in `%LOCALAPPDATA%\daily_price_agent\browser_profile\` (outside the OneDrive-synced repo, so session cookies are never uploaded to cloud storage) and sets Amazon's delivery pincode to `PINCODE` automatically once per profile.

To get **Amazon Fresh** live prices, stop the server, run `python amazon_login.py`, sign in to Amazon.in (with OTP if asked) in the Chrome window that opens, then close the window. The cookies are saved in `%LOCALAPPDATA%\daily_price_agent\browser_profile\` (outside OneDrive) and reused by every later price check. The profile is local only - never commit or cloud-sync it.

To send email, copy `.env.example` to `.env`, set `EMAIL_MODE=smtp` and the SMTP fields, then run `python main.py --email`.

## Interactive shopping page
`output/shopping_page.html` is a self-contained, installable web app (PWA) for choosing what to buy and where:

- Shows the price comparison for each frequent item across Amazon / Flipkart / Minutes / Blinkit / Instamart, with the best price highlighted and `live` vs `historical` labelled; filter by All / Selected / Both platforms.
- Select items, choose a platform per item, set quantities, and see an estimated total with a per-platform breakdown (`A` Amazon, `F` Flipkart, `M` Minutes, `B` Blinkit, `I` Instamart). Selections persist in the browser via localStorage.
- **Amazon** opens a mobile-friendly sheet with one tap to **add all selected Amazon items (with quantities) to the cart**, plus per-item add links and a link to the cart.
- **Flipkart / Minutes / Blinkit / Instamart** open a tap-through list of product pages; tap *Add to cart* there while logged in (cart links are session-specific and cannot be pre-built; Blinkit/Instamart items can also be added in their apps).
- **Share list** uses the Android share sheet (WhatsApp, notes, etc.) with a clipboard fallback; the shared text groups items by all five platforms with links.
- **Share app** sends the app link on WhatsApp so the same PWA can be installed on another phone; **Checklist** tracks what has been added; **Install app** / the install hint explains home-screen installation (PWA, no APK).
- The bottom bar has eight buttons: Amazon, Flipkart, Minutes, Blinkit, Instamart, Share list, Checklist, Share app.
- **Ticking an item only builds your list — it does not add anything to a store cart or place an order.** Cart actions happen only when you tap a store button: Amazon builds a bulk add-to-cart link for all selected Amazon items; the other stores open each selected product page for you to add manually.
- Installable on Android (home-screen icon, full-screen, offline). The embedded data can be encrypted with a passphrase for public hosting.

### Live prices (local server)
A static HTML file cannot scrape Amazon/Flipkart directly (browser CORS + bot protection), so live prices come from a small local server that uses only the Python standard library:

```bash
python server.py                      # then open http://localhost:8765 (all watchlist items, this PC only)
python server.py --port 8765 --ttl 1800 --limit 0   # --limit 0 = whole watchlist (default)
python server.py --host 0.0.0.0       # ALSO expose to your Wi-Fi/LAN for phone access (no password - trusted Wi-Fi only)
```

- `http://localhost:8765` on the PC. By default the server binds to `127.0.0.1` only. From a phone/tablet on the same Wi-Fi, start it with `--host 0.0.0.0` and open `http://<PC-IP>:8765` (the server prints the exact URL). There is no login on the server, so only use `--host 0.0.0.0` on a Wi-Fi network you trust; anyone on that network could read the page while it runs.
- Opening the page (or pressing **Refresh**) makes the server fetch today's prices from Amazon/Flipkart/Minutes/Blinkit/Instamart in the background; the page shows a live progress counter and updates when done. Before Blinkit/Instamart were added a full refresh of the 201-item watchlist took about 7 minutes; the quick-commerce checks add a few minutes on top (Blinkit searches are cached per query for 15 minutes, Instamart product pages for 15 minutes with a politeness delay between requests).
- Results are cached for `--ttl` seconds (default 1800 = 30 min) so repeated opens don't hammer the platforms. Press **Refresh** to force a fresh fetch; a forced refresh also clears the Blinkit search cache and the Instamart product-page cache (`checker_runner.clear_live_caches()`).
- **Amazon:** plain HTTP is usually bot-blocked from this network, so after two blocks the checker skips HTTP for 10 minutes and uses the headless Chrome pool (3 pages in parallel, images/CSS blocked). Chrome sets the delivery pincode to `PINCODE` and reads only the real buybox price. Amazon Fresh items show live prices when the browser profile is signed in; out-of-stock items or Fresh items without a login show `historical` + `no offer` with the reason in the hover tooltip.
- **Flipkart / Minutes:** each worker thread keeps a Flipkart session whose delivery location is set to `PINCODE` through Flipkart's location/update endpoint (once per thread, refreshed every 30 minutes). The original listing URL (`pid` + `lid` + `marketplace=HYPERLOCAL`) is fetched so the page's embedded `window.__INITIAL_STATE__` applies to the right listing and pincode. The checker reads only the main product's buy-box state (`ppd.finalPrice`, `pls.availabilityStatus`, `pls.serviceable`, `nb.nonBuyable`), never loose regex/HTML price matches. Out-of-stock or non-deliverable listings are marked `historical` (not `live`); if the location update fails, the price is not treated as live.
- **Blinkit:** opens Blinkit's own search endpoint (`POST /v1/layout/search`) from inside a 2-worker Playwright browser pool (installed Chrome preferred, bundled Chromium fallback), using your `LAT`/`LON` and Sector 56 address. Search responses are cached in `output/blinkit_cache.json` for `BLINKIT_CACHE_TTL` seconds (default 900). Product cards are matched to the watchlist item, checked for pack-size compatibility, in-stock state and a price within 4× the historical best (rejects accidental bulk-pack matches), then the price is labelled `live`. Deep links go to `https://blinkit.com/prn/<slug>/prid/<id>`.
- **Instamart:** downloads the public product sitemap chain (cached in `output/instamart_sitemap.json` for `INSTAMART_SITEMAP_MAX_AGE_DAYS`, default 7 days), ranks matching product slugs with the shared matcher, then opens product pages with `requests` using the `userLocation` cookie for Sector 56 (`LAT`/`LON`/`ADDRESS`). Only variants with `podId == storeId` (the Sector 56 store), serviceability, stock and a plausible price are accepted; parsed pages are cached in `output/instamart_pdp_cache.json` for `INSTAMART_CACHE_TTL` seconds (default 900), with `INSTAMART_REQUEST_INTERVAL` seconds (default 0.35) between page requests. Deep links go to `https://instamart.in/p/<slug>-<itemId>`.
- **Blinkit/Instamart matching:** both use the shared pure-Python matcher in `checkers/matching.py` (brand/anchor words, non-weak tokens, flavour/type conflicts, pack sizes g/ml/pcs with a 0.75×–1.33× tolerance, coverage/precision score thresholds). A watchlist entry can also pin an explicit product to skip catalogue matching: add `"blinkit": {"url": "...", "price": ...}` or `"instamart": {"slug": "...", "item_id": "...", "price": ...}` (explicit prices are treated as historical, not live).
- **Out-of-stock / unmatched quick-commerce items:** a confident match that is out of stock keeps its product link in the report/checker result without a price, but is omitted from the web app's options. If there is no confident match, the platform is left out for that item. If Blinkit or Instamart starts blocking/rate-limiting a run (3 failed Blinkit searches in a row, or 12 failed/429 Instamart requests), a circuit breaker skips that platform for the remaining items instead of retrying every one, so the run finishes cleanly with the other platforms.
- If a platform rate-limits or blocks the IP, that item falls back to your historical average and is clearly marked `historical` (for Blinkit/Instamart the platform is simply omitted instead).
- You can tune browser parallelism with the `BROWSER_CONCURRENCY` env var (default 3). Each browser worker pauses `BROWSER_DELAY` seconds (default 1.5) between page loads, and if Amazon serves an anti-bot interstitial the page is dropped, cooled down and retried (up to 2 attempts). Set `BROWSER_DEBUG=1` to log each fetch to `output/_browser_debug.log`.
- Quick-commerce tuning: `LAT`, `LON`, `ADDRESS`, `CITY`, `STATE` (default Sector 56, Gurgaon, Haryana), `BLINKIT_ENABLED` / `INSTAMART_ENABLED` (default on), `BLINKIT_CACHE_TTL`, `INSTAMART_CACHE_TTL`, `INSTAMART_SITEMAP_MAX_AGE_DAYS`, `INSTAMART_REQUEST_INTERVAL`.
- Opened as a plain file (no server), the page still works using the last embedded snapshot, but it cannot install as an app or refresh live. For the phone, use the hosted PWA below — it needs no PC at all.

Keep the PC awake and the server running if you want the local live-price mode; a small always-on device (e.g. a Raspberry Pi on the same network) works too.

## GitHub Actions
`.github/workflows/daily-deals.yml` (at the repository root) runs daily at 06:00 UTC (11:30 IST) and on manual trigger. Add these repository secrets:

| Secret | Purpose |
|---|---|
| `PINCODE`, `CITY` | Delivery location (defaults 122011 / Gurgaon) |
| `MAX_ITEMS`, `GOOD_DEAL_RATIO` | Tuning (optional) |
| `PAGE_PASSPHRASE` | Passphrase that encrypts the public page and the committed watchlist |
| `EMAIL_MODE` | `file` or `smtp` |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD` | SMTP credentials |
| `EMAIL_TO`, `EMAIL_FROM` | Recipients / sender |

The workflow publishes `shopping_page.html` (plus the PWA manifest, service worker and icons) to **GitHub Pages** — in repo Settings → Pages set Source to **GitHub Actions**, then the app is available at `https://<username>.github.io/<repo>/` and refreshes after every daily run. On a public repo (free plan) the embedded shopping data and the committed watchlist are encrypted with `PAGE_PASSPHRASE`; the plain HTML/text reports are uploaded as a workflow artifact only for private repositories, so item names are not exposed publicly.

The workflow installs Playwright Chromium (`python -m playwright install --with-deps chromium`) for the Amazon browser fallback and the Blinkit browser search. GitHub's datacenter IPs may still get more bot-blocks than your home connection; in that case Amazon items degrade to `historical` in the daily run, and Blinkit may be blocked or unavailable from the runner (its options are simply omitted when no live search result comes back). Instamart uses plain HTTP requests to public product pages, so it works from the runner too, though quick-commerce prices are most reliable in the local live server run.

On a public repo the workflow refuses to publish if `PAGE_PASSPHRASE` is missing, and it makes a tiny daily heartbeat commit (`.github/last-run.txt`) so GitHub does not pause the schedule after 60 days without repository activity.

## Android phone (installable app, free, no usage limits)

The page is a PWA: on Android Chrome it installs to the home screen, opens full-screen like an app, works offline with the last snapshot, and updates after each daily run. A **public** GitHub repo keeps everything free: GitHub Pages is free for public repos and Actions minutes are unlimited for public repos. Encryption keeps the shopping list private without a paid plan.

**One-time setup**

1. Pick a passphrase (8+ characters, not reused anywhere). Encrypt the watchlist; the plain file stays out of git:
   ```bash
   cd daily_price_agent
   python secure_watchlist.py encrypt ../shopping_agent/output/watchlist_all.json ../shopping_agent/output/watchlist_all.json.enc
   cd ..
   ```
   Only `watchlist_all.json.enc` is committed (the plain `watchlist_all.json` is gitignored).
2. Create an empty **public** repository on GitHub (do not add a README), then push this project from the project root (the repository is already initialised on branch `main`; otherwise run `git init -b main` first):
   ```bash
   git config user.name "Your Name"
   git config user.email "you@example.com"
   git add .
   git commit -m "Shopping agent with Android app"
   git remote add origin https://github.com/<username>/<repo>.git
   git push -u origin main
   ```
   The root `.gitignore` includes only `.github/`, `daily_price_agent/` and `shopping_agent/`, so the other files in this workspace are never pushed. Do not commit the plain watchlist, reports or `.env` (all gitignored).
3. Repo **Settings → Secrets and variables → Actions**: add `PAGE_PASSPHRASE` with that passphrase (and `PINCODE`/`CITY` if you want to override the defaults). Email/SMTP secrets are optional.
4. Repo **Settings → Pages → Build and deployment → Source: GitHub Actions**.
5. Run the workflow once: **Actions → Daily deals → Run workflow**. It checks prices, encrypts the page with `PAGE_PASSPHRASE` and deploys it.
6. On her Android phone in Chrome, open `https://<username>.github.io/<repo>/`, enter the passphrase once (remembered on that device), then Chrome menu ⋮ → **Add to home screen / Install app**. The icon opens the app full-screen and works offline with the last daily snapshot.

Each daily run refreshes the hosted app; use **Run workflow** in Actions to force a fresh check. To change the passphrase later, re-encrypt the watchlist and update the `PAGE_PASSPHRASE` secret; each device asks for the new passphrase once.

> The cloud run is logged out of Amazon, so Amazon Fresh items show their historical average there (labelled `hist`); Flipkart/Minutes are mostly live, Instamart works from public pages, and Blinkit may be blocked from datacenter IPs (those options are omitted). For full live prices, run `python main.py` locally and use `http://localhost:8765` (or the Wi-Fi URL when started with `--host 0.0.0.0`) on the phone. Never commit the plain watchlist or reports to a public repo.

### Installing and sharing the app (no PC needed on the phone)
- The app is a **PWA** (installable web app), not an APK. On the phone's Chrome, open the GitHub Pages link, enter the passphrase once, then Chrome menu ⋮ → **Install app / Add to home screen**. It gets a home-screen icon, opens full-screen and keeps working offline with the last daily snapshot.
- **Share app** sends the same link through WhatsApp (or copies it). Whoever opens it on another phone enters the same passphrase once and can install it too.
- **Share list** shares the current selection grouped by store with product links (works even if the other person does not have the passphrase).
- Ticking an item only builds the list; it never adds to a cart or orders by itself. Tap a store button in the bottom bar to open that store's add-to-cart flow.

## Regenerate the watchlist
After new orders, rebuild it from `shopping_agent`:
```bash
cd ../shopping_agent
python build_watchlist_from_export.py --months 12 --min-count 2 --limit 40   # Amazon export -> orders_from_export.csv
python build_all_watchlist.py   # unified watchlist: ALL items bought 2+ times in the last 12 months (no cap)
```
`watchlist_all.json` holds every frequent item (2+ buys in the last 12 months), grouped by product ID (Amazon ASIN / Flipkart FSN) and matched across platforms. One-time purchases are not included. `MAX_ITEMS=0` (the default) means the agent checks all of them.
