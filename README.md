# Beakon

Formerly LeadSense. The repository, the Render address, the `/mcp` address and the default database file keep the old name so nothing that points at them breaks.

Beakon is a FastAPI application that finds companies likely to pay a small studio for film, web or software work. It reads public launch, funding, job and community feeds, scores each lead against a saved ideal customer, researches the company, drafts outreach, and shows the pipeline in a browser dashboard and to Claude over MCP.

## 🚀 Features

- **Lead sources:** paid projects on remote job boards, freelance requests on Hacker News and Reddit, the YC directory, Launch HN, funding news (data from the [GDELT Project](https://www.gdeltproject.org/)), Show HN, Product Hunt, new GitHub products with a website, HN hiring posts, YouTube, RSS, Greenhouse and GitHub issues. Each is switched on or off in the Sources tab. Funding news comes from EU-Startups: TechCrunch, Inc42 and Entrackr are paused until they give permission. Beakon opens no page of a site in `PAUSED_SITES`, in a scan or in research; take a site off that list to read it again.
- **Scheduled scans:** APScheduler reads the enabled sources every `SYNC_INTERVAL_MINUTES`; slow-moving ones less often. `SCHEDULER_ENABLED` turns it off.
- **Dashboard files:** `index.html` and `styles.css` name each file with its version (`app.js?v=...`), so browsers can keep it. After changing one, run `pytest tests/test_speed.py`: it says which version to write.
- **Sleeping on Render:** a free instance sleeps after about 15 idle minutes and wakes on the next request, which can take a minute. The app never keeps itself awake, so it only uses free hours while someone uses it. Two minutes after waking it scans, unless a scan ran within the last sync interval.
- **Lead scoring:** Each lead receives an integer score from 0 to 5 using the fixed technology-skill map in `app/services/scorer.py`; unknown technologies score zero.
- **Duplicate handling:** One company (by website) is stored once, unless it posts a paid request. A funding round that several news sites report is one lead. Sync skips URLs already stored and removes repeated URLs from a fetched batch. The database enforces URL uniqueness, and a duplicate manual creation returns HTTP 409.
- **Your business, and web searches by your Claude:** Settings holds what you sell, whom you help and why they buy (`/business-profile`). New leads are scored against it, and the connector's `plan_lead_search` hands it to your own Claude with the steps and rules of a web search. Leads saved with the source "Web search" need the page they were read on, may not come from LinkedIn, Facebook, Instagram or X, and are limited to 15 a day from one site.
- **Postal address:** emails to US companies carry the address from Settings, and are not sent without one unless it is typed into the message. Where a company is comes from its post; `country` on the lead overrules that.
- **Adding leads yourself:** `POST /api/leads` (one) and `POST /api/leads/bulk` (up to 50, one result per lead in order), the connector's `add_lead` and `add_leads_bulk`, and **Add lead** / **Import CSV** on the Leads page. A lead needs a `company_name` and a website, email or profile link. It is matched by domain, then email, profile link and company name; a match comes back with `matched_on`, and `merge: true` fills only its empty fields and appends notes and DM drafts. `research: true` queues research, one lead at a time. Nothing is sent.
- **Daily shortlist:** after a scan Beakon researches its own best leads, one at a time, with its own Gemini or Groq key, and shows up to 5 that are ready to pitch (`GET /api/leads/shortlist`, "Ready to pitch" on the Leads page). Each has a company site that was read, a contact with the page that shows it, a fresh reason to write and a pitch written for that company. Fewer than 5 pass: fewer are shown. At most `SHORTLIST_DAILY_RESEARCH` leads in 24 hours; nothing is sent.
- **Clean up leads:** "Clean up" on the Leads page (`GET` and `POST /api/leads/cleanup`) lists weak, repeated, dismissed and old untouched leads, and deletes the groups you choose. Leads you contacted, noted, qualified or added yourself always stay. Deleted leads are remembered in `removed_leads`, so scans don't store them again; a company comes back only with news (funding, hiring, a paid request).
- **Same-company check:** before a website is used, Beakon's own AI (`app/services/company_match.py`) compares what the lead says the company makes with what the page says. A namesake's site is dropped, with every address and profile read there. When the name's obvious address is somebody else's, it tries others (`.co.in`, `try...com`, `...pro.com`), up to three per lead. Of a page over 1 MB, as big shops have, it reads the first 1 MB. A site Beakon looked up itself is saved only after a clear yes. Only leads with a confirmed site can be on the shortlist.
- **Browser dashboard:** The responsive Tailwind CSS interface uses checked-in local assets and system fonts, loads leads through the API, and provides search, score filtering, sorting, client-side pagination, and summary cards. It does not connect directly to SQLite or update in real time.
- **Database health and migrations:** `/health` checks the database, and Alembic manages schema migrations.

## 🛠️ Tech Stack

**Backend**

- **Framework:** FastAPI (Python)
- **Database:** SQLite via SQLAlchemy (Async)
- **Migrations:** Alembic
- **Automation:** APScheduler
- **Network:** aiohttp, Pydantic (Data Validation)

**Frontend**

- **UI/UX:** HTML5, locally built Tailwind CSS, system fonts
- **Logic:** Vanilla JavaScript (ES6+), Fetch API; dashboard stats and pagination operate on API responses in the browser
- **Interface:** Responsive lead-pipeline dashboard

## ⚙️ Getting Started

### 1. Backend Setup

Clone the repository and install the hash-pinned runtime dependencies:

```bash
git clone https://github.com/ashu-s1ngh/LeadSense_v3.git
cd LeadSense_v3
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# macOS/Linux:
source .venv/bin/activate
pip install --require-hashes -r requirements.lock
```

`requirements.txt` lists direct runtime dependencies; `requirements.lock` includes the pinned transitive packages and hashes. Regenerate the lock after changing runtime dependencies with `pip-compile --generate-hashes --output-file=requirements.lock requirements.txt`.

### Running the tests

The tests are offline: GitHub is faked and any real network call fails the test.

```bash
pip install -r requirements-dev.txt
python -B .github/scripts/check_secrets.py
python -m pytest
```

### 2. Database Initialization

Beakon uses Alembic to manage the SQLite database schema. Construct the tables by running the latest migration:

```bash
alembic upgrade head
```

### 3. Run the API Engine

Start the FastAPI server. The APScheduler background task fetches new GitHub issues every 60 minutes; the first run is one interval after start-up, so use "Force sync now" on the dashboard for an immediate fetch.

```bash
uvicorn app.main:app --reload
```

By default uvicorn listens on `127.0.0.1`, so only this machine can reach the API. When running it:

- **Do not pass `--host 0.0.0.0`.** The API has no login, and that address opens it to every machine on the network.
- **Add `--limit-concurrency 20`**, far more than one person's dashboard uses at once. While 20 connections are open or 20 requests are running, uvicorn answers every new request with 503 at once and does not call the app, so a flood cannot pile work onto it. It closes none of the open connections: a held one stays open, and while held ones fill the limit the dashboard gets 503 too.
- **Put a reverse proxy in front of anything reachable from another machine.** Neither this app nor uvicorn ends a new connection that sends its request headers slowly or sends nothing at all (`BODY_TIMEOUT_SECONDS` starts only when the body is read), so that needs a proxy with time limits for both.

### Configuration

Settings are listed with safe defaults in the checked-in `.env.example`. Copy it to `.env` and change what you need;
`.env` is ignored by Git. Settings are read from the environment or from a `.env` file in the folder the server is
started from.

| Setting | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | `sqlite+aiosqlite:///./leadsense.db` | Database location. The legacy `Database_URL` name is also accepted. The server and Alembic resolve relative SQLite paths from the repo's folder. Run `alembic` from the repo root, or pass its `alembic.ini` with `-c` when starting elsewhere |
| `CORS_ORIGINS` | empty (same-origin only) | Comma-separated cross-origin pages allowed to call the API; the API-served dashboard works without an entry. Add a development origin explicitly when using the separate server |
| `ALLOWED_HOSTS` | `127.0.0.1,localhost` | Comma-separated host names the API answers to; a request under any other name gets 400. Plain names only, no `*` and no port; an IPv6 address in brackets, `[::1]` |
| `SYNC_INTERVAL_MINUTES` | `60` | Minutes between background fetches (range 5–10,080) |
| `SYNC_COOLDOWN_SECONDS` | `10` | Seconds that must pass after a sync was started through the API before the next one is let through; one asked for sooner gets 429 with `Retry-After`. `0` switches it off; maximum 3600. The background fetch is not held back by it |
| `SHORTLIST_DAILY_RESEARCH` | `20` | Leads Beakon may research by itself in 24 hours for the daily shortlist, one AI call each (range 0–200); 0 switches it off |
| `MANUAL_LEADS_PER_MINUTE` | `30` | Manual leads allowed per client address and process in a rolling minute (range 1–300); excess requests get 429 with `Retry-After` |
| `GITHUB_TOKEN` | empty | Optional GitHub token; with one, GitHub's search allows 30 requests a minute and not 10. Use a fine-grained token with no repository permissions and keep it in `.env`, which Git ignores |
| `MAX_BODY_BYTES` | `65536` | Largest request body accepted, in bytes; a larger one gets 413 (minimum 32768, maximum 10485760) |
| `BODY_TIMEOUT_SECONDS` | `30` | Seconds a request body may take to arrive in full; a slower one gets 408 (minimum 5, maximum 300) |
| `SCHEDULER_ENABLED` | `true` | Set to `false` to run the API without the background fetch |
| `DB_ECHO` | `false` | Set to `true` to log SQL statements with their values; database errors may also include parameter values. Keep it off outside local debugging |
| `LOG_LEVEL` | `INFO` | Lowest level of the app's own log lines that is written: `DEBUG`, `INFO`, `WARNING` or `ERROR`, in capitals; any other value stops the start. The scheduler's warnings (a missed run) are written whatever it says |
| `API_DOCS_ENABLED` | `false` | Set to `true` to expose `/docs`, `/redoc` and `/openapi.json`; keep disabled when the API is reachable by others |

### 4. Launch the Dashboard

The API serves the dashboard at `http://127.0.0.1:8000/dashboard/` with the default settings; no second server is required.

The checked-in dashboard assets work without a CSS build step. To change Tailwind classes or rebuild its local stylesheet, install the pinned Node development dependency and run:

```bash
npm ci
npm run build:css
```

For frontend development, serve the `frontend` directory on port 5500, either with VS Code Live Server or with:

   ```bash
   python -m http.server 5500 --bind 127.0.0.1 --directory frontend
   ```

Then open `http://127.0.0.1:5500`. The dashboard fetches leads from the API at `http://127.0.0.1:8000`; because the development server is a separate origin, add it explicitly to `.env`, for example `CORS_ORIGINS=http://127.0.0.1:5500`.

Opening `index.html` straight from disk does not work because a browser page loaded with the `file:` scheme has an origin that is not in `CORS_ORIGINS`. To serve the dashboard from a different address, set a comma-separated list in `.env`, for example `CORS_ORIGINS=http://127.0.0.1:3000,http://localhost:3000`. Wildcards are rejected at start-up. If the API itself is reached under another name than `127.0.0.1` or `localhost`, add that name to `ALLOWED_HOSTS`.

## 🏗️ Project Architecture

```text
LeadSense_v3/
├── alembic/                # Database migration scripts
│   ├── env.py
│   └── versions/
├── app/
│   ├── main.py             # FastAPI app, lifecycle, and dashboard route
│   ├── api/
│   │   └── leads.py        # Lead list, creation, and GitHub sync endpoints
│   ├── core/               # Settings, request limits, host checks, and security middleware
│   ├── db/
│   │   ├── base.py         # SQLAlchemy declarative base
│   │   ├── models.py       # SQLAlchemy Lead model
│   │   └── session.py      # Async engine and session factory
│   ├── schemas/
│   │   └── lead.py         # Pydantic validation models
│   └── services/
│       ├── automation.py   # Scheduled GitHub sync job
│       ├── github.py       # GitHub Search API client
│       ├── leads.py        # Lead persistence and duplicate handling
│       ├── limits.py       # Sync cooldown and request rate limiting
│       └── scorer.py       # Fixed-map lead scoring
├── frontend/
│   ├── index.html          # Dashboard markup
│   ├── app.js              # Dashboard behavior
│   ├── styles.css          # Page-specific styles
│   └── tailwind.css        # Built local utility stylesheet
├── tests/                  # Offline pytest suite
├── alembic.ini             # Alembic configuration
├── package.json            # Optional Tailwind CSS build
├── package-lock.json       # Pinned Node development dependency tree
├── tailwind.config.js
├── requirements-dev.txt    # Test and development dependencies
├── requirements.txt       # Direct runtime dependencies
└── requirements.lock      # Hash-pinned runtime dependency set
```

## 📖 Development Philosophy

The repository includes a project journal and roadmap alongside the application code. Current development focuses on the FastAPI service, scheduled GitHub fetching, SQLite persistence, and the browser dashboard.

## Planned Product Direction

The proposed hosted, multi-tenant Signal Portal is **not implemented in the current app**. The preserved product brief and security-first delivery plan are available in [the original design spec](docs/superpowers/specs/2026-11-20-signal-portal-design.md) and [the implementation plan](docs/superpowers/plans/2026-12-03-signal-portal-implementation-plan.md). The detailed, owner-gated task breakdown is in Phase 6 of `TODO_CHECKLIST.md`. Until its authentication, tenant-isolation, and operational gates pass, this repository remains the local FastAPI/SQLite application described above.

## 🗺️ Roadmap

- [x] Wire the "Force Sync Now" UI button to trigger immediate backend fetches.
- [x] Add opportunity sources beyond GitHub.
- [ ] Implement Discord webhooks for instant notifications on leads scoring 4 or higher.
- [ ] Transition from local web view to a native desktop application wrapper (Tauri/Electron).
