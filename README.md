# Comic Release Tracker

Track upcoming **Marvel** and **DC** *single-issue* comic releases for a
configured reading list. Normalises data from one or more sources into a single
schema, matches issues to your tracked series (with a review queue for
uncertain matches), stores everything in SQLite, shows it on a Streamlit
dashboard, and emails you a weekly digest / day-before reminders / release-date
change notices.

It ships with an **offline demo source** so you can run the whole thing with no
accounts and no network, then switch on live sources when ready.

---

## Data sources

| Source | Role | Coverage | Auth | Wrapper | Notes |
|---|---|---|---|---|---|
| **Fixture** | demo/offline | sample data | none | — | on by default; proves the pipeline |
| **Metron** (metron.cloud) | **primary (live)** | Marvel **+ DC** | account (user/pass) | `mokkari` | `issues_list` filters by store-date range & publisher; ~20 req/min, 5,000/day, enforced client-side |
| **Marvel API** (developer.marvel.com) | secondary (live) | Marvel only | public+private key | `esak` | official but perpetual beta; upcoming dates can lag |

No web scraping is used. New sources are added by implementing one
`SourceAdapter` (see `src/comic_tracker/sources/base.py`); nothing downstream
changes.

---

## Requirements

- Python **3.12+**
- Windows, macOS, or Linux (instructions below are for **Windows**)

---

## Setup (Windows)

```bat
:: 1. clone / unzip, then from the project root:
py -m venv .venv
.venv\Scripts\activate

:: 2. install (core only; add live sources as needed)
pip install -e .
:: optional live sources:
pip install -e .[metron]     :: Metron (primary)
pip install -e .[marvel]     :: Marvel (secondary)
pip install -e .[dev]        :: tests

:: 3. configuration
copy .env.example .env
copy config\tracked_series.example.yaml config\tracked_series.yaml
:: edit both files
```

`tzdata` is installed automatically — it is **required on Windows** because
Python's `zoneinfo` has no system timezone database there.

### Gmail app password

Gmail will not accept your normal password over SMTP. Instead:

1. Enable **2-Step Verification** on your Google account.
2. Create an **App Password**: <https://myaccount.google.com/apppasswords>
3. Put the 16-character value in `.env` as `SMTP_PASSWORD`, and set
   `SMTP_USERNAME` / `EMAIL_FROM` / `EMAIL_TO`.
4. Leave `EMAIL_DRY_RUN=true` until you've previewed a few emails.

---

## Running

```bat
:: initialise the database (idempotent)
python scripts\init_db.py

:: fetch releases from enabled sources
python scripts\fetch_releases.py

:: launch the dashboard
streamlit run src\comic_tracker\app.py

:: preview emails to .\previews (no send)
python scripts\send_digest.py

:: actually send (respects your SMTP settings)
python scripts\send_digest.py --send

:: only the weekly digest
python scripts\send_digest.py --kinds digest --send
```

The dashboard has a **Refresh data** button, so day to day you may not need the
CLI at all.

---

## Scheduling on Windows (recommended: Task Scheduler)

For a local machine, Windows Task Scheduler is more reliable than a long-running
process. Create two tasks that run inside the venv:

**Daily ingest + reminders (e.g. 07:30):**
```
Program:   C:\path\to\project\.venv\Scripts\python.exe
Arguments: C:\path\to\project\scripts\fetch_releases.py
Start in:  C:\path\to\project
```
Add a second action in the same task:
```
Arguments: C:\path\to\project\scripts\send_digest.py --kinds reminder date_change --send
```

**Weekly digest (e.g. Tuesday 08:00):**
```
Arguments: C:\path\to\project\scripts\send_digest.py --kinds digest --send
```

Tick *“Run whether user is logged on or not”* and *“Wake the computer to run”*.

### Alternative: always-on host

If you run this on a machine that's always on, use the built-in scheduler
instead of Task Scheduler:

```bash
python -m comic_tracker.scheduler
```

---

## Testing

```bat
pip install -e .[dev]
pytest
```

The suite runs entirely offline against the bundled JSON fixture and covers:
normalisation, issue-number parsing, format classification, series matching
(alias / two-volume / year / review), ingestion idempotency, variant
consolidation (and opt-out), collected-edition and 2nd-printing exclusion,
release-date-change detection, and source-failure resilience.

---

## How matching & de-duplication work

- Each release gets a **logical key**:
  `publisher | normalised-title | start-year | issue-number | suffix`.
  Ingestion upserts on this key, so re-runs never create duplicates and a
  **variant cover** (same logical key as its base issue) collapses into one
  release — unless a series sets `consolidate_variants: false`.
- Two volumes that share a title stay distinct because the **start year** is
  part of the key. If the year can't disambiguate them, the record goes to the
  **review queue** instead of being merged into the wrong volume.
- Matches are scored; confident ones are auto-accepted, borderline ones land in
  the review queue for a one-click confirm/reject on the dashboard.

---

## Configuration reference

- **Secrets / environment** → `.env` (see `.env.example`)
- **Reading list** → `config/tracked_series.yaml` (see the example for every field)

---

## Project layout

```
comic-release-tracker/
├─ src/comic_tracker/
│  ├─ normalisation.py     # titles, issue numbers, format classification (stdlib only)
│  ├─ matching.py          # series matching + confidence + review (stdlib only)
│  ├─ models.py            # NormalizedRelease DTO + SQLModel tables
│  ├─ config.py            # Settings (.env) + tracked-series YAML loader
│  ├─ database.py          # engine/session/init
│  ├─ logging_config.py    # structured JSON logging
│  ├─ http_client.py       # resilient HTTP (timeouts/retries/backoff)
│  ├─ alerts.py            # digest/reminder/date-change email (+ dry-run, idempotency)
│  ├─ scheduler.py         # optional APScheduler runner
│  ├─ app.py               # Streamlit dashboard
│  ├─ services/ingestion.py# fetch→filter→match→upsert→date-change pipeline
│  └─ sources/             # base + fixture + metron (primary) + marvel (secondary)
├─ scripts/                # init_db / fetch_releases / send_digest
├─ config/tracked_series.example.yaml
├─ tests/                  # unit + integration, offline
└─ pyproject.toml
```

## License

MIT.
