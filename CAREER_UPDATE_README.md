# Intervyx — cumulative career update: Jooble + Jobicy
**Release:** 25 December 2026

This archive contains all newly added and changed files from the original supplied InterVyx-main project (revision shown in the source ZIP: ea748a99cf86b09113896a998962675340af5572), including the previous post-interview learning-plan update. It supersedes the earlier Adzuna-based archive.

## What is included

- Personalised post-interview learning plan: the immediate result and historical reports suggest study resources, targeted exercises and retakes based on the existing assessed areas to improve. No additional AI calls or database changes for the learning plan.
- Recent Jobs: automatically populated shared catalogue, with suggested role from the latest completed private-sector interview (or specific report), optional Indian city, source, type, relevance and recency filters. The page loads automatically and refreshes its **cached** results every three minutes when visible. Students never directly trigger external API searches.
- Jooble India: 10 preset, non-personal search queries per scheduled sweep for graduate/fresher/intern roles. Jooble provides **last updated**, not necessarily original posting date. Its source link is retained. API and cache use stay disabled until the provider's required permission has been confirmed.
- Jobicy: public remote-job API, no account/key/wallet; entry-level, junior and internships through bounded pagination. Only listings with positive India/APAC/Asia-Pacific/worldwide eligibility are included, and candidates must still check employer-specific requirements. Jobicy public original source page links are retained; paid direct ATS URLs are not requested. Recent listings cover at most seven days and can have a publication delay.
- Shared PostgreSQL feed snapshots, cross-process refresh leases and atomic UTC-day request reservations. Previous snapshot is retained on a failed refresh for at most 24 hours of display, then hidden and erased on the next awake refresh operation. The full snapshot is replaced on successful sweep; missing jobs are removed from the catalogue but not declared closed.
- Optional GitHub Actions workflow requests an actual due refresh four times daily, allowing a sleeping Render free web service to wake for scheduled data work without a keep-alive ping or paid cron worker. See [RENDER_CAREER_SETUP.md](RENDER_CAREER_SETUP.md).

## Apply files

1. Back up or commit your current repository. Extract this ZIP **directly into its root**, for example InterVyx-main/, and allow replacement of the listed files. Do not create a second nested project. The archive preserves css/, js/, intervyx-backend/, tests/ and .github/workflows/.
2. Keep your current live .env and existing Render/Vercel variables. .env.example is a reference, not a production secrets file.
3. Keep the existing persistent PostgreSQL DATABASE_URL (your Neon/Render PostgreSQL, whichever your service currently uses). The new feed service automatically adds two isolated tables career_feed_state and career_feed_quota via CREATE TABLE IF NOT EXISTS. It does not alter existing student tables. The PostgreSQL role needs permission to create these tables and later read/write them. No manual migration or new Python dependency is required. If you only use SQLite on Render, configure durable PostgreSQL before enabling the catalogue; ephemeral local files cannot enforce restart-safe limits.
4. Review the changes; commit and push to the connected production/default branch. Render and Vercel may auto-deploy; verify both show the latest commit. Follow the setup guide for Jooble and scheduling.
5. Complete deployment smoke tests below before onboarding GNC students.

## Quota safety

| Source | Schedule | Max calls per sweep | Typical max 4 sweeps/day | Hard daily ceiling (UTC) |
|---|---|---:|---:|---:|
| Jooble India | ~6 h | 10 | 40 | 60 (official free allowance 100) |
| Jobicy public | ~6 h | 5 | 20 | 32 (self-imposed; no paid endpoint) |

The refresh interval is 5h55m to tolerate scheduler jitter. Day boundary and scheduler jitter can produce a fifth sweep, but the daily cap is enforced regardless. Actual Jobicy calls may be fewer if pagination ends. User searches, auto-refresh polls, repeat requests and empty matches do **not** spend provider quota. All outbound attempts, including timeouts/errors, reserve a committed counter before issuing HTTP. Multiple instances share the database, and a timed lease plus due-time predicate blocks overlapping sweeps. Outgoing pacing is at least two seconds per provider within a sweep. Jooble stops on HTTP 429 and waits until at least the next UTC day; Jobicy backs off and honours Retry-After. No immediate provider retries. The backend fails closed if durable quota storage fails. A source is skipped for the remainder of the UTC day if its remaining budget cannot fund the full bounded sweep.

Caps can only be lowered via JOOBLE_DAILY_BUDGET and JOBICY_DAILY_BUDGET (0 pauses requests; values below max-sweep size may prevent refresh). They cannot be raised above 60 or 32 by environment variables. These are local safety ceilings, not provider-guaranteed limits. Use a dedicated Indian Jooble key for this one Intervyx feed and do not use the same key in other apps/scripts. No software can guarantee that a provider never returns 429, changes its rules, or counts external activity; the guard limits **this deployment's** requests in normal operation, assuming the database persists, shares one quota ledger, and no other software bypasses it. Do not delete budget tables or switch to an empty database mid-day; if recovering from a lost DB, wait until the next UTC quota reset before restarting fetches.

## Privacy, attribution and scope

- Jooble: obtain confirmation that the free India key permits use in the login-based paid GNC programme **and** scheduled retrieval, 24-hour snapshot display/cache and attributed listing display; disclosed storage may persist until the sleeping backend next wakes. If permission is denied or requires different terms, leave Jooble disabled. Do not set approval flags just because a key was issued.
- Jobicy: public API permits normal commercial integrations, retaining source attribution and Jobicy listing links. No Bearer key or wallet is used. Follow current fair-use guidance; no paid ATS links.
- Neither provider receives student names, emails, IDs, resumes, answers, scores, or typed job searches. Only preset generic queries, location categories and pagination are sent. Student searches run inside Intervyx.
- Cached matches are not exhaustive job-market results or placement guarantees. Jobs may close before the next refresh; verify the source page and eligibility.
- Existing data-policy follow-up: reconcile GNC portal actual report visibility with the privacy policy; the prior code and deck described student Q&A access while the policy indicated summary-only access. Verify AI vendor paid no-training terms and update notices/data agreement before onboarding. These changes do not resolve pre-existing privacy issues or constitute legal approval.

## Cumulative files

| Add/replace relative to original supplied project | Path |
|---|---|
| Add | .github/workflows/career-refresh.yml |
| Add | CAREER_UPDATE_README.md |
| Add | RENDER_CAREER_SETUP.md |
| Add | jobs.html |
| Add | css/career.css |
| Add | js/jobs.js |
| Add | js/learning-plan.js |
| Add | intervyx-backend/models/job_market.py |
| Add | intervyx-backend/models/job_feed_store.py |
| Add | intervyx-backend/models/job_feed.py |
| Add | intervyx-backend/routes/career.py |
| Add | intervyx-backend/tests/test_job_market_unit.py |
| Add | intervyx-backend/tests/test_job_feed_unit.py |
| Add | tests/learning-plan.test.js |
| Add | tests/jobs-ui.test.js |
| Replace | intervyx-backend/main.py |
| Replace | intervyx-backend/.env.example |
| Replace | js/sidebar.js |
| Replace | history.html |
| Replace | js/history.js |
| Replace | interview.html |
| Replace | js/interview/conversation.js |
| Replace | privacy.html |
| Replace | terms.html |

If earlier career files exist, overwrite them with this cumulative release. No unrelated project files are included.

## Tests

From the repo root:

    node tests/learning-plan.test.js
    node tests/jobs-ui.test.js
    node --check js/jobs.js
    node --check js/history.js
    node --check js/interview/conversation.js
    cd intervyx-backend
    python -m unittest discover -s tests -p 'test_job_*unit.py' -v
    python -m py_compile main.py routes/career.py models/job_market.py models/job_feed_store.py models/job_feed.py

The mocked provider, persistent SQL/SQLite concurrency and quota tests, frontend/controller smoke tests and syntax checks were run locally. They do not make actual provider calls. Full PostgreSQL/SQLAlchemy/FastAPI deployment and real browser/live-key smoke tests were not performed in this workspace (production dependencies/database and API credentials were not available). Run those tests in a staging environment before student rollout.

## Official references (checked 25 December 2026)

- Jooble India registration: https://in.jooble.org/api/about
- Jooble official request limits & schema: https://help.jooble.org/en/support/solutions/articles/60001448238-rest-api-documentation
- Jobicy public API, commercial-use permission, linking and fair use: https://jobicy.com/jobs-rss-feed
- Render free service sleep behaviour: https://render.com/docs/free
- GitHub Actions schedules: https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule
