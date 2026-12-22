# Architecture

Business logic has no Qt imports. The UI talks to it only through `AppContext` and a signal bus.

```
                ┌──────────────────────────── UI Layer (PySide6) ─────────────────────────────┐
                │ main_window · pages/{dashboard, extraction, analysis, admin} · charts · theme │
                └───────────────┬───────────────────────────────▲──────────────────────────────┘
                     calls      │                               │ Bus.engine_event (queued signal)
                ┌───────────────▼───────────────┐       ┌───────┴────────┐
                │ Extraction Controller         │──────▶│ Notification   │ alerts/engine.py
                │ engine/controller.py          │       │ Engine         │ (+ tray/in-app in UI)
                │ thread + asyncio loop,        │       └────────────────┘
                │ pause/stop, retries, limiter  │
                └──┬──────────┬─────────┬───────┘
                   │          │         │
     ┌─────────────▼──┐ ┌─────▼──────┐ ┌▼──────────────────┐
     │ Blinkit        │ │ Location   │ │ Product Matching   │ core/matching.py
     │ Integration    │ │ Resolution │ │ + Classification   │ core/classification.py
     │ integration/   │ │ location/  │ └────────┬──────────┘
     │ blinkit.py     │ │ resolver.py│          │
     │ parser.py      │ └────────────┘ ┌────────▼──────────┐
     │ har_import.py  │                │ Data Validation    │ core/validation.py, engine/records.py
     └────────────────┘                └────────┬──────────┘
                                                │ one transaction per task
                     ┌──────────────────────────▼───────────────────────────┐
                     │ Database Layer — SQLite (WAL)   db/database.py        │
                     └──────┬───────────────────────────┬───────────────────┘
              ┌─────────────▼──────┐         ┌──────────▼───────────┐  ┌───────────────────┐
              │ Analytics Engine   │────────▶│ Excel/CSV Reporting  │  │ Scheduler          │
              │ analytics/engine.py│         │ reporting/excel.py   │  │ scheduler/         │
              └────────────────────┘         └──────────────────────┘  └───────────────────┘
     Logging & recovery: exec_log/errors tables, app.log (token redaction), tasks-as-checkpoints,
     mark_interrupted() on startup, backup/restore.
```

## Modules

| # | Layer | Module | Notes |
|---|---|---|---|
| 1 | UI | `ui/` | Ten pages, sidebar and top bar, tray icon. Long work runs in `QThreadPool` (`run_bg`) or the controller thread, so the UI never blocks |
| 2 | Extraction Controller | `engine/controller.py` | Own thread with an asyncio loop; one worker per PIN (≤ 3); global `RateLimiter`; `backoff_delay`; pause/stop flags checked between tasks; emits progress/log/state/finished events |
| 3 | Blinkit Integration | `integration/blinkit.py` | Playwright. Fresh browser context per PIN; location via the site's own picker; header verification; passive response capture; lazy-load scrolling; block detection → `AccessRestricted` |
|   | Parsing | `integration/parser.py` | Pure functions: search JSON → `RawProduct`, card text → `RawProduct`, merge/dedupe, ETA, suggestion ranking, unserviceable/block text |
|   | Alternative source | `integration/har_import.py` | Parses user-saved HAR files with the same parser |
| 4 | Location Resolution | `location/resolver.py` | India Post CSV import, local lookup, API fallback + cache, city → PINs. `postal_valid=None` means *unknown* (network), never *invalid* |
| 5 | Product Matching | `core/matching.py` | Deterministic, explainable scoring; `product_key` gives variant identity (id or name + normalised pack size) |
| 6 | Data Validation | `core/validation.py`, `engine/records.py` | Input parsing, upload checks (size, type, formula-injection guard), price/discount maths, record validation before saving |
| 7 | Database | `db/database.py` | Schema, transactions, append-only `products`, `tasks` as checkpoints, match decisions, logs, schedules, backups |
| 8 | Analytics | `analytics/engine.py` | KPIs, latest views (window functions), comparison, change detection (`verified` flag), disappearance, summaries |
| 9 | Reporting | `reporting/excel.py` | 9-sheet workbook, exact 13-column primary sheet, CSV with injection neutralisation, atomic writes |
| 10 | Notifications | `alerts/engine.py` | Rule evaluation after each session, stored alerts, UI shows tray and in-app messages |
| 11 | Scheduler | `scheduler/scheduler.py` | Due/next-run arithmetic in the DB; the UI ticks every 30 s; minimum 30-min interval |
| 12 | Logging & Recovery | `app.py`, DB | Rotating `app.log` with secret redaction, crash → `interrupted` sessions, graceful shutdown (stop → finish active task → save) |

## Key decisions
* **Tasks are checkpoints.** Each (PIN, keyword) task row is committed together with its products in one
  transaction, so a stop, crash or power loss keeps every finished task and Resume continues with `pending` ones.
  `UNIQUE(task_id, product_key)` prevents duplicates on retry.
* **Business vs technical states are separate columns** (`availability` vs `tech_state`). Reports read only `availability`.
* **Every product is stored with an `is_match` flag**, including irrelevant ones. Users can review and approve
  them; reports use only matched rows.
* **Observation, not invocation.** The integration layer never calls Blinkit APIs itself; it records the
  responses the page loads, so it uses the same access a shopper has and nothing more.
