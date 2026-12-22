# Blinkit Data Extractor 2

Windows app that collects product price, stock and delivery data from Blinkit for many keywords and PIN codes, keeps the history, and saves formatted Excel reports.

> Independent tool, not affiliated with Blinkit. See [LICENSE-NOTICE.txt](LICENSE-NOTICE.txt).

**Download:** get `BlinkitDataExtractor.exe` from the [latest release](https://github.com/Rites81/blinkit-intelligence-pro/releases/latest).

## Use
1. Double-click `BlinkitDataExtractor.exe`. It needs Windows 10/11 with Microsoft Edge (built in) or Google Chrome, and nothing else. The first launch takes a few seconds.
2. On **New Extraction**, enter keywords and PIN codes, or use **By city…**, **Import file…** or **Saved lists…**.
3. Press **Start**. **Pause** holds the run; **Stop** ends it and saves everything collected so far. **Continue unfinished** and **Retry failed** pick up the rest later, even after a crash.
4. Press **Open Excel report**. Reports go to `Documents\Blinkit Reports` unless you change the folder.

Windows SmartScreen may warn about the app because it is not code-signed: choose *More info → Run anyway*.

## Pages
| Page | What it does |
|---|---|
| Dashboard | Ten totals, availability and keyword charts, recent runs (double-click to open the report), alerts |
| New Extraction | Keywords, words to exclude, PIN codes, run controls, live log and results, HAR import |
| PIN Code Intelligence | Area, city, district and state for 19,586 PINs; checks which ones Blinkit serves |
| Product Intelligence | Filters, product image, match score and reason, approve/reject, export selected or filtered |
| Price Comparison | The same product across PIN codes: lowest, highest, spread, only in some locations |
| Availability Tracker | PIN code × keyword status grid for any run; failed checks listed separately |
| Historical Reports | Price, MRP, stock and delivery changes between runs, with a price chart |
| Alerts | Rules for price, discount, stock and delivery changes, for all or one PIN code or keyword |
| Scheduled Monitoring | Repeats a project hourly to weekly, or every 30 minutes or more |
| Export Center | 9-sheet Excel or 13-column CSV, by run, dates, PIN code or keyword |
| Settings | Match score, page limit, tries, folder, notifications, backup and restore, log export |

Use **Manage** at the top right to add, rename or delete projects. Each project keeps its own keywords, PIN codes and history.

## Unattended run
Writes a report and a `.log` beside it, and does not touch the app's saved history:

    BlinkitDataExtractor.exe --pins 110001,560001 --keywords "cervical collar,milk" --out C:\Reports\run.xlsx

## How it works
| Part | File | Approach |
|---|---|---|
| Location | `engine.py` | Looks the PIN up in Blinkit's own location search and accepts a suggestion only if Blinkit places it **inside that PIN**. Falls back to other suggestions, a second wording, then the PIN's post offices on the map, before marking it Unserviceable. |
| Extraction | `engine.py` | Opens the real search page in a normal Edge/Chrome window and reads the data the page loads. Each response is checked to be for the right PIN. It keeps loading pages until three in a row add no match. |
| Matching | `relevance.py` | Scores 0–100 with a reason. All meaningful keyword words must be in the title, after synonyms, plurals, units and small typos. |
| Storage | `db.py` | SQLite in `%LOCALAPPDATA%\BlinkitDataExtractor`. Each PIN code × keyword is saved as soon as it finishes. |
| Reports | `reporting.py` | 9-sheet workbook and CSV. |
| Interface | `gui.py`, `pages_run.py`, `pages_data.py`, `widgets.py` | PySide6; work runs off the interface thread. |

Failed checks (for example, no internet) are retried, then listed as failed. They are never reported as "Unserviceable", "Out of Stock" or "Product Unavailable".

## Limits
- Blinkit refuses hidden (headless) browsers, so background mode uses a **minimised** window. The app does not disguise itself or bypass security checks: if one appears, it shows the window and waits for you to complete it.
- Blinkit limits how many requests one connection may send (error 429). The app spaces out its requests, and when limited it waits 30 seconds or more and continues more slowly. If the limit lasts too long, the check is listed as failed or partial, never as complete: use **Retry failed** or **Continue unfinished**.
- Schedules run only while the app is open or in the system tray, and the PC is awake.
- Blinkit's search data has no usable product category, so there is no category filter.
- "Not in results" means a product was missing from that search. It may still be sold on Blinkit.
- Prices and delivery times are for one point inside each PIN. Blinkit can serve different parts of a PIN from different stores.
- If Blinkit changes its website, `engine.py` may need updating.
- Check that your use complies with Blinkit's terms, and keep runs moderate.

## Build
Run `build.ps1` with Python 3.12 from a short folder path. Tests: `python -m pytest`.
