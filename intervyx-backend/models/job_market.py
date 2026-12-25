"""Read-only provider adapters for the scheduled career catalogue.

Only generic catalogue queries are sent; no student data leaves Intervyx.
Each actual outbound request is reserved by the persistent quota guard outside
this module. No retry, automatic redirect, or paid Jobicy endpoint is used.
"""
from datetime import datetime, timedelta, timezone
from html import unescape
from urllib.parse import quote, urlsplit
import logging
import re
import httpx

# Jooble places its credential in the URL path; never log request URLs.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
JOOBLE_BASE = "https://in.jooble.org/api/"
JOBICY_URL = "https://jobicy.com/api/jobs"
SOURCE_URLS = {"Jooble": "https://in.jooble.org/", "Jobicy": "https://jobicy.com/"}

class ProviderError(Exception):
    """Safe provider error; never includes the request URL or raw response."""
    def __init__(self, code=0, retry_after=0):
        super().__init__("job provider unavailable")
        self.code = code
        self.retry_after = retry_after


def plain(value, limit=160):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]*>", "", unescape(str(value or "")))).strip()[:limit]


def timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def safe_link(value, domain):
    if not isinstance(value, str) or len(value) > 2048 or any(ord(c) < 32 for c in value):
        return None
    try:
        p = urlsplit(value)
        host = (p.hostname or "").lower()
        if p.scheme == "https" and (host == domain or host.endswith("." + domain)) and not p.username and not p.password:
            return value
    except ValueError:
        pass
    return None


def recent(dt, now, days):
    return dt is not None and now-timedelta(days=days) <= dt <= now+timedelta(minutes=5)


def unique(jobs):
    found, urls, result = set(), set(), []
    for job in jobs:
        if job["id"] not in found and job["apply_url"] not in urls:
            found.add(job["id"]); urls.add(job["apply_url"]); result.append(job)
    return result


def normalise_jooble(payload, now=None):
    now = now or datetime.now(timezone.utc)
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        raise ValueError("invalid Jooble payload")
    result = []
    for item in payload["jobs"][:100]:
        if not isinstance(item, dict):
            continue
        dt = timestamp(item.get("updated"))
        # Jooble supplies last-update, NOT original posting date.
        url = safe_link(item.get("link"), "jooble.org")
        title = plain(item.get("title"))
        if not title or not url or not recent(dt, now, 30):
            continue
        typ = plain(item.get("type"), 60)
        result.append({
            "id": "jooble:" + plain(item.get("id") or url, 220),
            "title": title, "company": plain(item.get("company"), 120),
            "location": plain(item.get("location"), 150),
            "date_at": dt.isoformat(), "date_kind": "updated",
            "apply_url": url, "contract_time": typ, "level": "",
            "source": "Jooble", "remote": False,
            "search_text": plain(item.get("snippet"), 400),
        })
    return unique(result)


def eligible_remote_geo(value):
    """Conservative positive geography match, not a guarantee of eligibility."""
    geo = str(value or "").lower()
    # Do not infer eligibility from 'remote' alone.
    return bool(re.search(r"\b(india|apac|asia[\s-]*pacific|anywhere|worldwide|global)\b", geo)) and not bool(
        re.search(r"\b(exclud\w*|except|only\s+(us|usa|uk|europe|canada))\b", geo)
    )


def normalise_jobicy(payload, now=None):
    now = now or datetime.now(timezone.utc)
    if (not isinstance(payload, dict) or payload.get("success") is False
            or not isinstance(payload.get("jobs"), list)):
        raise ValueError("invalid Jobicy payload")
    result = []
    for item in payload["jobs"][:100]:
        if not isinstance(item, dict):
            continue
        dt = timestamp(item.get("pubDate"))
        expiry = timestamp(item.get("expiryDate"))
        url = safe_link(item.get("url"), "jobicy.com")
        title = plain(item.get("jobTitle"))
        geo = plain(item.get("jobGeo"), 150)
        if not title or not url or not recent(dt, now, 7) or (expiry and expiry <= now) or not eligible_remote_geo(geo):
            continue
        types = item.get("jobType")
        if isinstance(types, list):
            types = ", ".join(plain(t, 40) for t in types[:5])
        industries = item.get("jobIndustry")
        if isinstance(industries, list):
            industries = " ".join(plain(t, 50) for t in industries[:5])
        result.append({
            "id": "jobicy:" + plain(item.get("id") or url, 220),
            "title": title, "company": plain(item.get("companyName"), 120),
            "location": geo, "date_at": dt.isoformat(), "date_kind": "posted",
            "expires_at": expiry.isoformat() if expiry else None,
            "apply_url": url, "contract_time": plain(types, 60),
            "level": plain(item.get("jobLevel"), 60), "source": "Jobicy", "remote": True,
            "search_text": plain(f"{industries or ''} {item.get('jobExcerpt') or ''}", 400),
        })
    return unique(result)


def _json(client, method, url, **kwargs):
    try:
        r = client.request(method, url, **kwargs)
        if r.status_code != 200:
            retry = r.headers.get("Retry-After", "0")
            try:
                retry = max(0, min(86400, int(retry)))
            except (ValueError, TypeError):
                # Also honour HTTP-date Retry-After if supplied.
                from email.utils import parsedate_to_datetime
                try:
                    retry = max(0, min(86400, int((parsedate_to_datetime(retry)-datetime.now(timezone.utc)).total_seconds())))
                except (ValueError, TypeError, OverflowError):
                    retry = 0
            raise ProviderError(r.status_code, retry)
        return r.json()
    except (httpx.HTTPError, ValueError, TypeError):
        raise ProviderError() from None


def fetch_jooble(client, api_key, keywords):
    # India-specific key; never send student-generated searches to this API.
    payload = _json(client, "POST", JOOBLE_BASE + quote(api_key, safe=""),
                    json={"keywords": keywords, "location": "India", "page": "1", "ResultOnPage": 40})
    return normalise_jooble(payload)


def fetch_jobicy(client, filters, cursor=None):
    # Public endpoint ONLY. No Authorization header, wallet or paid ATS links.
    params = {"count": 100, "order": "newest", **filters}
    if cursor:
        params["cursor"] = cursor
    payload = _json(client, "GET", JOBICY_URL, params=params)
    jobs = normalise_jobicy(payload)
    next_cursor = payload.get("nextCursor")
    if not isinstance(next_cursor, str) or len(next_cursor) > 4096:
        next_cursor = None
    return jobs, next_cursor


