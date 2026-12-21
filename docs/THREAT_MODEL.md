# LeadSense threat model

Written 2026-12-21 (TODO P4.1, S30). It covers the single-owner app running on Render. Revisit it before adding sign-in for more than one person (P4.2).

## What is worth protecting

| Asset | Where it lives | Harm if lost |
|---|---|---|
| The owner's Gmail sending right | `GMAIL_REFRESH_TOKEN` on Render | Mail sent as the owner; the domain's reputation burned |
| The dashboard key | `API_WRITE_KEY` on Render, the owner's browser `localStorage` | Full control of leads, drafts and sends |
| Lead and outreach data | Postgres on Render | Contact details of founders exposed; pitches read |
| AI and email provider keys | Render environment | Bills or quota run up |
| The owner's sender reputation | Gmail, recipients' spam filters | Future email lands in spam |

## Who might attack, and how

| Threat | Defence in the code | Test that pins it |
|---|---|---|
| Anyone on the internet calls the API | Every data route needs the key (`app/core/auth.py`, checked with `hmac.compare_digest`); `/docs` is off in production; CORS allows only the configured origins | `tests/test_security.py` |
| A hostile web page or scraped text injects script into the dashboard | Strict CSP with no inline script or style; every API value through `escapeHtml`, every link through `safeUrl` | `tests/test_dashboard.py` |
| Scraped lead text steers the AI (prompt injection) | Pitches are cleaned by `tidy_pitch`; nothing is sent without the owner pressing Send; links must be http(s) | `tests/test_agency_outreach.py` |
| Header injection through a subject or address | CRLF refused; addresses must match `SENDABLE_EMAIL_RE` | `tests/test_outreach_tracking.py` |
| The app is turned into a spam cannon (stolen key or bug) | Daily cap counts every provider; 30-day per-domain dedupe; follow-ups wait 3 days; opt-out list checked before each send | `tests/test_outreach_tracking.py`, `tests/test_gmail_sending.py` |
| Server-side request forgery from enrichment fetches | Response size caps, no redirects to other hosts, domain checks, strict hostname before DNS lookups | `tests/test_enrichment.py` |
| A leaked secret in Git | `.env` is gitignored; a scanner test reads the worktree for key shapes | `tests/test_security.py` |
| A malicious package | Pinned `requirements.txt`; an import allow-list for `app/` | `tests/test_security.py` |
| Webhook alerts leak data | Only Discord or Slack webhook URLs accepted; no contact details sent; no redirects followed | `tests/test_alerts.py` |

## Known gaps, accepted for now

- **One shared key, no accounts.** Anyone holding it is the owner. Fine for one person; P4.2 must replace it before a second customer.
- **The key sits in browser `localStorage`.** A script running on the dashboard origin could read it. The strict CSP is what stands between them.
- **The Gmail token is a long-lived secret on Render.** Its scope is `gmail.send` only, so it can't read mail, but it can send. It expires every 7 days while the Google app is in Testing.
- **No rate limit on failed key attempts** beyond Render's own. The key is long and random, so guessing isn't practical.
- **Render and Google are trusted.** Anyone with the owner's Render or Google account has everything.

## If something leaks

1. Dashboard key: set a new `API_WRITE_KEY` on Render, then paste it in the dashboard.
2. Gmail token: remove LeadSense at myaccount.google.com, Security, Third-party access, then run `docs/tools/gmail_auth.py` again.
3. Provider keys: revoke them in the Gemini, Groq or Resend console and set new ones on Render.
4. Webhook: delete it in Discord or Slack and set a new `ALERT_WEBHOOK_URL`.
