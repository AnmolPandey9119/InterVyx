"""Scheduled cross-provider career feed. A student's search is cache-only.

No external provider request can occur until the shared database reserves it.
The durable DB is the source of truth for due time, lease and UTC-day quota.
"""
import asyncio
from datetime import datetime, timezone
import logging
import os
import re
import threading
import time

import httpx

from models.job_feed_store import AdmissionDenied, FeedStore, next_midnight, utc_day
from models.job_market import (
    ProviderError, fetch_jooble, fetch_jobicy, plain, timestamp, unique,
)

log = logging.getLogger(__name__)
INTERVAL_SECONDS = 6*3600 - 5*60  # about 6h, allows scheduler timestamp jitter
MAX_SNAPSHOT_AGE = 24*3600
# These are ceilings, not provider-advertised limits. Never increase via env.
HARD_CAPS = {"Jooble": 60, "Jobicy": 32}
JOOBLE_QUERIES = (
    "software developer fresher", "data analyst fresher",
    "graduate trainee", "engineering fresher", "finance accountant fresher",
    "marketing sales fresher", "human resources fresher",
    "operations logistics fresher", "customer support fresher", "internship",
)
# Query APAC explicitly; broader searches are locally filtered for India/APAC/
# anywhere eligibility. No unknown location slug is invented.
JOBICY_QUERIES = (
    ({"geo": "apac", "level": "entry-level,junior"}, 2),
    ({"level": "entry-level,junior"}, 2),
    ({"type": "internship"}, 1),
)
SOURCE_LIST = ("Jooble", "Jobicy")

def true(name, default=False):
    return os.getenv(name, str(default)).strip().lower() == "true"

def enabled_sources():
    return {
        "Jooble": bool(os.getenv("JOOBLE_API_KEY", "").strip()) and
                  true("JOOBLE_USE_APPROVED") and true("JOOBLE_CACHE_APPROVED"),
        "Jobicy": true("JOBICY_ENABLED", True),
    }

def cap_for(provider):
    ceiling = HARD_CAPS[provider]
    key = provider.upper() + "_DAILY_BUDGET"
    try:
        value = int(os.getenv(key, str(ceiling)))
    except (ValueError, TypeError):
        value = ceiling
    # Lower caps allowed (0 = pause calls); never raise shipped ceiling.
    return max(0, min(ceiling, value))

def iso_epoch(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat() if value else None

def words(text):
    return set(re.findall(r"[a-z0-9+#.]+", str(text or "").lower()))

STOP = {"a", "an", "the", "and", "or", "for", "of", "in", "at", "job", "jobs", "role", "position", "fresher", "entry", "level", "junior"}
ALIASES = {
    "developer": {"developer", "engineer", "programmer"},
    "engineer": {"engineer", "developer", "programmer"},
    "software": {"software", "programming", "developer"},
    "analyst": {"analyst", "analytics", "analysis"},
    "data": {"data", "analytics"},
    "hr": {"hr", "human", "recruitment", "talent"},
    "finance": {"finance", "financial", "accounts", "accounting"},
    "accountant": {"accountant", "accounting", "accounts"},
    "marketing": {"marketing", "digital", "brand"},
    "sales": {"sales", "business", "selling"},
    "frontend": {"frontend", "front-end", "javascript", "react"},
    "backend": {"backend", "back-end", "python", "api"},
}

def matches_category(job, category):
    if category == "any":
        return True
    # Do not call a job full-time or entry-level solely based on a search lane.
    typ = str(job.get("contract_time", "")).lower().replace("_", " ").replace("-", " ")
    level = str(job.get("level", "")).lower()
    title = str(job.get("title", "")).lower()
    if category == "internship":
        return bool(re.search(r"\b(intern|internship|internships|trainee intern)\b", title+" "+typ))
    if category == "fresher":
        return bool(re.search(r"\b(freshers?|graduate trainee|entry[ -]?level|junior|trainee)\b", title+" "+level))
    if category == "full_time":
        return "full time" in typ
    return False

def role_score(job, role):
    raw = words(role)
    query = raw - STOP
    if not raw:
        return 1
    if not query:
        return 1 if matches_category(job, "fresher") or matches_category(job, "internship") else 0
    title = words(job.get("title"))
    other = words(job.get("search_text")) | words(job.get("company"))
    score = 0
    matched = 0
    for term in query:
        variants = ALIASES.get(term, {term})
        if title & variants:
            score += 5; matched += 1
        elif other & variants:
            score += 1; matched += 1
    # Generic partially matching snippets shouldn't swamp role matches.
    if not matched or (len(query) > 1 and (score < 5 or matched < (len(query)+1)//2 or (len(query)==2 and matched<2))):
        return 0
    return score + (3 if matched == len(query) else 0)

def search_snapshot(records, enabled, role="", location="", days=14, category="any", sort="date", source="all", now=None):
    """Pure cached search. No HTTP, side effects, or student information to vendors."""
    now = int(time.time()) if now is None else int(now)
    now_dt = datetime.fromtimestamp(now, timezone.utc)
    selected = [p for p in SOURCE_LIST if source == "all" or source.lower() == p.lower()]
    states = []
    matches = []
    for provider in selected:
        record = records.get(provider) or {}
        checked = int(record.get("checked_at") or 0)
        state = record.get("state", "pending")
        if not enabled.get(provider):
            states.append({"source": provider, "state": "disabled", "checked_at": None})
            continue
        fresh = bool(checked and 0 <= now-checked <= MAX_SNAPSHOT_AGE)
        states.append({"source": provider, "state": state if fresh else ("stale" if checked else state),
                       "checked_at": iso_epoch(checked), "available": fresh})
        if not fresh:
            continue
        for job in record.get("jobs", []):
            if not isinstance(job, dict) or job.get("source") != provider:
                continue
            dt = timestamp(job.get("date_at"))
            expiry = timestamp(job.get("expires_at"))
            if dt is None or dt > now_dt or (now_dt-dt).total_seconds() > min(days, 7 if provider=="Jobicy" else 30)*86400:
                continue
            if expiry and expiry <= now_dt:
                continue
            if location and provider == "Jooble":
                q = words(location)-{"india"}
                if q and not q.issubset(words(job.get("location"))):
                    continue
            if not matches_category(job, category):
                continue
            score = role_score(job, role)
            if score:
                matches.append((score, dt, job))
    matches.sort(key=(lambda item: (item[0], item[1])) if sort=="relevance" else (lambda item: (item[1], item[0])), reverse=True)
    # De-duplicate identical provider IDs/links and conservative same-title/
    # employer/location matches. Different roles at the same company stay.
    seen, seen_urls, ids, result = set(), set(), set(), []
    for _, _, job in matches:
        fingerprint = tuple(re.sub(r"\W+", "", str(job.get(k, "")).lower()) for k in ("title", "company", "location"))
        if job["id"] in ids or job["apply_url"] in seen_urls or (all(fingerprint) and fingerprint in seen):
            continue
        ids.add(job["id"]); seen_urls.add(job["apply_url"]); seen.add(fingerprint)
        item = {k:v for k,v in job.items() if k != "search_text"}
        item["feed_checked_at"] = iso_epoch(records[job["source"]]["checked_at"])
        result.append(item)
        if len(result) >= 60:
            break
    active = any(enabled.get(p) for p in selected)
    fresh = any(s.get("available") for s in states)
    return {"status": "ok" if fresh else ("warming_up" if active else "not_configured"),
            "jobs": result, "sources": states, "cache_only": True}

class JobFeed:
    def __init__(self, store, clock=time.time, sleeper=time.sleep, client_factory=None):
        self.store = store
        self.clock = clock
        self.sleep = sleeper
        self.client_factory = client_factory or (lambda: httpx.Client(timeout=10.0, follow_redirects=False,
            headers={"Accept": "application/json", "User-Agent": "Intervyx-Career/1.0"}))
        self._init_lock = threading.Lock()
        self._ready = False

    def ensure_ready(self):
        if not self._ready:
            with self._init_lock:
                if not self._ready:
                    self.store.init()
                    self._ready = True

    def _refresh(self, provider):
        token = self.store.claim(provider, INTERVAL_SECONDS, self.clock())
        if token is None:
            return "not_due"
        jobs = []
        called = False
        def admit():
            nonlocal called
            if called:
                self.sleep(2.1)  # deliberately far below vendor per-second limit
            self.store.reserve(provider, token, cap_for(provider), self.clock())
            called = True
        try:
            # Do not start a partial sweep if the remaining daily allowance
            # cannot fund its bounded worst case. The atomic reserve still
            # checks each actual call across workers and deployment restarts.
            required = len(JOOBLE_QUERIES) if provider == "Jooble" else sum(pages for _, pages in JOBICY_QUERIES)
            if cap_for(provider)-self.store.usage(self.clock()).get(provider,0) < required:
                raise AdmissionDenied("insufficient budget for scheduled sweep")
            with self.client_factory() as client:
                if provider == "Jooble":
                    api_key = os.getenv("JOOBLE_API_KEY", "").strip()
                    for keywords in JOOBLE_QUERIES:
                        admit()
                        jobs.extend(fetch_jooble(client, api_key, keywords))
                else:
                    for filters, pages in JOBICY_QUERIES:
                        cursor, seen_cursors = None, set()
                        for _ in range(pages):
                            admit()
                            page, next_cursor = fetch_jobicy(client, filters, cursor)
                            jobs.extend(page)
                            if not next_cursor or next_cursor in seen_cursors:
                                break
                            seen_cursors.add(next_cursor)
                            cursor = next_cursor
            # Whole-feed replacement only on successful sweep; keep bounded
            # catalogue of newest valid records, never fabricate missing jobs.
            jobs = unique(jobs)
            jobs.sort(key=lambda j:j["date_at"], reverse=True)
            self.store.finish(provider, token, jobs[:800], "ok", now=self.clock())
            return "ok"
        except AdmissionDenied:
            self.store.finish(provider, token, state="quota_paused",
                backoff_until=next_midnight(self.clock())+60, now=self.clock())
            return "quota_paused"
        except ProviderError as exc:
            backoff = int(self.clock())+max(3600, exc.retry_after)
            if exc.code == 429 and provider == "Jooble":
                backoff = max(backoff, next_midnight(self.clock())+60)
            state = "rate_limited" if exc.code==429 else "provider_unavailable"
            self.store.finish(provider, token, state=state, backoff_until=backoff, now=self.clock())
            log.warning("Career feed %s: %s (HTTP %s)", provider, state, exc.code)
            return state
        except Exception:
            # Do not log exception text: provider URLs can contain secrets.
            # If DB failed, the lease/next_due still prevent uncontrolled calls.
            try:
                self.store.finish(provider, token, state="refresh_failed", now=self.clock())
            except Exception:
                pass
            log.warning("Career feed %s failed; previous snapshot retained", provider)
            return "refresh_failed"

    def refresh_due(self):
        self.ensure_ready()
        results = {}
        self.store.purge_stale(self.clock()-MAX_SNAPSHOT_AGE, self.clock())
        enabled = enabled_sources()
        for provider in SOURCE_LIST:
            if not enabled[provider]:
                self.store.purge_disabled(provider)
                results[provider] = "disabled"
            elif cap_for(provider) == 0:
                results[provider] = "paused"
            else:
                results[provider] = self._refresh(provider)
        return {"sources": results, "utc_day": utc_day(self.clock()),
                "calls_today": self.store.usage(self.clock()), "daily_budgets": {p:cap_for(p) for p in SOURCE_LIST}}

    def search(self, **filters):
        self.ensure_ready()
        return search_snapshot(self.store.snapshots(), enabled_sources(), **filters, now=self.clock())

_service = None
_service_lock = threading.Lock()

def get_service():
    global _service
    if _service is None:
        with _service_lock:
            if _service is None:
                from models.database import engine
                # Render's SQLite file vanishes on spin-down/redeploy. Fail
                # closed without the existing durable PostgreSQL DB.
                if engine.dialect.name != "postgresql" and not (
                    engine.dialect.name == "sqlite" and true("JOB_FEED_ALLOW_LOCAL_SQLITE") and not os.getenv("RENDER")
                ):
                    raise RuntimeError("durable career-feed PostgreSQL required")
                _service = JobFeed(FeedStore(engine))
    return _service

async def background_loop():
    """Runs while backend is awake. No keep-alive or traffic spoofing."""
    while True:
        try:
            await asyncio.to_thread(lambda: get_service().refresh_due())
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("Career refresh paused: durable database or feed setup unavailable")
        await asyncio.sleep(180)
