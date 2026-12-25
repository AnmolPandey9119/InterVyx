"""Persistent SQL integration tests using real SQLite transactions and mock HTTP.
Works without SQLAlchemy in the isolated test workspace; the same Store SQL
uses SQLAlchemy's text() and a PostgreSQL engine in production.
"""
import json
import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from unittest.mock import patch
import httpx

from models.job_feed_store import FeedStore, AdmissionDenied, next_midnight, utc_day
from models.job_feed import JobFeed, search_snapshot, cap_for, INTERVAL_SECONDS, JOOBLE_QUERIES

class SQLiteEngine:
    def __init__(self,path): self.path=path
    @contextmanager
    def begin(self):
        conn=sqlite3.connect(self.path,timeout=10)
        try:
            with conn: yield conn
        finally: conn.close()

class Clock:
    def __init__(self,now=None): self.now=now or int(datetime.now(timezone.utc).timestamp())
    def __call__(self):return self.now
    def sleep(self,seconds):self.now+=seconds

class FeedTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path=os.path.join(self.temp.name,"feed.db")
        self.store=FeedStore(SQLiteEngine(self.path),sql=lambda x:x)
        self.store.init()
        self.clock=Clock(1768996800) # safe non-midnight UTC instant
    def store2(self):
        return FeedStore(SQLiteEngine(self.path),sql=lambda x:x)
    def test_atomic_lease_across_workers(self):
        def attempt(_): return self.store2().claim("Jooble",INTERVAL_SECONDS,self.clock())
        with ThreadPoolExecutor(max_workers=8) as pool:
            tokens=list(pool.map(attempt,range(12)))
        self.assertEqual(sum(bool(x) for x in tokens),1)
    def test_persisted_quota_and_pacing(self):
        token=self.store.claim("Jooble",INTERVAL_SECONDS,self.clock())
        self.store.reserve("Jooble",token,2,self.clock())
        with self.assertRaises(AdmissionDenied):
            self.store2().reserve("Jooble",token,2,self.clock())
        self.clock.sleep(3)
        self.store2().reserve("Jooble",token,2,self.clock())
        self.clock.sleep(3)
        with self.assertRaises(AdmissionDenied):
            self.store2().reserve("Jooble",token,2,self.clock())
        self.assertEqual(self.store2().usage(self.clock())["Jooble"],2)
        self.assertIsNone(self.store2().claim("Jooble",INTERVAL_SECONDS,self.clock()))
    def test_utc_day_reset_and_boundary_guard(self):
        self.clock.now=next_midnight(self.clock())-40
        token=self.store.claim("Jobicy",100,self.clock())
        self.store.reserve("Jobicy",token,1,self.clock())
        self.clock.sleep(15)
        with self.assertRaises(AdmissionDenied):
            self.store.reserve("Jobicy",token,1,self.clock())
        self.clock.now=next_midnight(self.clock())+5
        self.store2().reserve("Jobicy",token,1,self.clock())
        self.assertEqual(self.store2().usage(self.clock())["Jobicy"],1)
        self.assertEqual(self.store2().usage(self.clock()-60)["Jobicy"],1)
    def test_wrong_or_expired_token_no_request(self):
        token=self.store.claim("Jobicy",INTERVAL_SECONDS,self.clock())
        with self.assertRaises(AdmissionDenied):
            self.store.reserve("Jobicy","wrong",32,self.clock())
        self.clock.sleep(1801)
        with self.assertRaises(AdmissionDenied):
            self.store.reserve("Jobicy",token,32,self.clock())
        self.assertEqual(self.store.usage(self.clock()),{})
    def test_daily_caps_clamped(self):
        with patch.dict(os.environ,{"JOOBLE_DAILY_BUDGET":"10000","JOBICY_DAILY_BUDGET":"9999"}):
            self.assertEqual(cap_for("Jooble"),60)
            self.assertEqual(cap_for("Jobicy"),32)
    def test_refresh_then_many_searches_no_vendor_requests(self):
        # Use real current timestamp for normalised provider records.
        self.clock=Clock()
        if next_midnight(self.clock())-self.clock()<120:
            self.clock.now=next_midnight(self.clock())+120
        current=datetime.now(timezone.utc).isoformat()
        calls=[]
        def handler(request):
            calls.append(request)
            if request.url.host=="in.jooble.org":
                return httpx.Response(200,json={"jobs":[{"id":1,"title":"Junior Data Analyst","company":"ABC",
                  "location":"Noida","updated":current,"link":"https://in.jooble.org/jdp/1","snippet":"SQL","type":"Full-time"}]})
            self.assertNotIn("Authorization",request.headers)
            return httpx.Response(200,json={"jobs":[{"id":2,"jobTitle":"Junior Data Analyst","companyName":"XYZ",
              "jobGeo":"APAC","pubDate":current,"url":"https://jobicy.com/jobs/2","jobLevel":"Junior","jobType":["Full-Time"]}],"nextCursor":None})
        factory=lambda: httpx.Client(transport=httpx.MockTransport(handler))
        env={"JOOBLE_API_KEY":"test","JOOBLE_USE_APPROVED":"true","JOOBLE_CACHE_APPROVED":"true",
             "JOBICY_ENABLED":"true","JOOBLE_DAILY_BUDGET":"60","JOBICY_DAILY_BUDGET":"32"}
        with patch.dict(os.environ,env):
            svc=JobFeed(self.store,self.clock,self.clock.sleep,factory)
            result=svc.refresh_due()
            self.assertEqual(result["sources"],{"Jooble":"ok","Jobicy":"ok"})
            self.assertEqual(result["calls_today"],{"Jooble":len(JOOBLE_QUERIES),"Jobicy":3})
            n=len(calls)
            for _ in range(100):
                rec=svc.search(role="Data Analyst",category="fresher",location="Noida")
                self.assertEqual(len(rec["jobs"]),2)
            self.assertEqual(len(calls),n)
            restarted=JobFeed(self.store2(),self.clock,self.clock.sleep,factory)
            self.assertEqual(restarted.refresh_due()["sources"],{"Jooble":"not_due","Jobicy":"not_due"})
            self.assertEqual(len(calls),n)
            self.clock.sleep(25*3600)
            self.assertEqual(restarted.search(role="Data Analyst")["status"],"warming_up")
    def test_jooble_approval_required_and_insufficient_budget(self):
        calls=[]
        def handler(req): calls.append(req);return httpx.Response(200,json={"jobs":[]})
        factory=lambda: httpx.Client(transport=httpx.MockTransport(handler))
        svc=JobFeed(self.store,self.clock,self.clock.sleep,factory)
        with patch.dict(os.environ,{"JOOBLE_API_KEY":"x","JOOBLE_USE_APPROVED":"true","JOOBLE_CACHE_APPROVED":"false","JOBICY_ENABLED":"false"}):
            self.assertEqual(svc.refresh_due()["sources"]["Jooble"],"disabled")
        with patch.dict(os.environ,{"JOOBLE_API_KEY":"x","JOOBLE_USE_APPROVED":"true","JOOBLE_CACHE_APPROVED":"true","JOBICY_ENABLED":"false","JOOBLE_DAILY_BUDGET":"2"}):
            self.assertEqual(svc.refresh_due()["sources"]["Jooble"],"quota_paused")
        self.assertEqual(calls,[])
    def test_429_stops_sweep_and_retains_previous_snapshot(self):
        t=self.store.claim("Jooble",1,self.clock()-100)
        self.store.finish("Jooble",t,[{"id":"old"}],"ok",now=self.clock()-100)
        calls=[]
        def h(req): calls.append(req);return httpx.Response(429,headers={"Retry-After":"120"})
        svc=JobFeed(self.store,self.clock,self.clock.sleep,lambda:httpx.Client(transport=httpx.MockTransport(h)))
        with patch.dict(os.environ,{"JOOBLE_API_KEY":"x","JOOBLE_USE_APPROVED":"true","JOOBLE_CACHE_APPROVED":"true","JOBICY_ENABLED":"false","JOOBLE_DAILY_BUDGET":"60"}):
            one=svc.refresh_due()
            self.assertEqual(one["sources"]["Jooble"],"rate_limited")
            self.assertEqual(len(calls),1)
            self.assertEqual(self.store.snapshots()["Jooble"]["jobs"],[{"id":"old"}])
            self.assertGreaterEqual(self.store.snapshots()["Jooble"]["next_due"],next_midnight(self.clock()))
            svc.refresh_due()
            self.assertEqual(len(calls),1)
    def test_store_failure_fails_closed(self):
        called=[]
        def h(req): called.append(req);return httpx.Response(200,json={"jobs":[]})
        svc=JobFeed(self.store,self.clock,self.clock.sleep,lambda:httpx.Client(transport=httpx.MockTransport(h)))
        with patch.dict(os.environ,{"JOOBLE_API_KEY":"x","JOOBLE_USE_APPROVED":"true","JOOBLE_CACHE_APPROVED":"true","JOBICY_ENABLED":"false"}):
            with patch.object(self.store,"reserve",side_effect=RuntimeError("simulated database failure")):
                self.assertEqual(svc.refresh_due()["sources"]["Jooble"],"refresh_failed")
        self.assertEqual(called,[])
    def test_stale_snapshot_erased_while_awake(self):
        t=self.store.claim("Jobicy",1,self.clock()-100000)
        self.store.finish("Jobicy",t,[{"id":"old"}],"ok",now=self.clock()-100000)
        self.store.purge_stale(self.clock()-86400,self.clock())
        self.assertEqual(self.store.snapshots()["Jobicy"]["jobs"],[])
        self.assertEqual(self.store.snapshots()["Jobicy"]["state"],"stale")
    def test_disable_purges_provider_content_not_quota(self):
        token=self.store.claim("Jooble",INTERVAL_SECONDS,self.clock())
        self.store.reserve("Jooble",token,60,self.clock())
        self.store.finish("Jooble",token,[{"id":"old"}],"ok",now=self.clock())
        self.store.purge_disabled("Jooble")
        self.assertEqual(self.store.snapshots()["Jooble"]["jobs"],[])
        self.assertEqual(self.store.usage(self.clock())["Jooble"],1)

if __name__=="__main__": unittest.main()
