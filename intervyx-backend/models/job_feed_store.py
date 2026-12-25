"""Persistent admission control and snapshots. PostgreSQL in production.

All reservations are committed BEFORE HTTP requests, including failed calls.
Conditional writes serialize leases/quota across replicas. SQLite is supported
only for local development/tests; the production service refuses ephemeral DBs.
"""
from datetime import datetime, timezone
import json
import secrets
import time

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS career_feed_state (
        provider VARCHAR(20) PRIMARY KEY, next_due BIGINT NOT NULL DEFAULT 0,
        lease_until BIGINT NOT NULL DEFAULT 0, lease_token VARCHAR(64),
        last_call BIGINT NOT NULL DEFAULT 0, checked_at BIGINT NOT NULL DEFAULT 0,
        snapshot TEXT NOT NULL DEFAULT '[]', state VARCHAR(30) NOT NULL DEFAULT 'pending'
    )""",
    """CREATE TABLE IF NOT EXISTS career_feed_quota (
        provider VARCHAR(20) NOT NULL, utc_day VARCHAR(10) NOT NULL,
        calls INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(provider, utc_day)
    )""",
)
PROVIDERS = ("Jooble", "Jobicy")

def utc_day(now):
    return datetime.fromtimestamp(now, timezone.utc).date().isoformat()

def next_midnight(now):
    return (int(now)//86400+1)*86400

class AdmissionDenied(Exception):
    pass

class FeedStore:
    def __init__(self, engine, sql=None):
        self.engine = engine
        if sql is None:
            from sqlalchemy import text
            sql = text
        self.sql = sql

    def execute(self, conn, query, **params):
        return conn.execute(self.sql(query), params)

    def init(self):
        with self.engine.begin() as conn:
            for statement in SCHEMA:
                self.execute(conn, statement)
            for provider in PROVIDERS:
                self.execute(conn, "INSERT INTO career_feed_state(provider) VALUES(:p) ON CONFLICT(provider) DO NOTHING", p=provider)

    def claim(self, provider, interval, now=None):
        now = int(time.time()) if now is None else int(now)
        token = secrets.token_hex(24)
        with self.engine.begin() as conn:
            result = self.execute(conn, """UPDATE career_feed_state
                SET lease_token=:token, lease_until=:lease, next_due=:due, state='refreshing'
                WHERE provider=:p AND next_due<=:now AND lease_until<=:now""",
                token=token, lease=now+1800, due=now+interval, p=provider, now=now)
            return token if result.rowcount == 1 else None

    def reserve(self, provider, token, cap, now=None):
        """Atomically reserve exactly one attempted HTTP request, or deny."""
        now = int(time.time()) if now is None else int(now)
        # Avoid a request being billed to a different UTC day while in flight.
        if next_midnight(now)-now <= 30:
            raise AdmissionDenied("UTC rollover")
        day = utc_day(now)
        with self.engine.begin() as conn:
            result = self.execute(conn, """UPDATE career_feed_state SET last_call=:now
                WHERE provider=:p AND lease_token=:token AND lease_until>:now
                AND last_call<=:earlier""", now=now, p=provider, token=token, earlier=now-2)
            if result.rowcount != 1:
                raise AdmissionDenied("refresh lease or pacing unavailable")
            self.execute(conn, """INSERT INTO career_feed_quota(provider,utc_day,calls)
                VALUES(:p,:d,0) ON CONFLICT(provider,utc_day) DO NOTHING""", p=provider, d=day)
            result = self.execute(conn, """UPDATE career_feed_quota SET calls=calls+1
                WHERE provider=:p AND utc_day=:d AND calls<:cap""", p=provider, d=day, cap=cap)
            if result.rowcount != 1:
                raise AdmissionDenied("daily request budget reached")
        # Transaction committed before the caller is allowed to issue HTTP.

    def finish(self, provider, token, jobs=None, state="ok", backoff_until=0, now=None):
        now = int(time.time()) if now is None else int(now)
        with self.engine.begin() as conn:
            if jobs is not None:
                data = json.dumps(jobs, ensure_ascii=False, separators=(",", ":"))
                self.execute(conn, """UPDATE career_feed_state
                    SET snapshot=:data, checked_at=:now, state=:state,
                    lease_token=NULL, lease_until=0,
                    next_due=CASE WHEN next_due<:backoff THEN :backoff ELSE next_due END
                    WHERE provider=:p AND lease_token=:token""",
                    data=data, now=now, p=provider, token=token, state=state, backoff=backoff_until)
            else:
                self.execute(conn, """UPDATE career_feed_state
                    SET state=:state, lease_token=NULL, lease_until=0,
                    next_due=CASE WHEN next_due<:backoff THEN :backoff ELSE next_due END
                    WHERE provider=:p AND lease_token=:token""",
                    state=state, backoff=backoff_until, p=provider, token=token)

    def snapshots(self):
        records = {}
        with self.engine.begin() as conn:
            for row in self.execute(conn, """SELECT provider, checked_at, snapshot, state, next_due
                FROM career_feed_state""").fetchall():
                provider, checked, raw, state, due = row
                jobs = json.loads(raw)
                if not isinstance(jobs, list):
                    raise ValueError("invalid stored job feed")
                records[provider] = {"checked_at": checked, "jobs": jobs, "state": state, "next_due": due}
        return records

    def usage(self, now=None):
        now = int(time.time()) if now is None else int(now)
        with self.engine.begin() as conn:
            rows = self.execute(conn, "SELECT provider,calls FROM career_feed_quota WHERE utc_day=:d", d=utc_day(now)).fetchall()
        return {r[0]: r[1] for r in rows}

    def purge_disabled(self, provider):
        """Drop cached content when the provider is disabled; keep quotas/lease.
        Running old workers might still own a lease, so only purge when idle.
        """
        now = int(time.time())
        with self.engine.begin() as conn:
            self.execute(conn, """UPDATE career_feed_state SET snapshot='[]',checked_at=0,state='disabled',next_due=0
                WHERE provider=:p AND lease_until<=:now""", p=provider, now=now)

    def purge_stale(self, cutoff, now=None):
        """Erase expired snapshots on the next awake backend operation.
        Never erase a newer snapshot or interfere with an active lease.
        """
        now = int(time.time()) if now is None else int(now)
        with self.engine.begin() as conn:
            self.execute(conn, """UPDATE career_feed_state SET snapshot='[]',state='stale'
                WHERE checked_at>0 AND checked_at<:cutoff AND lease_until<=:now
                  AND snapshot<>'[]'""", cutoff=int(cutoff), now=now)
