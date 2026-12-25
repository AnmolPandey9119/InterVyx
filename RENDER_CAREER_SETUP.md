# Intervyx career feeds — one-time deployment and automatic refresh

## 1. Commit the cumulative release

Extract the ZIP directly into your existing InterVyx-main project folder. Include the hidden .github folder. Commit and push to the production branch linked to Render and Vercel. Verify the latest deployment. Your existing backend URL, admin slug, API keys, payment and database settings remain unchanged.

## 2. Render — existing backend, no additional service

Open https://dashboard.render.com/ → existing intervyx-backend service → Environment.

**Required:** keep the existing durable PostgreSQL DATABASE_URL. No new database if already using Neon or Render Postgres. Do not point production to local SQLite. The backend creates two small career tables automatically; if DB permissions prevent creation, the feed remains safely unavailable and no API requests are sent. Fix DB permissions and let the retry occur.

**Jobicy (free public API):**

| Name | Value |
|---|---|
| JOBICY_ENABLED | true |
| JOBICY_DAILY_BUDGET | 32 (optional default; only lower if necessary) |

No Jobicy API key, subscription, credit card or new provider environment variable is needed beyond the optional controls. This always uses the public source link rather than paid direct ATS URLs.

**Jooble (India, free tier subject to approval):**

1. Register at https://in.jooble.org/api/about using the Intervyx website and accurately explain use: login-based, paid college placement preparation product; scheduled generic search and shared snapshot caching for up to 24 hours of display (erased on next awake refresh if stale), source attribution and source apply links. Ask the provider to confirm those permissions and the applicable limit in writing. No key = no Jooble provider calls.
2. Once approved, add:

| Name | Value |
|---|---|
| JOOBLE_API_KEY | Your actual India-specific API key |
| JOOBLE_USE_APPROVED | true only after institutional/commercial use confirmed |
| JOOBLE_CACHE_APPROVED | true only after shared scheduled retrieval and cache/storage terms confirmed |
| JOOBLE_DAILY_BUDGET | 60 (optional; actual published free limit is 100/day) |

If either approval is absent, set its flag to false and keep Jooble disabled; Jobicy still works. Do not expose the actual key in frontend code, Vercel, GitHub source or logs. Do not use this key elsewhere.

**Optional but recommended for idle/sleeping backend:**

Generate a strong independent secret locally, for example:

    python -c "import secrets; print(secrets.token_urlsafe(48))"

Copy the generated value securely. Add CAREER_REFRESH_TOKEN to Render Environment Variables. The protected endpoint is disabled when the token is missing or shorter than 32 characters. Do not reuse an actual student JWT secret, admin password or provider key.

Remove unused old ADZUNA_APP_ID, ADZUNA_APP_KEY and ADZUNA_LICENSED_FEED from Render if present; the new code does not read them. Keep every other existing environment variable, especially DATABASE_URL, SECRET_KEY, FRONTEND_URL and AI/payment credentials.

Choose **Save, rebuild, and deploy**. Check the deployment log for career refresh issues (safe logs report provider name/status only, never keys). Feed initialization is non-blocking to avoid delaying normal student functionality.

## 3. GitHub Actions — automatic refresh even during idle periods

While Render is awake, the backend checks whether a refresh is due every three minutes. Free Render web instances sleep after 15 minutes without traffic. A real refresh workflow is included so data work can run while no student is using the app.

In the GitHub repository, Settings → Secrets and variables → Actions:

- **Variables** tab: create CAREER_BACKEND_URL, set it to your existing HTTPS Render backend base URL, e.g. https://your-service.onrender.com (no trailing API path).
- **Secrets** tab: create repository secret CAREER_REFRESH_TOKEN, set the **same** random token configured on Render.
- Confirm Actions are enabled and the workflow file is on the default branch. The workflow .github/workflows/career-refresh.yml makes a substantive protected POST to the backend four times daily (00:17, 06:17, 12:17, and 18:17 UTC = 05:47, 11:47, 17:47, 23:47 IST).
- In Actions, select **Refresh Intervyx career catalogue**, then Run workflow once to verify setup. This is a one-time optional smoke test. Scheduled runs continue automatically; every request obeys the same DB due-time, lease and request caps independently of the scheduler.
- The action output shows source statuses, UTC-day counts and daily budgets only. not_due is normal if the service's background refresh recently started or completed. If the server was asleep, wait a few minutes for cold start and the actual refresh. Retry only after inspecting the logs; duplicate schedules do not increase the number of sweeps.

GitHub Actions schedules are best-effort, must be on the default branch, can be delayed/dropped, and may be disabled after 60 days of inactivity in a public repository. Check your GitHub plan's included hosted-runner minutes. Render free instances may sleep or be unavailable. For a production SLA (always-on refresh without relying on free schedulers), an always-on Render service or a true managed cron can be used, with potential hosting fees. This workflow is not a keep-alive mechanism.

## 4. Vercel

No Jooble/Jobicy keys or scheduler secret on Vercel. Do not change your existing BACKEND_URL and ADMIN_SLUG. Ensure the production deployment built the newest Git commit. After sign-in, navigate to Recent Jobs and inspect the source-sync timestamps. The page auto-loads the suggested role and refreshes its displayed local catalogue every three minutes while visible; student queries never consume provider calls.

## 5. Deployment verification (before GNC rollout)

- Existing app health: GET /api/health continues to work.
- First refresh: once deployed, look for Jobicy sync; if Jooble is approved and configured, both sources should become active. Check at least one relevant Indian fresher listing and one eligible remote listing; verify source links and dates.
- Auth: anonymous /api/career/jobs must be denied; unauthorized POST /api/career/refresh must return 403 (or 404 when disabled). Never publish the refresh secret.
- Refresh: run the workflow twice close together, confirm the second operation reports not_due / disabled and does not increase provider counts. Multiple learners searching should not change the scheduled provider counts. Verify midnight UTC rollover using the mocked tests, not by consuming real quota.
- Redeploy: verify counters are preserved using the same PostgreSQL DB. Do not drop the feed tables, reuse the API key in other applications, or point multiple deployments at independent quota databases.
- Error states: if provider rejects/free quota is exhausted or service is temporarily unavailable, the previous successful snapshot is eligible for display for up to 24 h only; otherwise official portal links remain. The server backs off and does not immediately retry.
- Complete an interview, inspect the personalised learning plan immediately and again in My Reports. Confirm mobile, dark mode, data privacy and GNC permissions.

## 6. Quota summary and assumptions

Jooble typically uses up to 40 calls/day (10 searches × 4 scheduled sweeps). The persistent hard maximum is 60 UTC-day calls, below the provider's 100/day free limit. Jobicy uses at most five calls per sweep and the hard self-imposed ceiling is 32/day. The code deliberately uses no paid Jobicy direct-application links. The limits apply to requests made by this deployment with a persistent shared quota database, not external use of the key or future provider policy changes. No guarantee of zero HTTP 429 responses is possible.

Student searches are local and do not increase those numbers, regardless of cohort size. Catalogue coverage is bounded: one Jooble page per preset India search, bounded Jobicy pagination for fresher and remote roles. For unsupported searches, use the existing official career portals rather than calling a provider on demand.

Sources: official Jooble documentation (https://help.jooble.org/en/support/solutions/articles/60001448238-rest-api-documentation), Jooble India registration (https://in.jooble.org/api/about), Jobicy API (https://jobicy.com/jobs-rss-feed), Render free services (https://render.com/docs/free), GitHub scheduling (https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule).
