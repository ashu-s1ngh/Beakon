# Beakon — Product & Engineering Requirements Document (PRD)

**Status:** Active Blueprint (v3)  
**Target Team:** 3-Person Creative & AI Dev Agency (Client Zero) → External B2B SaaS  
**Budget Constraint:** `$0/month` infrastructure & AI free tiers in Phase 1  
**Top Priority:** Security-first, modular, offline-testable engineering

---

## 1. Executive Summary

Beakon is a signal-based B2B lead generation, scoring, contact research, and outreach engine. It discovers buying-intent signals from public sources (GitHub Issues, Show HN, Product Hunt, VC Funding RSS, Reddit, YouTube upload-gap RSS, Greenhouse job boards, and custom RSS feeds), scores them against an agency's Ideal Customer Profile (ICP), performs on-demand SSRF-safe website research and email/MX verification, and tracks outreach sequences and conversions across a 3-person agency team.

---

## 2. Current Implemented Baseline

### Backend (`app/`)
- **Core & Security (`app/core/`):**
  - `config.py`: `Settings` (`pydantic-settings`, `hide_input_in_errors=True`, bounded limits, `SecretStr` tokens).
  - `security_headers.py`: `SecurityHeadersMiddleware` (`nosniff`, `DENY`, `frame-ancestors 'none'`, `no-referrer`, `no-store`; `asset_cache.py` lets a browser keep the dashboard's own files, which hold no lead).
  - `host_check.py`: `HostCheckMiddleware` (exact `ALLOWED_HOSTS`, `400` + `Connection: close`).
  - `body_limit.py`: `BodyLimitMiddleware` (`413` size cap, `408` slow-body timeout).
  - `uncaught_errors.py`: `UncaughtErrorMiddleware` (fixed JSON `500` without leaking tracebacks).
  - `url_security.py`: `is_public_https_url()` (blocks `localhost`, loopback, private/link-local/reserved IPs, credentials, non-HTTPS).
  - `auth.py`: `AUTH_REQUIRED` + `API_KEY` (`X-API-Key` / `Bearer`) + `require_write_access`.
- **Database (`app/db/`):**
  - Async SQLAlchemy 2.x + SQLite (`UTCDateTime` TypeDecorator, `render_as_batch=True` Alembic migrations).
  - Models: `Lead`, `TeamMember`, `OutreachLog`, `ScanRun`, `RadarConfig`.
- **API Routes (`app/api/`):**
  - `leads.py`: `GET /leads/`, `POST /leads/`, `PATCH /leads/{id}`, `DELETE /leads/{id}`, `POST /leads/sync`, `GET /leads/radar`, `PUT /leads/radar`, `GET /leads/sources`, `GET /leads/export` (safe CSV), `GET /leads/{id}/similar`, `POST /leads/{id}/research`.
  - `agency.py`: Team members, outreach sequence CRUD, scan runs, and agency stats.
- **Services (`app/services/`):**
  - `providers/`: `github`, `show_hn`, `product_hunt`, `vc_funding`, `reddit`, `youtube`, `greenhouse`, `rss`.
  - `scorer.py` & `radar.py`: `ProgressionEngine` (0–5 comfort score) + `calculate_radar_score` (0–100 weighted ICP score + rationale).
  - `enrichment.py`: Aggregator URL resolver (HN Firebase API, GitHub repo API, HTML link extractor), email extractor (`mailto:`, Cloudflare `data-cfemail`, `[at]/[dot]`), prefix ranking, landing-page video-gap check, and DNS-over-HTTPS MX verification (`dns.google`).
  - `automation.py`: APScheduler background sync using `RadarConfig`.

### Frontend (`frontend/`)
- `index.html` + `app.js`: 6-view workspace (`Signal radar`, `Lead queue`, `Lead dossier`, `Outreach`, `Analytics`, `Plans & billing`) with command palette (`Ctrl/Cmd+K`), live `/leads/radar` sync, and on-demand `/leads/{id}/research`.

---

## 3. Security & Engineering Non-Negotiables

Every change in this codebase MUST uphold these standards:

1. **Zero-Trust Perimeter:**
   - Never weaken `SecurityHeadersMiddleware`, `HostCheckMiddleware`, `BodyLimitMiddleware`, `UncaughtErrorMiddleware`, or `reject_foreign_origin_writes`.
   - Never load third-party runtime JS CDNs (compile CSS/JS locally so strict CSP `script-src 'self'` can be enforced).
2. **SSRF & Outbound Network Safety:**
   - Every dynamic URL fetch (prospect websites, redirects, RSS feeds, career pages) MUST validate **every hop** with `is_public_https_url()`, enforce `follow_redirects=False` (or manual hop-by-hop validation), use `<= 10s` timeout, and cap response bodies (`<= 1 MB`).
   - XML parsing MUST reject `<!DOCTYPE` and `<!ENTITY` declarations (XXE prevention).
3. **Secret & Error Hygiene:**
   - All API keys/tokens MUST use `SecretStr`, never appear in logs, error responses, or `repr()`.
   - Never log raw SQLAlchemy exception text or raw external payloads.
4. **Modularity & Clean Architecture:**
   - Keep route handlers thin (`app/api/`): validate input via Pydantic `ConfigDict(extra="forbid")`, delegate business logic to `app/services/`, and persist via SQLAlchemy `AsyncSession`.
   - Never duplicate HTTP fetch, URL validation, or scoring logic across modules; extract shared helpers.
5. **Offline-First Testing:**
   - Every new feature, bug fix, and security control MUST ship with offline `pytest` tests (`tests/network_guard.py` blocks real sockets/DNS).

---

## 4. `$0` AI & Intelligence Architecture

AI is used **selectively on demand** (never during bulk `/leads/sync`) to maximize reply rates while staying at `$0/month`:

1. **Provider Stack:**
   - **Primary:** Google Gemini (`gemini-2.5-flash-lite` via Google AI Studio Free Tier).
   - **Fallback:** Groq Free Tier (`llama-3.1-8b-instant` / `llama-3.3-70b-versatile`) on `429` or timeout.
   - **Circuit Breaker & Caching:** Cache AI outputs (`ai_audit_json`, `OutreachLog`) in SQLite so re-opening a lead costs `0` tokens.
2. **Core AI Capabilities:**
   - **ICP-to-Query Expander:** Cached LLM call when `RadarConfig` is saved to generate 3–5 source-specific search queries and positive/negative keywords.
   - **On-Demand Lead Gap Auditor:** Structured JSON audit (`company_summary`, `detected_gaps`, `recommended_angle`) grounded strictly in scraped homepage text and `RadarConfig.offer`.
   - **Signal-Grounded Pitch Humanizer:** `<55`-word plain-text email (lowercase subject, zero AI clichés, 1 specific scraped observation) + 1–2 sentence DM.
   - **Reply Classifier:** Categorizes logged replies (`positive_reply`, `objection`, `not_interested`, `unsubscribe`) to compute true **Positive Reply Rate**.

---

## 5. Core Workflows & Roadmap

1. **Lead Extraction:** Multi-source polling (`github`, `show_hn`, `product_hunt`, `vc_funding`, `reddit`, `youtube`, `greenhouse`, `rss`) with per-source cooldowns, `ScanRun` audit logging, and title/tag keyword extraction at ingestion.
2. **Scoring:** Transparent `0–100` Radar score combining Gap/Intent, Recency, ICP Fit, and Contactability (`mx_verified`), plus `0–5` `comfort_score` across Creative + AI Dev skills.
3. **Contact Extraction & Research:** On-demand `POST /leads/{id}/research` resolving aggregator URLs to startup homepages, persisting `website_url`, extracting `mailto:` / `cfemail` / obfuscated emails, verifying MX records (with `dnspython` fallback), and detecting landing-page conversion gaps.
4. **Outreach & Analytics:** 4-step sequence tracking (`draft` → `sent` → `replied` / `positive_reply` / `booked`), per-member daily send caps (`25/day`), and source-level conversion analytics.
5. **Multi-Tenant SaaS Readiness (Phase 2):** Workspace isolation (`workspace_id` + Postgres/Supabase RLS), Supabase JWT verification, and monotonic usage metering.
