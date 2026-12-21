# LeadSense — Master Execution TODO (Priority Ordered)

> **Instructions for AI Agents & Engineers (Read First):**
> 1. **Execute strictly in priority order (`P0` → `P1` → `P2` → `P3` → `P4`).** Security is always top priority.
> 2. **One task per turn.** Never bundle unrelated changes.
> 3. **Offline tests only.** `tests/network_guard.py` blocks real sockets and DNS. Mock all HTTP/LLM/DNS calls in `pytest`.
> 4. **Keep modules clean & thin:** Routes in `app/api/` only validate input (Pydantic `extra="forbid"`) and return responses; business logic lives in `app/services/`. Never duplicate URL validation or HTTP fetch logic.
> 5. **Run tests after every edit (Windows PowerShell):**
>    ```powershell
>    $env:TMPDIR = "$PWD\.venv\tmp"; $env:TEMP = "$PWD\.venv\tmp"; $env:TMP = "$PWD\.venv\tmp"
>    .\.venv\Scripts\python.exe -B -m pytest -q --tb=short
>    ```
>    *(On macOS/Linux use `.venv/bin/python -B -m pytest -q --tb=short`.)*

---

## P0 — Security & Test Suite Stability (Do First) — **COMPLETED**

### [x] `P0.1` Harden `enrichment.py` Response Caps, Redirects, Domain Validation & `requirements.txt`
- **Why (Security & Build):**
  1. `app/services/enrichment.py` imports `httpx`, which is missing from `requirements.txt` (`tests/test_requirements.py::test_requirements_lists_every_direct_app_import` currently fails!).
  2. `_safe_get()` currently reads `resp.text` without a streaming byte cap (`MAX_ENRICH_BYTES`), risking memory exhaustion (DoS) on huge prospect pages.
  3. `_check_domain_mx()` calls `dns.google` without validating the domain string against a strict hostname regex.
- **Files:** `requirements.txt` (or switch `enrichment.py` to `aiohttp`), `app/services/enrichment.py`, `tests/test_enrichment.py`, `tests/test_requirements.py`
- **Steps:**
  1. Either pin `httpx` in `requirements.txt` (matching `.venv`) OR replace `httpx` in `app/services/enrichment.py` with `aiohttp` (already in `requirements.txt`).
  2. In `app/services/enrichment.py`, add `MAX_ENRICH_BYTES = 512_000` (512 KB). In `_safe_get()`, check `Content-Length` and cap read bytes at `MAX_ENRICH_BYTES`, returning `None` if exceeded.
  3. Before calling `https://dns.google/resolve?name=...` in `_check_domain_mx(domain)`, validate `domain` with `^[a-z0-9.-]{1,253}$` and return `False` if invalid.
  4. Add offline tests in `tests/test_enrichment.py` verifying: (a) oversized page (>512 KB) is rejected safely, (b) invalid domain chars never reach `dns.google`, (c) redirect to `http://127.0.0.1` is blocked.
- **Verify:** `.\.venv\Scripts\python.exe -B -m pytest tests/test_enrichment.py tests/test_requirements.py tests/test_security.py -q --tb=short`

### [x] `P0.2` Remove Third-Party CDN Scripts & Enforce Strict CSP (`S13` / `S23`)
- **Why (Security):** `frontend/index.html` loads Tailwind from `https://cdn.tailwindcss.com` and fonts from Google Fonts without Subresource Integrity (SRI), preventing a strict `Content-Security-Policy: script-src 'self'`.
- **Files:** `frontend/index.html`, `frontend/styles.css` (new or compiled), `app/core/security_headers.py`, `tests/test_security.py`
- **Steps:**
  1. Replace the `cdn.tailwindcss.com` runtime `<script>` and Google Fonts `<link>` in `frontend/index.html` with a local static CSS file (`frontend/styles.css`) served from `/dashboard/styles.css`.
  2. Update `SECURITY_HEADERS["Content-Security-Policy"]` in `app/core/security_headers.py` to include `default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; base-uri 'none'; object-src 'none'; frame-ancestors 'none'; form-action 'self'`.
  3. Update any `tests/test_security.py` assertions that check `SECURITY_HEADERS["Content-Security-Policy"]` to match the new policy.
- **Verify:** `.\.venv\Scripts\python.exe -B -m pytest tests/test_security.py -q --tb=short`

### [x] `P0.3` Align `tests/test_dashboard.py` With `frontend/index.html` + `frontend/app.js`
- **Why (Reliability):** `tests/test_dashboard.py` currently has ~95 failures because its assertions still inspect the old single-file `frontend/index.html` inline `<script>` instead of `frontend/app.js`.
- **Files:** `tests/test_dashboard.py`
- **Steps:**
  1. Read `frontend/index.html` AND `frontend/app.js` in `tests/test_dashboard.py` (`PAGE` + `SCRIPT`).
  2. Preserve all security invariants (every dynamic `href` uses `safeUrl()`, every dynamic text uses `escapeHtml()`, author uses `<bdi>`, no `eval`/`Function`/`document.write`, no `target="_blank"` without `rel="noopener noreferrer"`, no character references in markup).
  3. Update stale CSS/line-count assertions that referenced the old single-page layout so `tests/test_dashboard.py` passes 100%.
- **Verify:** `.\.venv\Scripts\python.exe -B -m pytest tests/test_dashboard.py -q --tb=short`

### [x] `P0.4` Windows Root-Folder Test & Test Suite Stability Guard Fixes
- **Why (Security & Usability):** When `AUTH_REQUIRED=true` in `.env`, `frontend/app.js` never sends `X-API-Key` or `Authorization`, locking out the dashboard. Also `tests/test_security.py` root-folder test should tolerate Windows `.venv` / `_avast_` artifacts cleanly.
- **Files:** `frontend/index.html`, `frontend/app.js`, `tests/test_security.py`
- **Steps:**
  1. Add a helper `apiFetch(url, options)` in `frontend/app.js` that attaches `X-API-Key` from `sessionStorage` (or prompts via a lightweight Settings modal on `401`). Never store keys in `localStorage` or hardcode them.
  2. Update all `fetch(...)` write calls (`POST`, `PUT`, `PATCH`, `DELETE`) in `frontend/app.js` to use `apiFetch(...)`.
- **Verify:** `.\.venv\Scripts\python.exe -B -m pytest tests/test_security.py tests/test_smoke.py -q --tb=short`

---

## P1 — Lead Extraction, Scoring, Contact Extraction & Research

### [x] `P1.1` Persist `website_url`, `company_summary`, and `detected_gaps` on `Lead`
- **Status:** Done earlier: `Lead.website_url` is stored; summary and gaps live in `enrichment_json` and show on the lead page.
- **Why (Gap):** `POST /leads/{id}/research` resolves an aggregator URL (e.g. HN/Reddit/GitHub) to the startup's real homepage, but only saves `contact_email`, `mx_verified`, and `score_rationale`. Reloading the page loses `website_url` and `company_summary`.
- **Files:** `app/db/models.py`, `alembic/versions/` (new batch migration), `app/schemas/lead.py`, `app/api/leads.py`, `frontend/app.js`, `tests/test_enrichment.py`
- **Steps:**
  1. Add `website_url: Mapped[str | None] = mapped_column(String(255), nullable=True)` and `company_summary: Mapped[str | None] = mapped_column(String(255), nullable=True)` to `Lead` in `app/db/models.py` and `LeadResponse` in `app/schemas/lead.py`.
  2. Create an Alembic migration using `op.batch_alter_table("leads", ...)` with `upgrade()` and `downgrade()`.
  3. In `app/api/leads.py:research_lead()`, persist `lead.website_url = result["resolved_url"][:255]` (when present) and `lead.company_summary = result["company_summary"][:255]`.
  4. In `frontend/app.js` (`mapBackendLead` & `renderDossier`), prefer `row.website_url || row.url` for the Dossier website link and display `row.company_summary` in `dossier-tagline`.
- **Verify:** `.\.venv\Scripts\python.exe -B -m pytest tests/test_enrichment.py tests/test_migrations.py -q --tb=short`

### [x] `P1.2` Extract Tech & Creative Keywords From Lead Titles at Ingestion
- **Status:** Done 2026-12-21 (`b3fe505`): `extract_skill_tags` in `scorer.py`, called by `build_lead`.
- **Why (Scoring Accuracy):** Providers (`show_hn`, `reddit`, `product_hunt`, `vc_funding`) tag leads mostly with the search keyword (e.g., `["saas", "show_hn"]`), so `ProgressionEngine` cannot differentiate an AI Agent startup from a generic SaaS before research runs.
- **Files:** `app/services/scorer.py`, `app/services/leads.py`, `tests/test_radar_scoring.py`
- **Steps:**
  1. Add `extract_skill_tags(title: str, existing_tags: list[str]) -> list[str]` in `app/services/scorer.py` using word-boundary regex (`\b...\b`) against `ProgressionEngine().my_skills` keys (plus common aliases like `ai agent` -> `agents`, `video editor` -> `video_editing`).
  2. Call `extract_skill_tags` in `app/services/leads.py:build_lead()` before `engine.calculate_score(...)`, capping total tags at `TAGS_MAX_COUNT` (20).
  3. Add unit tests in `tests/test_radar_scoring.py` verifying word-boundary matching (e.g. `"go"` does not match `"good"`, `"ai"` matches `"AI agent"`).
- **Verify:** `.\.venv\Scripts\python.exe -B -m pytest tests/test_radar_scoring.py tests/test_sync.py -q --tb=short`

### [x] `P1.3` Add `dnspython` MX Fallback in `_check_domain_mx`
- **Status:** Done 2026-12-21 (`5a3d06a`): Cloudflare DoH as fallback (no new dependency), null MX, strict hostname.
- **Why (Reliability):** `_check_domain_mx()` in `app/services/enrichment.py` depends solely on `https://dns.google/resolve`. If `dns.google` is unreachable or rate-limited, MX verification falsely returns `False`.
- **Files:** `app/services/enrichment.py`, `tests/test_enrichment.py`
- **Steps:**
  1. Keep `dns.google` as primary (or `dnspython` `dns.resolver.resolve(domain, "MX", lifetime=4.0)` as async fallback via `asyncio.to_thread` when `dns.google` fails or times out).
  2. Respect RFC 7505 Null MX (`exchange == "."` -> `False`).
  3. Add offline mocked test in `tests/test_enrichment.py` covering fallback when `dns.google` returns `503`.
- **Verify:** `.\.venv\Scripts\python.exe -B -m pytest tests/test_enrichment.py -q --tb=short`

### [x] `P1.4` Normalize Provider Source Names & Improve YouTube/JobBoard Evidence
- **Status:** Done earlier: `SOURCE_LABELS`/`normalizeSourceSlug` in `app.js`; YouTube flags a cadence drop.
- **Why (Consistency):** `RadarConfig.enabled_sources` uses `"show_hn"`, `"product_hunt"`, `"vc_funding"`, while `Lead.source` stores `"Show HN"`, `"Product Hunt"`, `"VC Funding"`. `frontend/app.js` filters must map cleanly between both, and `JobBoardProvider` / `YouTubeProvider` should attach concrete evidence tags (`cadence_drop`, `hiring`, `video_editing`).
- **Files:** `app/services/providers/youtube.py`, `app/services/providers/job_boards.py`, `frontend/app.js`, `tests/test_sync.py`
- **Steps:**
  1. Ensure `YouTubeProvider` adds `"cadence_drop"` to `tech_stack` when `drop_ratio >= 0.4` or `days_gap >= 14` so `detect_intent_cues()` flags `"Demo/content gap"`.
  2. Add a source-filter dropdown mapping in `frontend/app.js` so selecting `"Show HN"` or `"show_hn"` works consistently.
- **Verify:** `.\.venv\Scripts\python.exe -B -m pytest tests/test_sync.py tests/test_launches_rss.py -q --tb=short`

---

## P2 — `$0` AI Engine (Gemini Free Tier + Groq Fallback)

### [x] `P2.1` Create Hardened `$0` LLM Client (`app/services/ai_client.py`)
- **Status:** Done earlier as `app/services/llm.py` (Gemini then Groq, backup models added 2026-12-21).
- **Why (Capability):** `PRD.md` specifies Gemini `2.5-flash-lite` + Groq fallback, but no AI client exists yet.
- **Files:** `app/core/config.py`, `.env.example`, new `app/services/ai_client.py`, new `tests/test_ai_client.py`
- **Steps:**
  1. Add `GEMINI_API_KEY: SecretStr = SecretStr("")` and `GROQ_API_KEY: SecretStr = SecretStr("")` to `Settings` in `app/core/config.py` AND in `.env.example` (in exact field order — tested by `test_security.py`!).
  2. Create `app/services/ai_client.py` with `async def generate_structured_json(prompt: str, schema: type[BaseModel]) -> BaseModel | None`:
     - Calls Gemini `gemini-2.5-flash-lite` (`timeout=12s`, `allow_redirects=False`).
     - On `429` or `5xx` or timeout, automatically falls back to Groq (`llama-3.1-8b-instant`).
     - Validates response with Pydantic (`schema.model_validate_json(...)`).
     - Never logs API keys or raw prompts containing user PII.
  3. Write offline mocked tests in `tests/test_ai_client.py` for Gemini success, Gemini 429 -> Groq fallback, and both-missing graceful `None`.
- **Verify:** `.\.venv\Scripts\python.exe -B -m pytest tests/test_ai_client.py tests/test_security.py -q --tb=short`

### [x] `P2.2` On-Demand AI Gap Auditor & Signal-Grounded Pitch Generator
- **Status:** Done earlier: research and regenerate write grounded pitches, cached in `enrichment_json`.
- **Why (Conversion):** Upgrade `POST /leads/{id}/research` and `POST /leads/{id}/outreach` to optionally enrich `company_summary`, `detected_gaps`, and `<55`-word plain-text pitches using `ai_client.py`, cached in SQLite (`ai_audit_json`) so re-opening costs `0` tokens.
- **Files:** `app/db/models.py`, `alembic/versions/` (migration), `app/api/leads.py`, `app/api/agency.py`, `tests/test_agency_outreach.py`
- **Steps:**
  1. Add `ai_audit_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)` to `Lead`.
  2. In `research_lead`, if `GEMINI_API_KEY` or `GROQ_API_KEY` is configured and `lead.ai_audit_json` is `None`, run `generate_structured_json` grounded strictly in scraped homepage text + `RadarConfig.offer` and cache in `lead.ai_audit_json`.
  3. In outreach draft generation, use `ai_audit_json` if present (else deterministic signal template).
- **Verify:** `.\.venv\Scripts\python.exe -B -m pytest tests/test_agency_outreach.py tests/test_enrichment.py -q --tb=short`

### [x] `P2.3` Smart ICP-to-Query Expander on `PUT /leads/radar`
- **Status:** Done 2026-12-21 (`346ea78`): `app/services/icp.py`, `RadarConfig.expanded_keywords`.
- **Why (Discovery):** Searching literal `"India"` or `"B2B SaaS"` misses 90% of buyers. One cached LLM call when `RadarConfig` is saved generates 3–5 source-specific keywords stored in `RadarConfig.expanded_keywords`.
- **Files:** `app/db/models.py`, `app/services/radar.py`, `app/api/leads.py`, `tests/test_radar_scoring.py`
- **Steps:**
  1. Add `expanded_keywords: Mapped[list[str]] = mapped_column(JSON, default=list)` to `RadarConfig` and validate each generated keyword against `SAFE_KEYWORD_RE`.
  2. Use `expanded_keywords` in `build_radar_search_keywords()` when present.
- **Verify:** `.\.venv\Scripts\python.exe -B -m pytest tests/test_radar_scoring.py -q --tb=short`

---

## P3 — Conversion Analytics, Team Workflow & UI Polish

### [x] `P3.1` Cursor/Server Pagination & Real Quota Tracking in `frontend/app.js`
- **Status:** Done 2026-12-21 (`dac7211`): server filters on `GET /leads/`, `GET /leads/usage`; the made-up 250 cap is gone. The UI still filters the loaded page itself (fine below 500 leads).
- **Why (Scale):** `frontend/app.js` currently fetches `GET /leads/?limit=500` in one call and shows `state.leads.length / 250` as quota.
- **Files:** `app/api/leads.py`, `app/api/agency.py`, `frontend/app.js`
- **Steps:**
  1. Add server-side `status`, `source`, `min_score`, and `q` query filters to `GET /leads/`.
  2. Add monotonic `total_leads_discovered` counter to `GET /agency/stats` (from `ScanRun.saved_count` sum) so deleting/archiving leads does not fake-reset quota.
  3. Wire `frontend/app.js` queue filters and quota bar to the server endpoints.
- **Verify:** `.\.venv\Scripts\python.exe -B -m pytest tests/test_agency_runs.py tests/test_smoke.py -q --tb=short`

### [x] `P3.2` Conversion Analytics (`Reply Rate` & `Booked Rate` by Source)
- **Status:** Done 2026-12-21 (`2dc7264`): `GET /outreach/conversion`, by source and by channel, on Stats.
- **Why (ROI):** Agencies need to see which source (`VC Funding`, `Show HN`, `YouTube`, `GitHub`, etc.) produces positive replies and booked calls, with explicit denominators.
- **Files:** `app/api/agency.py`, `frontend/app.js`, `tests/test_agency_outreach.py`
- **Steps:**
  1. Extend `GET /agency/stats` with `source_conversion: list[{source, total_leads, sent_count, positive_replies, booked_count, positive_reply_rate, booked_rate}]`.
  2. Render the source-conversion table and 3-member leaderboard in the `Analytics` view of `frontend/app.js`.
- **Verify:** `.\.venv\Scripts\python.exe -B -m pytest tests/test_agency_outreach.py -q --tb=short`

### [x] `P3.3` High-Value Lead Webhook Alerts (Discord / Slack) (`S26` / `3.2`)
- **Status:** Done 2026-12-21 (`7fde4cd`): `app/services/alerts.py`, `ALERT_WEBHOOK_URL`, `ALERT_MIN_SCORE`.
- **Why (Speed to Lead):** Notify the 3-person agency channel immediately when a lead scores `>= 80` (or `4+/5`).
- **Files:** `app/core/config.py`, `.env.example`, new `app/services/alerts.py`, `app/services/leads.py`, `tests/test_security.py`
- **Steps:**
  1. Add `ALERT_WEBHOOK_URL: SecretStr = SecretStr("")` validated to `https://discord.com/api/webhooks/...` or `https://hooks.slack.com/services/...` (`is_public_https_url` + allow-listed host).
  2. Send minimal JSON payload (title, source, score, link — zero secrets) with `5s` timeout; catch and log errors by type only so alerts never break `save_new_leads`.
- **Verify:** `.\.venv\Scripts\python.exe -B -m pytest tests/test_security.py tests/test_sync.py -q --tb=short`

---

## P4 — Production & Multi-Tenant SaaS Readiness (Phase 2)

### [x] `P4.1` Structured Observability, Graceful Pool Shutdown (`Q19`), and Threat Model (`S30`)
- **Status:** Done 2026-12-21 (`6294e74`, `c3830e3`): CancelledError logged once; `.github/workflows/test.yml` runs the suite on every push (green). Engine disposal was already in place. Not done: the written threat model (S30).
- **Files:** `app/main.py`, `app/services/automation.py`, `PRD.md`
- **Steps:**
  1. Call `await engine.dispose()` on lifespan shutdown in `app/main.py`.
  2. Catch `asyncio.CancelledError` in `auto_sync_github_gigs()`, log one clean line, and re-raise.
  3. Add offline CI workflow (`.github/workflows/test.yml`, `S29`) running `pytest -X dev -W error`.

### [~] `P4.2` Multi-Tenant Workspace Isolation (`workspace_id` + Postgres/Supabase RLS)
- **Status:** Deferred on purpose (2026-12-21). It only makes sense with sign-in and more than one customer, and touches every query. Decide when LeadSense is sold to other agencies.
- **Files:** `app/db/models.py`, `app/core/auth.py`, `alembic/versions/`
- **Steps:**
  1. Add `workspace_id` foreign key to `Lead`, `RadarConfig`, `TeamMember`, `OutreachLog`, `ScanRun`.
  2. Enforce `workspace_id` scoping in every SQLAlchemy query and validate Supabase JWTs in `app/core/auth.py`.
