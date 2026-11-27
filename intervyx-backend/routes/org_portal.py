# ============================================================
# Organization Portal Routes
# File: routes/org_portal.py
#
# The college / organization side. A college contact logs in here to
# see how THEIR students are performing and to download a CSV.
#
# Who can log in:
#   Only the email the admin saved as the organization's
#   "contact_email" (admin portal -> Organizations). If the same email
#   is the contact of several organizations, one login manages all of
#   them. If the admin changes the contact email, the old one loses
#   access automatically and the new one sets up its own password.
#
# Flow (mirrors the student flow):
#   1. POST /org-portal/setup/send-otp   -> OTP to the contact email
#   2. POST /org-portal/setup/complete   -> verify OTP + set password
#   3. POST /org-portal/login            -> email + password
#   4. POST /org-portal/forgot/request   -> OTP for password reset
#      POST /org-portal/forgot/reset
#
# Data (needs the org-portal token; read-only):
#   GET /org-portal/organizations
#   GET /org-portal/organizations/{id}/students
#   GET /org-portal/organizations/{id}/export.csv
#
# Tokens carry {"org_admin": True} and are rejected by every other
# route (student routes need user_id, admin routes need admin=True).
# ============================================================

import csv
import io
import logging
import re
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel, EmailStr
from sqlalchemy.orm import Session

import config
from models.database import get_db, Organization, OrganizationAdmin
from models.plans import org_state
from models.email_utils import canonicalize_email
from models.rate_limiter import is_limited, record_failure, clear, get_client_ip, format_retry_after
from models.auth_utils import (
    hash_password, verify_password, create_access_token, decode_access_token,
    validate_password_strength,
)
from models.otp_utils import create_otp, verify_otp, can_resend
from routes.email_Service import send_otp_email
# Reuse the exact same numbers the admin portal shows, so both sides always agree.
from routes.admin import _student_track_record, _org_summary, _sorted_entries

logger = logging.getLogger(__name__)
router = APIRouter()
security = HTTPBearer()

ORG_TOKEN_EXPIRE_MINUTES = 60 * 12  # 12 hours


# ------------------------------------------------------------
# Request bodies
# ------------------------------------------------------------
class OrgEmailRequest(BaseModel):
    email: EmailStr


class OrgSetupComplete(BaseModel):
    email: EmailStr
    otp: str
    password: str


class OrgLogin(BaseModel):
    email: EmailStr
    password: str


class OrgForgotReset(BaseModel):
    email: EmailStr
    otp: str
    new_password: str


# ------------------------------------------------------------
# Helpers
# ------------------------------------------------------------
def _orgs_for_email(db: Session, email: str) -> list:
    """Organizations whose contact_email is this (canonicalized) email.
    Compared in Python because canonicalization (Gmail dots / +tags) can't
    be done in SQL. The organizations table is small."""
    rows = db.query(Organization).filter(Organization.contact_email.isnot(None)).all()
    return [o for o in rows if canonicalize_email(o.contact_email) == email]


def get_current_org_admin(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db),
) -> dict:
    payload = decode_access_token(credentials.credentials)
    if not payload or not payload.get("org_admin") or not payload.get("sub"):
        raise HTTPException(status_code=401, detail="Invalid or expired session. Please log in again.")
    email = payload["sub"]
    account = db.query(OrganizationAdmin).filter(OrganizationAdmin.email == email).first()
    if not account:
        raise HTTPException(status_code=401, detail="Invalid or expired session. Please log in again.")
    # Re-check on every request, so access disappears the moment the admin
    # changes / removes the contact email.
    orgs = _orgs_for_email(db, email)
    if not orgs:
        raise HTTPException(status_code=403, detail="This email is no longer linked to any organization.")
    return {"email": email, "orgs": orgs}


def _own_org(ctx: dict, org_id: int) -> Organization:
    for o in ctx["orgs"]:
        if o.id == org_id:
            return o
    raise HTTPException(status_code=404, detail="Organization not found")


def _email_sent_or_fail(sent: bool):
    # Without a Brevo key (local dev) the OTP is printed in the server log
    # instead, so only treat a failure as an error when mail is configured.
    if not sent and config.BREVO_API_KEY:
        raise HTTPException(status_code=502, detail="Could not send the email right now. Please try again shortly.")


# ============================================================
# FIRST-TIME SETUP: OTP -> set password
# ============================================================
@router.post("/org-portal/setup/send-otp")
async def org_setup_send_otp(payload: OrgEmailRequest, request: Request, db: Session = Depends(get_db)):
    email = canonicalize_email(payload.email)

    ip_key = f"orgp_otp_ip:{get_client_ip(request)}"
    limited, retry_after = is_limited(ip_key, max_attempts=20, window_seconds=3600)
    if limited:
        raise HTTPException(status_code=429, detail=f"Too many requests. Try again in {format_retry_after(retry_after)}.")
    record_failure(ip_key, window_seconds=3600)

    if not _orgs_for_email(db, email):
        raise HTTPException(
            status_code=400,
            detail="This email is not registered as an organization contact. Please use the email you gave to Intervyx, or contact support.",
        )
    if db.query(OrganizationAdmin).filter(OrganizationAdmin.email == email).first():
        raise HTTPException(
            status_code=400,
            detail="This organization login is already set up. Please log in, or use 'Forgot password'.",
        )

    allowed, wait_seconds = can_resend(db, email, "org_portal_setup")
    if not allowed:
        raise HTTPException(status_code=429, detail=f"Please wait {wait_seconds}s before requesting another code.")

    otp = create_otp(db, email, "org_portal_setup")
    sent = await send_otp_email(email, otp, "org_portal_setup")
    _email_sent_or_fail(sent)
    return {"message": "A verification code has been sent to your email."}


@router.post("/org-portal/setup/complete")
async def org_setup_complete(payload: OrgSetupComplete, db: Session = Depends(get_db)):
    email = canonicalize_email(payload.email)

    if not _orgs_for_email(db, email):
        raise HTTPException(status_code=400, detail="This email is not registered as an organization contact.")
    if db.query(OrganizationAdmin).filter(OrganizationAdmin.email == email).first():
        raise HTTPException(status_code=400, detail="This organization login is already set up. Please log in.")

    ok, err = validate_password_strength(payload.password)
    if not ok:
        raise HTTPException(status_code=400, detail=err)

    success, error = verify_otp(db, email, "org_portal_setup", payload.otp)
    if not success:
        raise HTTPException(status_code=400, detail=error)

    db.add(OrganizationAdmin(email=email, password_hash=hash_password(payload.password)))
    db.commit()
    logger.info(f"Organization portal account created: {email}")
    return {"message": "Password set. You can now log in."}


# ============================================================
# LOGIN
# ============================================================
@router.post("/org-portal/login")
async def org_login(payload: OrgLogin, request: Request, db: Session = Depends(get_db)):
    email = canonicalize_email(payload.email)
    ip_key = f"orgp_login_ip:{get_client_ip(request)}"
    email_key = f"orgp_login_email:{email}"

    for key, limit in ((ip_key, 10), (email_key, 5)):
        limited, retry_after = is_limited(key, max_attempts=limit, window_seconds=900)
        if limited:
            raise HTTPException(
                status_code=429,
                detail=f"Too many login attempts. Please try again in {format_retry_after(retry_after)}.",
            )

    account = db.query(OrganizationAdmin).filter(OrganizationAdmin.email == email).first()
    if not account or not verify_password(payload.password, account.password_hash):
        record_failure(ip_key, window_seconds=900)
        record_failure(email_key, window_seconds=900)
        # Helpful, and nothing new is revealed: the first-time setup step
        # already says whether an email is a registered organization contact.
        if not account and _orgs_for_email(db, email):
            raise HTTPException(
                status_code=403,
                detail="Login not set up yet for this email. Use 'First time? Set your password'.",
            )
        raise HTTPException(status_code=401, detail="Incorrect email or password")

    if not _orgs_for_email(db, email):
        raise HTTPException(status_code=403, detail="This email is no longer linked to any organization.")

    clear(ip_key)
    clear(email_key)
    account.last_login_at = datetime.utcnow()
    db.commit()

    token = create_access_token(
        data={"org_admin": True, "sub": email},
        expires_delta=timedelta(minutes=ORG_TOKEN_EXPIRE_MINUTES),
    )
    return {"access_token": token, "token_type": "bearer"}


# ============================================================
# FORGOT PASSWORD
# ============================================================
@router.post("/org-portal/forgot/request")
async def org_forgot_request(payload: OrgEmailRequest, request: Request, db: Session = Depends(get_db)):
    email = canonicalize_email(payload.email)

    ip_key = f"orgp_otp_ip:{get_client_ip(request)}"
    limited, retry_after = is_limited(ip_key, max_attempts=20, window_seconds=3600)
    if limited:
        raise HTTPException(status_code=429, detail=f"Too many requests. Try again in {format_retry_after(retry_after)}.")
    record_failure(ip_key, window_seconds=3600)

    account = db.query(OrganizationAdmin).filter(OrganizationAdmin.email == email).first()
    if account and _orgs_for_email(db, email):
        allowed, wait_seconds = can_resend(db, email, "org_reset_password")
        if not allowed:
            raise HTTPException(status_code=429, detail=f"Please wait {wait_seconds}s before requesting another code.")
        otp = create_otp(db, email, "org_reset_password")
        await send_otp_email(email, otp, "org_reset_password")

    # Same answer whether or not the email exists.
    return {"message": "If that email is registered, a reset code has been sent."}


@router.post("/org-portal/forgot/reset")
async def org_forgot_reset(payload: OrgForgotReset, db: Session = Depends(get_db)):
    email = canonicalize_email(payload.email)
    account = db.query(OrganizationAdmin).filter(OrganizationAdmin.email == email).first()
    if not account or not _orgs_for_email(db, email):
        raise HTTPException(status_code=400, detail="Incorrect or expired code")

    ok, err = validate_password_strength(payload.new_password)
    if not ok:
        raise HTTPException(status_code=400, detail=err)

    success, error = verify_otp(db, email, "org_reset_password", payload.otp)
    if not success:
        raise HTTPException(status_code=400, detail=error)

    account.password_hash = hash_password(payload.new_password)
    db.commit()
    logger.info(f"Organization portal password reset: {email}")
    return {"message": "Password updated. Please log in."}


# ============================================================
# DATA (read-only)
# ============================================================
@router.get("/org-portal/organizations")
async def org_list(ctx: dict = Depends(get_current_org_admin)):
    """Organizations this login manages (usually exactly one)."""
    return {
        "email": ctx["email"],
        "organizations": [_portal_summary(o) for o in ctx["orgs"]],
    }


def _portal_summary(org: Organization) -> dict:
    s = _org_summary(org, len(org.members))
    # Only what the college needs to see. No admin notes, no internal ids of others.
    return {
        "id": s["id"],
        "name": s["name"],
        "status": s["status"],
        "interviews_per_student": s["interviews_per_student"],
        "starts_at": s["starts_at"],
        "active_until": s["active_until"],
        "max_students": s["max_students"],
        "student_count": s["student_count"],
        "allowed_email_count": s["allowed_email_count"],
        "pending_requests": s["pending_requests"],
        "contact_name": s["contact_name"],
    }


def _build_report(db: Session, org: Organization) -> dict:
    rows = []
    for u in sorted(org.members, key=lambda u: (u.name or "").lower()):
        rows.append(_student_track_record(u, org_state(db, u)))

    scored = [r["avg_score"] for r in rows if r["avg_score"] is not None]
    summary = {
        "students_total": len(rows),
        "students_active": len([r for r in rows if r["completed_count"] > 0]),
        "students_not_started": len([r for r in rows if r["completed_count"] == 0]),
        "interviews_completed": sum(r["completed_count"] for r in rows),
        "avg_score": round(sum(scored) / len(scored), 1) if scored else None,
        "flagged_students": len([r for r in rows if r["flagged_count"] > 0]),
    }
    entries = _sorted_entries(org)
    registration = {
        "emails_added": len(entries),
        "registered": len([e for e in entries if e.status == "registered"]),
        "not_registered_yet": len([e for e in entries if e.status in ("invited", "approved")]),
        "waiting_for_approval": len([e for e in entries if e.status == "pending_approval"]),
    }
    return {"students": rows, "summary": summary, "registration": registration}


@router.get("/org-portal/organizations/{org_id}/students")
async def org_students(org_id: int, ctx: dict = Depends(get_current_org_admin), db: Session = Depends(get_db)):
    org = _own_org(ctx, org_id)
    return {"organization": _portal_summary(org), **_build_report(db, org)}


_FORMULA_START = re.compile(r"^[=+\-@\t\r]")


def _csv_safe(v):
    """Stops spreadsheet formula injection (a student could name themselves
    '=HYPERLINK(...)'): text that starts with = + - @ is prefixed with '."""
    if v is None:
        return ""
    s = str(v)
    return "'" + s if _FORMULA_START.match(s) else s


@router.get("/org-portal/organizations/{org_id}/export.csv")
async def org_export_csv(org_id: int, ctx: dict = Depends(get_current_org_admin), db: Session = Depends(get_db)):
    org = _own_org(ctx, org_id)
    report = _build_report(db, org)

    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([
        "Name", "Email", "Joined", "Interviews started", "Interviews completed",
        "Average score", "Best score", "Average integrity", "Flagged interviews",
        "Last interview", "Interviews used", "Interviews remaining", "Interviews allowed",
    ])
    for r in report["students"]:
        w.writerow([_csv_safe(x) for x in (
            r["name"], r["email"], r["joined_at"], r["interview_count"], r["completed_count"],
            r["avg_score"], r["best_score"], r["avg_integrity"], r["flagged_count"],
            r["last_interview_at"], r["interviews_used"], r["interviews_remaining"], r["interviews_total"],
        )])

    safe_name = re.sub(r"[^A-Za-z0-9_-]+", "_", org.name).strip("_") or "organization"
    filename = f"{safe_name}_students_{datetime.utcnow():%Y-%m-%d}.csv"
    # utf-8-sig so Excel opens names with non-English characters correctly
    return Response(
        content=buf.getvalue().encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )