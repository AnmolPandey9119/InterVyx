"""Authenticated career suggestions and cache-only searches; secret scheduler."""
import os
import secrets
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from sqlalchemy import or_
from sqlalchemy.orm import Session

from models.database import get_db, Interview, User
from models.job_feed import get_service
from models.rate_limiter import hit
from routes.auth import get_current_user

router = APIRouter()

@router.get("/career/suggestion")
def career_suggestion(response: Response, user: User = Depends(get_current_user),
                      db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    latest = (db.query(Interview.role)
              .filter(Interview.user_id == user.id, Interview.status == "completed",
                      or_(Interview.sector == "private", Interview.sector.is_(None)))
              .order_by(Interview.completed_at.desc(), Interview.id.desc()).first())
    return {"role": (latest[0] or "")[:120] if latest else ""}

@router.get("/career/jobs")
def career_jobs(response: Response,
                role: str = Query("", max_length=120),
                location: str = Query("", max_length=100),
                days: int = Query(14, ge=7, le=30),
                category: Literal["any","internship","fresher","full_time"] = "any",
                sort: Literal["date","relevance"] = "relevance",
                source: Literal["all","jooble","jobicy"] = "all",
                user: User = Depends(get_current_user)):
    response.headers["Cache-Control"] = "no-store"
    role, location = role.strip(), location.strip()
    if days not in (7,14,30):
        raise HTTPException(status_code=422, detail="Choose 7, 14 or 30 days.")
    if role and len(role) < 2:
        raise HTTPException(status_code=422, detail="Enter at least two characters, or browse all.")
    limited, retry = hit(f"career:search:{user.id}", 12, 60)
    if not limited:
        limited, retry = hit("career:search:global", 600, 60)
    if limited:
        raise HTTPException(status_code=429, detail="Too many searches; try again shortly.",
                            headers={"Retry-After":str(retry)})
    try:
        # Never triggers a provider request, even on a cache miss.
        return get_service().search(role=role,location=location,days=days,category=category,sort=sort,source=source)
    except Exception:
        return {"status":"storage_unavailable","jobs":[],"sources":[],"cache_only":True}

@router.post("/career/refresh", include_in_schema=False)
def career_refresh(response: Response, x_career_refresh_token: str = Header(default="")):
    """Only an authorized scheduler may request refresh; still obeys due/quotas."""
    response.headers["Cache-Control"] = "no-store"
    secret = os.getenv("CAREER_REFRESH_TOKEN", "").strip()
    if len(secret) < 32:
        raise HTTPException(status_code=404, detail="Refresh endpoint disabled.")
    if not secrets.compare_digest(x_career_refresh_token.encode(),secret.encode()):
        raise HTTPException(status_code=403, detail="Refresh not authorized.")
    try:
        return get_service().refresh_due()
    except Exception:
        raise HTTPException(status_code=503, detail="Career refresh temporarily unavailable.") from None
