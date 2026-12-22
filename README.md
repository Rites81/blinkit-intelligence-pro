# Blinkit Intelligence Pro

A Windows desktop app for collecting, organising and monitoring Blinkit product prices and availability
across many search keywords and Indian PIN codes, with relevance matching, four-state availability
classification, price history, alerts, scheduling and formatted Excel/CSV reports.

> Independent tool — not affiliated with, endorsed by or connected to Blinkit / Zomato.

---

## ⚠ Read first: live-extraction status (verified 21 Dec 2026)

| Item | Status |
|---|---|
| Blinkit site structure (location picker, search JSON, product cards) | **Verified manually** in a normal browser on 21 Dec 2026; the parser is built and unit-tested against that structure. |
| Automated live extraction (Playwright, headless Chromium) | **Blocked by Blinkit**: the first request returned **HTTP 403**. The app detects this, stops the session as **"Access Restricted"**, keeps all tasks resumable, and does **not** try to get around it. |
| Visible-browser mode | Not tested. Available when running from source (Settings → untick *Run the browser hidden*). The portable build bundles only the headless Chromium (to stay ~570 MB instead of ~1.3 GB), so visible mode there shows a clear error. Whether Blinkit allows any automated mode from your machine is unknown. |
| Packaged exe | Verified on Windows 11: `Blinkit Intelligence Pro.exe --selftest` checks imports, database, Excel and the bundled Chromium (writes `selftest.txt` in the data folder), and the GUI launches. Not yet tested on a separate clean PC. |
| Alternative data source | **HAR import** (New Extraction → *Import HAR*): browse blinkit.com yourself, save the network log, and the app parses the same search responses with the same parser. Data imported this way is labelled "HAR import" everywhere. |

The app **never shows simulated data as real data**. The dashboard is empty until you run an extraction or import
a HAR. The only synthetic data ships in `samples/SAMPLE_Blinkit_Intelligence_Report.xlsx`, where every product
name begins with `SAMPLE` and a red banner says the values are not real prices.

### Compliance design
* No login, no cart actions, no direct calls to private endpoints. The engine only *observes* responses the page itself loads.
* No CAPTCHA solving, fingerprint spoofing, proxy rotation or other evasion. A challenge, HTTP 403 or HTTP 429 stops the session.
* Safe defaults: 1 browser, ≥ 4 s (±25 % jitter) between page loads, exponential backoff. Hard limits that the UI cannot exceed: concurrency ≤ 3, delay ≥ 2 s, retries ≤ 5, schedules ≥ 30 min.
* Check Blinkit's Terms of Use before using automated extraction. You are responsible for how you use the tool.

---

## Features

| Area | What it does |
|---|---|
| **Dashboard** | 10 KPIs (PINs, keywords, unique products, in/out of stock, unserviceable PINs, avg delivery, avg discount, price changes, tasks), availability donut, status-by-keyword chart, recent sessions, alerts |
| **New Extraction** | Projects; keywords (comma/line/CSV/XLSX import, duplicate detection, saved lists with groups, per-keyword negative words); PIN codes (validation, duplicates, invalid warnings, postal resolution); city → PIN selection; Start / Pause / Resume / Stop / Retry failed / Clear / Continue interrupted; live progress (current PIN, keyword and product, totals, elapsed, ETA) and colour-coded live log |
| **Location engine** | PIN → area, city, district, state (local India Post directory, else api.postalpincode.in, cached). Picks Blinkit location suggestions that match the postal state/district (Blinkit really does suggest *"110001 Sector-29, Rohtak, Haryana"* for a Delhi PIN), tries alternatives, and confirms the location in the site header. Five classes: Serviceable / Unserviceable / Invalid PIN / Verification failed / Temporary error. A network failure is never classed as unserviceable. |
| **Extraction engine** | Captures search JSON plus rendered cards: name, variant, MRP, price, discount, stock, per-product ETA, product id, URL, image, brand, sponsored flag. Handles lazy loading, empty results and lost location; de-duplicates records |
| **Relevance matching** | Normalisation, abbreviations (BP → blood pressure), synonyms, product-type concepts with conflict lists, accessory penalties, user negative keywords (hard exclusion), brand recognition, fuzzy similarity. Gives a 0–100 score with reasons and a configurable threshold. Users can approve or reject matches, and decisions apply retroactively and to future runs. Sponsored items are kept when relevant |
| **Four-state classification** | In Stock / Out of Stock / Product Unavailable / Unserviceable per PIN × keyword. Technical states (Invalid PIN, Extraction failed, Verification pending, Temporary error, Access restricted) appear only in logs and the Errors sheet |
| **Product Intelligence** | Filter by brand, category, name, keyword, PIN, city, price range, discount range and stock status; sort; image and details panel; export selected or filtered rows |
| **Price Comparison** | Same variant across PINs (product id, or normalised name + pack size where 1 kg = 1000 g). Highlights lowest and highest available price, max discount, price spread, and items available in some locations only |
| **Availability Tracker** | Colour-coded PIN × keyword matrix per session, plus a separate technical-state table |
| **Historical Reports** | Append-only history with ranges of 24 h / 7 / 30 / 90 days or custom. Shows price, MRP, discount, stock and ETA changes, a significance threshold and interactive price-history line charts. Changes that can't be verified because data is missing are labelled as such |
| **Alerts** | Price drop or rise > X %, discount change, back in stock, out of stock, delivery > X min, delivery change, disappeared from results. Optional PIN/keyword scope. Shown as in-app and desktop (tray) notifications |
| **Scheduling** | Hourly, 3 h, 6 h, 12 h, daily, weekly or custom (≥ 30 min) per project; enable or disable. Runs while the app is open or minimised to tray. **It does not run when the app is closed** (no Windows service); overdue jobs run once at next launch |
| **Reports** | Excel with 9 sheets; the primary sheet uses the exact 13 columns, with green header, freeze pane, filters, ₹, % and date formats, alternating rows and status colours. CSV with the same 13 columns. Exports cover a session, a date range, one PIN, one keyword, or filtered/selected products, with your own folder and filename |
| **Data** | SQLite (WAL, transactions); multiple projects; backup and restore with integrity check; log export; crash recovery (interrupted sessions resume from checkpoints) |

### Excel primary sheet — exact column order
`Platform Name · PIN Code · City Name · Area Name · Search Keyword · Product Full Name · Quantity / Unit · MRP ·
Discounted Price · Discount Percentage · Delivery Time · In-Stock Status · Timestamp`

Other sheets: Executive Summary, PIN Code Summary, Keyword Summary, Price Comparison, Out of Stock Products,
Unserviceable Locations, Price Change History, Extraction Errors.

Discount % = ((MRP − Discounted Price) / MRP) × 100. It is left blank when MRP or price is missing or zero, and set to 0 when the price is above MRP.

---

## Running

### Packaged app
Unzip the portable folder and run **`Blinkit Intelligence Pro.exe`**. No Python needed; Chromium is bundled in
`ms-playwright\`. Data is stored in `%LOCALAPPDATA%\BlinkitIntelligencePro\` (database, settings, `app.log`).

### From source
```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python -m playwright install chromium
.\.venv\Scripts\python run.py
```

### Tests
```powershell
.\.venv\Scripts\python -m pytest
```
100 tests cover PIN validation, location resolution, serviceability handling, relevance (including the real
off-target results Blinkit returned for "digital bp machine"), prices and discounts, duplicates, the four-state
classification, Excel/CSV generation, partial saves on stop, crash recovery, retry/backoff, concurrency, rate limiting,
alerts, scheduling, HAR import, backup/restore and an offscreen UI smoke test.

### Build the .exe
```powershell
powershell -ExecutionPolicy Bypass -File build\build.ps1 -Python .\.venv\Scripts\python.exe
```
Output: `dist\Blinkit Intelligence Pro\` (portable folder). Build from a short path such as `C:\src\bip`, because
deep paths can exceed Windows' 260-character limit.

### Postal directory (recommended)
For offline PIN resolution and city → PIN selection, download the **All India Pincode Directory** CSV from
data.gov.in (Open Government Data) and import it in **PIN Code Intelligence → Import India Post directory**.
Without it, single PINs are resolved through api.postalpincode.in and city search uses its post-office search.

### HAR import (alternative source)
1. Open blinkit.com in Chrome or Edge and set your delivery location.
2. Press F12 → **Network**, then search for your products and scroll the results.
3. Right-click in the Network list → **Save all as HAR with content**.
4. In the app: New Extraction → **Import HAR** and enter the PIN code you had selected.

Limits: per-product delivery ETA is not in the JSON, so it is left blank. The PIN comes from you, not from the file.

---

## Files
```
blinkit_intel/        application package (see ARCHITECTURE.md)
tests/                automated test suite (pytest)
samples/              sample keyword/PIN inputs (CSV, XLSX) + SAMPLE report (synthetic, labelled)
build/                PyInstaller spec, build script, asset generator
run.py                entry point
```

## Demonstration
No screen recording is included. A recording would only show live extraction failing with *Access Restricted*,
because headless access is refused, unless Blinkit allows access from the recording machine. Suggested walkthrough
using real data:
launch the exe → Dashboard (empty) → create a project → enter keywords and PINs (or load `samples/`) → City
Selection → *Validate & resolve locations* → *Start Extraction* (watch the log; if Blinkit restricts access the app
says so) → *Import HAR* recorded from your own browser → Product Intelligence (approve/reject) → Availability
Tracker → Price Comparison → Export Center (open the Excel) → Historical Reports after a second run →
Scheduled Monitoring.
