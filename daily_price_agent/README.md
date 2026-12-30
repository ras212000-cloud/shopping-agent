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

## Always-on home publisher (full live prices)

The public PWA is served from **GitHub Pages** using the `gh-pages` branch. A script on an always-on device at home (`home_publish.py` on a Raspberry Pi, mini-PC, or old Android phone) refreshes all 201 items from your home IP with a saved Amazon login, encrypts the page with `PAGE_PASSPHRASE`, and force-pushes a single-commit site to `gh-pages`. The phone only opens the GitHub Pages link — it never talks to the home device.

**Why this setup**
- Blinkit and Amazon block GitHub's datacenter IPs / logged-out browser; the home device has your residential IP and a one-time Amazon sign-in, so all five platforms get full live coverage.
- If the home device is off or loses internet, GitHub Pages keeps serving the last published encrypted snapshot.

**One-time setup on the home device**
1. Install Python 3.11+, Git and Playwright Chromium:
   ```bash
   git clone https://github.com/ras212000-cloud/shopping-agent.git
   cd shopping-agent/daily_price_agent
   pip install -r requirements.txt
   python -m playwright install chromium        # Raspberry Pi/Linux: add --with-deps (needs sudo)
   ```
2. Sign in to Amazon once in the agent's browser profile (needs a desktop session; close Chrome when done):
   ```bash
   python amazon_login.py
   ```
   The profile is stored locally (`%LOCALAPPDATA%\daily_price_agent\browser_profile` on Windows, `~/.local/share/daily_price_agent/browser_profile` on Linux) and is never committed. If the Amazon session expires later, run `python amazon_login.py` again.
3. Create `daily_price_agent/.env` (gitignored — never commit it) with the same passphrase that encrypted the watchlist:
   ```env
   PAGE_PASSPHRASE=<your passphrase>
   # optional overrides: PINCODE=122011 CITY=Gurgaon STATE=Haryana
   ```
4. Give the device push access to the repo:
   - Easiest: `gh auth login` then `gh auth setup-git`, or
   - Add an SSH deploy key with write access and use the SSH remote URL.
   Confirm with `git ls-remote origin`.
5. Publish once and verify:
   ```bash
   python home_publish.py --skip-refresh   # republish current day's prices
   python home_publish.py                  # full fresh check + publish
   ```
   The script refuses to publish if the page is not encrypted.
6. Schedule it daily (example 11:30 AM local time):
   - **Windows Task Scheduler:** Program `python`, Arguments `home_publish.py`, Start in `...\shopping-agent\daily_price_agent`.
   - **Raspberry Pi/Linux cron:** `30 11 * * * cd /path/to/shopping-agent/daily_price_agent && /usr/bin/python3 home_publish.py >> output/home_publish.log 2>&1`
   - **Android phone (Termux):** run `daily_price_agent/termux_setup.sh` inside Termux — it installs packages, signs in to GitHub, decrypts the watchlist, tests Chromium and schedules `home_publish.py` daily with cronie. Full walkthrough below.
7. GitHub **Settings → Pages** is already set to **Deploy from a branch → `gh-pages` / (root)**. The app URL is `https://ras212000-cloud.github.io/shopping-agent/`.

**Regenerate the encrypted watchlist (only when the watchlist changes)**
- From `daily_price_agent`, with `PAGE_PASSPHRASE` set in `.env` or the environment:
  `python secure_watchlist.py encrypt ../shopping_agent/output/watchlist_all.json ../shopping_agent/output/watchlist_all.json.enc`
- Commit and push only the `.enc` file; the plain watchlist is gitignored.

## Android phone as the always-on publisher (Termux)

The Android phone can run the daily refresh and publish itself inside Termux, with no PC involved. `termux_setup.sh` installs the Termux packages (Chromium, Termux's `playwright` and `python-playwright`, Python libraries, GitHub CLI, cronie), clones this repo, signs in to GitHub, saves `PAGE_PASSPHRASE` to the gitignored `daily_price_agent/.env`, decrypts the watchlist, tests headless Chromium and schedules the daily run (11:30 phone local time by default).

Do **not** `pip install playwright` in Termux: use the Termux packages. Termux's Playwright is patched to drive the system Chromium (`chromium-browser` / `headless_shell`) through Termux's Node.js.

### One-time setup
1. Install **Termux** from [F-Droid](https://f-droid.org/packages/com.termux/) (or the [GitHub releases](https://github.com/termux/termux-app/releases)). Do **not** use the Play Store build.
   - Recommended: install **Termux:Boot** from F-Droid and open it once, so the schedule starts again automatically after a phone reboot.
   - Optional (for Amazon Fresh sign-in): install the **Termux:X11** APK (`termux-x11-default-release.apk`) from the [nightly release](https://github.com/termux/termux-x11/releases/tag/nightly).
2. Open Termux and run:
   ```bash
   pkg install -y curl
   curl -fsSL https://raw.githubusercontent.com/ras212000-cloud/shopping-agent/main/daily_price_agent/termux_setup.sh -o ~/termux_setup.sh
   bash ~/termux_setup.sh
   ```
3. During setup:
   - When `gh` prints a one-time code, open <https://github.com/login/device> and enter it while signed in as the GitHub account that owns `ras212000-cloud/shopping-agent` (`ras212000-cloud`). Return to Termux and press Enter if asked.
   - Enter the app passphrase when prompted (hidden input). Setup verifies it by decrypting `shopping_agent/output/watchlist_all.json.enc`; it is saved only in the gitignored `daily_price_agent/.env` (permissions `600`).
   - Setup adds `BROWSER_CONCURRENCY=1` and `BLINKIT_WORKERS=1` to `.env` so the phone runs one Amazon browser page and one Blinkit worker. You can tune these later if your phone has RAM to spare.
   - The first install downloads roughly 500 MB of packages and can take 10–20 minutes on Wi-Fi.

### First full refresh and publish
Run this once with Termux open and the phone charging:
```bash
termux-wake-lock
cd ~/shopping-agent/daily_price_agent
python home_publish.py
```
It checks all 201 items, builds the encrypted PWA and force-pushes it to `gh-pages`. It usually takes 15–45 minutes on a phone. When it finishes, open the app after a minute or two; the date and live prices should update. If the price check finishes but the push fails, retry just the build and publish with `python home_publish.py --skip-refresh`.

### Amazon Fresh sign-in (recommended, one-time)
Without an Amazon login, many Amazon Fresh grocery items show their historical price instead of a live price. To sign in on the phone:
1. Install the Termux:X11 app APK (link above) and open it once.
2. In Termux run:
   ```bash
   bash ~/shopping-agent/daily_price_agent/termux_amazon_login.sh
   ```
3. In the Termux:X11 window, sign in to Amazon.in (including OTP), wait until the script says signed-in was detected, then close the Chromium window. The cookies stay in `~/.local/share/daily_price_agent/browser_profile` on the phone and are reused by headless runs.

Opening the Termux:X11 app by itself shows **“Not connected”** — that is normal; the app only becomes a display once `termux_amazon_login.sh` starts the X server. The script does that, retries with `-legacy-drawing` if needed, and logs to `$PREFIX/tmp/termux-x11.log`. If it still doesn’t appear, open the Termux:X11 app from recents, or run `termux-x11 :0 >/dev/null 2>&1 &`, `export DISPLAY=:0`, and `python amazon_login.py` from `~/shopping-agent/daily_price_agent`.

### Daily schedule and logs
- `crond` runs `~/.termux/shopping-agent-daily.sh` every day at **11:30 AM phone local time** (it skips a run if another `home_publish.py` is still running). Change the time with `crontab -e`, or rerun setup with a custom schedule, e.g. `PUBLISH_CRON_SCHEDULE='0 9 * * *' bash ~/termux_setup.sh`.
- Check the schedule with `crontab -l` and `pgrep -a crond`.
- Watch runs with `tail -f ~/shopping-agent/daily_price_agent/output/home_publish.log`.
- Pull code updates later with `git -C ~/shopping-agent pull --ff-only` (or rerun `termux_setup.sh`).
- `home_publish.py` decrypts the watchlist from `watchlist_all.json.enc` on every run, so pushing an updated `.enc` file to `main` is enough.

### Keep Android from killing the job
- Keep the phone charging; the wake lock costs battery.
- Settings → Apps → Termux → Battery → **Unrestricted** (disable battery optimization). Do the same for Termux:Boot if installed.
- On Android 14+, turn on Developer options → **Disable child process restrictions** if your phone has it. On Android 12/13 or if that toggle is missing, connect USB debugging once and run:
  ```bash
  adb shell settings put global settings_enable_monitor_phantom_procs false
  ```
- Some manufacturers (Xiaomi/MIUI, Samsung, Oppo, Vivo, etc.) also have their own autostart or battery-saver settings; allow Termux to run in the background there too.
- Open Termux once after a reboot if Termux:Boot is not installed/opened.

## Android phone (installable app, free, no usage limits)

The page is a PWA: on Android Chrome it installs to the home screen, opens full-screen like an app, works offline with the last snapshot, and updates after each daily publish. The public page contains only encrypted shopping data; the passphrase is entered once per device and remembered there.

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
