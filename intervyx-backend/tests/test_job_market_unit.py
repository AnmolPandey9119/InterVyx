"""Mocked provider adapters. No keys, sessions, DB or network needed."""
import unittest
from datetime import datetime, timezone, timedelta
import httpx
from models.job_market import (normalise_jooble, normalise_jobicy, fetch_jooble,
                               fetch_jobicy, ProviderError)

class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.now=datetime.now(timezone.utc)
    def jooble(self, **changes):
        return dict({"id":1,"title":"<b>Junior Data Analyst</b>","company":"Example Co",
            "location":"Noida","link":"https://in.jooble.org/jdp/1","type":"Full-time",
            "updated":(self.now-timedelta(days=1)).isoformat(),"snippet":"SQL"},**changes)
    def jobicy(self, **changes):
        return dict({"id":2,"jobTitle":"Junior Analyst","companyName":"Example Remote",
          "url":"https://jobicy.com/jobs/2","jobGeo":"Anywhere","jobLevel":"Junior",
          "jobType":["Full-Time"],"jobIndustry":["Data Science"],
          "pubDate":(self.now-timedelta(days=1)).isoformat()},**changes)
    def test_jooble_normalisation(self):
        good=self.jooble()
        rows=normalise_jooble({"jobs":[good,good,self.jooble(id=3,link="javascript:alert(1)"),
            self.jooble(id=4,link="https://evil.test/x"),self.jooble(id=5,updated="bad"),
            self.jooble(id=6,updated=(self.now-timedelta(days=31)).isoformat())]},self.now)
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["title"],"Junior Data Analyst")
        self.assertEqual(rows[0]["date_kind"],"updated")
        self.assertNotIn("posted_at",rows[0])
    def test_jobicy_normalisation(self):
        rows=normalise_jobicy({"success":True,"jobs":[self.jobicy(),self.jobicy(id=3,jobGeo="USA"),
            self.jobicy(id=4,expiryDate=(self.now-timedelta(seconds=1)).isoformat()),
            self.jobicy(id=5,pubDate=(self.now-timedelta(days=8)).isoformat()),
            self.jobicy(id=6,url="https://ats.example.com/paid-link")]},self.now)
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["date_kind"],"posted")
        self.assertTrue(rows[0]["remote"])
    def test_jooble_fetch(self):
        def handler(r):
            self.assertEqual(str(r.url),"https://in.jooble.org/api/test-key")
            self.assertEqual(r.method,"POST")
            import json
            p=json.loads(r.content)
            self.assertEqual(p["location"],"India")
            self.assertEqual(p["keywords"],"data analyst fresher")
            self.assertNotIn("student",p)
            return httpx.Response(200,json={"jobs":[self.jooble()]})
        with httpx.Client(transport=httpx.MockTransport(handler)) as c:
            self.assertEqual(len(fetch_jooble(c,"test-key","data analyst fresher")),1)
    def test_jobicy_public_fetch(self):
        def handler(r):
            self.assertEqual(r.url.host,"jobicy.com")
            self.assertEqual(r.url.path,"/api/jobs")
            self.assertNotIn("Authorization",r.headers)
            self.assertEqual(r.url.params["cursor"],"opaque")
            return httpx.Response(200,json={"jobs":[self.jobicy()],"nextCursor":"next"})
        with httpx.Client(transport=httpx.MockTransport(handler)) as c:
            result,cursor=fetch_jobicy(c,{"geo":"apac"},"opaque")
            self.assertEqual(len(result),1)
            self.assertEqual(cursor,"next")
    def test_no_retry_and_safe_error(self):
        calls=[]
        def handler(r):
            calls.append(r)
            return httpx.Response(429,headers={"Retry-After":"120"})
        with httpx.Client(transport=httpx.MockTransport(handler)) as c:
            with self.assertRaises(ProviderError) as ctx:
                fetch_jooble(c,"very-secret","software")
            self.assertEqual(ctx.exception.retry_after,120)
            self.assertNotIn("very-secret",str(ctx.exception))
        self.assertEqual(len(calls),1)

if __name__=="__main__": unittest.main()
