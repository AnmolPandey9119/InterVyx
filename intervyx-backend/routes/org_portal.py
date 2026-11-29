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
#   GET /org-portal/organizations/{id}/students/{user_id}/report   (full detail of ONE student)
#   GET /org-portal/organizations/{id}/overview      (compiled feedback of ALL students)
#   GET /org-portal/organizations/{id}/export.xlsx   (all students: summary, students, interviews, coding, aptitude)
#
# Student management (org admin adds / removes their own students):
#   GET    /org-portal/organizations/{id}/emails
#   POST   /org-portal/organizations/{id}/emails          {"emails": [...]}
#   DELETE /org-portal/organizations/{id}/emails/{entry_id}   (not registered yet)
#   DELETE /org-portal/organizations/{id}/students/{user_id}  (registered student)
#
# Tokens carry {"org_admin": True} and are rejected by every other
# route (student routes need user_id, admin routes need admin=True).
# ============================================================

import csv
import io
import json
import logging
from collections import Counter
import re
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from typing import List
from pydantic import BaseModel, EmailStr
from sqlalchemy.orm import Session

import config
from models.database import (
    get_db, Organization, OrganizationAdmin, OrganizationEmail, User,
    Interview, AptitudeAttempt, CodingAttempt, CodingSubmission, QuestionBank, to_utc_iso,
)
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
from routes.admin import (
    _student_track_record, _org_summary, _sorted_entries,
    _save_allowed_emails, _email_row, _drop_email_entry_for_user,
)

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


class OrgAddEmails(BaseModel):
    emails: List[str]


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
    # Same "since the student joined" window as the student report / overview,
    # so every number in the portal agrees.
    rows = [c["record"] for c in _collect(db, org)]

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
        "Name", "Organization email", "Personal email", "Joined", "Interviews started", "Interviews completed",
        "Average score", "Best score", "Average integrity", "Flagged interviews",
        "Last interview", "Interviews used", "Interviews remaining", "Interviews allowed",
    ])
    for r in report["students"]:
        w.writerow([_csv_safe(x) for x in (
            r["name"], r["org_email"], r["email"], r["joined_at"], r["interview_count"], r["completed_count"],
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


# ============================================================
# STUDENT MANAGEMENT (org admin adds / removes their own students)
# ============================================================
def _require_enabled(org: Organization):
    if not org.is_active:
        raise HTTPException(status_code=403, detail="This organization is disabled. Please contact Intervyx support.")


@router.get("/org-portal/organizations/{org_id}/emails")
async def org_list_emails(org_id: int, ctx: dict = Depends(get_current_org_admin)):
    """Every student email on this organization's list, with its status:
    invited (not registered yet) | pending_approval | approved | registered."""
    org = _own_org(ctx, org_id)
    return [_email_row(e) for e in _sorted_entries(org)]


@router.post("/org-portal/organizations/{org_id}/emails")
async def org_add_emails(
    org_id: int,
    payload: OrgAddEmails,
    ctx: dict = Depends(get_current_org_admin),
    db: Session = Depends(get_db),
):
    """Adds student emails. Those students can then register from the Intervyx
    login page (College / Organization tab). The seat limit is still enforced
    when they register; extra seats need Intervyx approval."""
    org = _own_org(ctx, org_id)
    _require_enabled(org)

    # HARD CAP: registered students + emails already added but not registered yet
    # (their seat is reserved) can never exceed max_students. Only Intervyx admin
    # can raise the limit.
    max_new = None
    if org.max_students is not None:
        reserved = db.query(OrganizationEmail).filter(
            OrganizationEmail.organization_id == org.id,
            OrganizationEmail.status.in_(("invited", "approved")),
        ).count()
        max_new = max(0, org.max_students - len(org.members) - reserved)
        if max_new == 0:
            raise HTTPException(
                status_code=400,
                detail=f"Your student limit ({org.max_students}) is full. Remove a student or a pending email to free a seat, or contact Intervyx to increase your limit.",
            )

    result = _save_allowed_emails(db, org, payload.emails, max_new=max_new)
    result["seats_left"] = None if max_new is None else max_new - len(result["added"])
    logger.info(f"Org portal {ctx['email']} added {len(result['added'])} emails to organization {org.id}")
    return result


@router.delete("/org-portal/organizations/{org_id}/emails/{entry_id}")
async def org_remove_email(
    org_id: int,
    entry_id: int,
    ctx: dict = Depends(get_current_org_admin),
    db: Session = Depends(get_db),
):
    """Removes an email whose student has not registered yet."""
    org = _own_org(ctx, org_id)
    _require_enabled(org)
    entry = db.query(OrganizationEmail).filter(
        OrganizationEmail.id == entry_id, OrganizationEmail.organization_id == org.id
    ).first()
    if not entry:
        raise HTTPException(status_code=404, detail="Email not found in this organization")
    if entry.status == "registered":
        raise HTTPException(
            status_code=400,
            detail="This student has already registered. Remove them from the students list instead.",
        )
    db.delete(entry)
    db.commit()
    return {"message": "Email removed"}


@router.delete("/org-portal/organizations/{org_id}/students/{user_id}")
async def org_remove_student(
    org_id: int,
    user_id: int,
    ctx: dict = Depends(get_current_org_admin),
    db: Session = Depends(get_db),
):
    """Removes a registered student from the organization. Their account and
    interview history are kept; they simply become an individual user and
    lose the organization's interview quota."""
    org = _own_org(ctx, org_id)
    _require_enabled(org)
    user = db.query(User).filter(User.id == user_id, User.organization_id == org.id).first()
    if not user:
        raise HTTPException(status_code=404, detail="Student not found in this organization")
    user.organization_id = None
    user.organization_joined_at = None
    _drop_email_entry_for_user(db, user)
    db.commit()
    logger.info(f"Org portal {ctx['email']} removed user {user_id} from organization {org.id}")
    return {"message": "Student removed from the organization."}



# ============================================================
# ONE STUDENT'S FULL REPORT (interviews + coding + aptitude + overall)
# Only activity since the student joined this organization is shown, so a
# student's earlier personal practice is never exposed to the college.
# ============================================================
def _loads(value, default):
    try:
        return json.loads(value) if value else default
    except (ValueError, TypeError):
        return default


def _avg(values, digits=1):
    values = [v for v in values if v is not None]
    return round(sum(values) / len(values), digits) if values else None


def _top(items, n=5):
    c = Counter(str(i).strip() for i in items if i and str(i).strip())
    return [{"text": t, "count": k} for t, k in c.most_common(n)]


def _interview_detail(i: Interview) -> dict:
    f = i.feedback
    d = {
        "id": i.id,
        "role": i.role,
        "difficulty": i.difficulty,
        "sector": i.sector,
        "government_domain": i.government_domain,
        "round": i.interview_round,
        "status": i.status,
        "overall_score": i.overall_score,
        "started_at": to_utc_iso(i.started_at),
        "completed_at": to_utc_iso(i.completed_at),
        "questions": [
            {"question": q.question_text, "answer": q.answer_text}
            for q in sorted(i.questions, key=lambda q: q.order_index)
        ],
        "feedback": None,
    }
    if f is not None:
        d["feedback"] = {
            "hiring_recommendation": f.hiring_recommendation,
            "summary": f.summary,
            "technical_score": f.technical_score,
            "soft_skills_score": f.soft_skills_score,
            "eye_contact_score": f.eye_contact_score,
            "confidence_score": f.confidence_score,
            "engagement_score": f.engagement_score,
            "strengths": _loads(f.strengths, []),
            "areas_to_improve": _loads(f.areas_to_improve, []),
            "next_steps": f.next_steps,
            "integrity_score": f.integrity_score,
            "integrity_verdict": f.integrity_verdict,
            "tab_switches": f.tab_switches,
            "window_switches": f.window_switches,
            "camera_unavailable": bool(f.camera_unavailable),
        }
    return d


def _aptitude_detail(db: Session, a: AptitudeAttempt) -> dict:
    ids = _loads(a.question_ids, [])
    answers = _loads(a.answers, {})
    qs = {q.id: q for q in db.query(QuestionBank).filter(QuestionBank.id.in_(ids)).all()} if ids else {}
    questions = []
    for qid in ids:
        q = qs.get(qid)
        if not q:
            continue
        opts = _loads(q.options, [])
        chosen = answers.get(str(qid))
        questions.append({
            "prompt": q.prompt,
            "topic": q.topic,
            "options": opts,
            "chosen_index": chosen,
            "correct_index": q.correct_index,
            "is_correct": chosen is not None and chosen == q.correct_index,
        })
    return {
        "id": a.id,
        "topic": a.topic,
        "difficulty": a.difficulty,
        "status": a.status,
        "total_questions": a.total_questions,
        "correct_count": a.correct_count,
        "score_percent": a.score_percent,
        "time_taken_seconds": a.time_taken_seconds,
        "started_at": to_utc_iso(a.started_at),
        "completed_at": to_utc_iso(a.completed_at),
        "questions": questions,
    }


def _coding_detail(db: Session, a: CodingAttempt) -> dict:
    ids = _loads(a.question_ids, [])
    qs = {q.id: q for q in db.query(QuestionBank).filter(QuestionBank.id.in_(ids)).all()} if ids else {}
    # Only the LATEST submission per question counts (same rule as scoring).
    latest = {}
    for sub in sorted(a.submissions, key=lambda x: x.created_at or datetime.min):
        latest[sub.question_id] = sub
    questions = []
    for qid in ids:
        q = qs.get(qid)
        sub = latest.get(qid)
        if not q:
            continue
        questions.append({
            "prompt": q.prompt,
            "topic": q.topic,
            "difficulty": q.difficulty,
            "attempted": sub is not None,
            "language": sub.language if sub else None,
            "passed_count": sub.passed_count if sub else 0,
            "total_count": sub.total_count if sub else 0,
            "is_solved": bool(sub.is_solved) if sub else False,
            "compile_error": (sub.compile_error or "")[:1000] if sub else None,
            "source_code": (sub.source_code or "")[:20000] if sub else None,
        })
    return {
        "id": a.id,
        "topic": a.topic,
        "difficulty": a.difficulty,
        "status": a.status,
        "total_questions": a.total_questions,
        "solved_count": a.solved_count,
        "score_percent": a.score_percent,
        "time_taken_seconds": a.time_taken_seconds,
        "started_at": to_utc_iso(a.started_at),
        "completed_at": to_utc_iso(a.completed_at),
        "questions": questions,
    }


def _overall_feedback(interviews, aptitude, coding) -> dict:
    """Plain, rule-based roll-up of everything the student did (no AI call)."""
    done = [i for i in interviews if i["status"] in ("completed", "cheating_terminated")]
    fbs = [i["feedback"] for i in done if i["feedback"]]
    strengths = [s for f in fbs for s in f["strengths"]]
    areas = [s for f in fbs for s in f["areas_to_improve"]]
    scored_apt = [a for a in aptitude if a["score_percent"] is not None]
    scored_cod = [c for c in coding if c["score_percent"] is not None]
    flagged = len([
        i for i in done
        if i["status"] == "cheating_terminated"
        or (i["feedback"] and i["feedback"]["integrity_verdict"] in ("Suspicious", "High Risk"))
    ])
    latest_rec = next((f["hiring_recommendation"] for f in fbs if f["hiring_recommendation"]), None)
    return {
        "interviews_completed": len(done),
        "interview_avg_score": _avg([i["overall_score"] for i in done]),
        "avg_technical": _avg([f["technical_score"] for f in fbs]),
        "avg_soft_skills": _avg([f["soft_skills_score"] for f in fbs]),
        "avg_confidence": _avg([f["confidence_score"] for f in fbs]),
        "avg_engagement": _avg([f["engagement_score"] for f in fbs]),
        "avg_integrity": _avg([f["integrity_score"] for f in fbs], 0),
        "flagged_interviews": flagged,
        "latest_hiring_recommendation": latest_rec,   # interviews are newest-first
        "top_strengths": _top(strengths),
        "top_areas_to_improve": _top(areas),
        "aptitude_tests_taken": len(scored_apt),
        "aptitude_avg_percent": _avg([a["score_percent"] for a in scored_apt]),
        "coding_rounds_taken": len(scored_cod),
        "coding_avg_percent": _avg([c["score_percent"] for c in scored_cod]),
        "coding_questions_solved": sum((c["solved_count"] or 0) for c in scored_cod),
    }


@router.get("/org-portal/organizations/{org_id}/students/{user_id}/report")
async def org_student_report(
    org_id: int,
    user_id: int,
    ctx: dict = Depends(get_current_org_admin),
    db: Session = Depends(get_db),
):
    org = _own_org(ctx, org_id)
    user = db.query(User).filter(User.id == user_id, User.organization_id == org.id).first()
    if not user:
        raise HTTPException(status_code=404, detail="Student not found in this organization")

    joined = user.organization_joined_at or org.starts_at
    since = max(org.starts_at, joined) if org.starts_at and joined else (joined or org.starts_at)

    def in_window(dt):
        return since is None or dt is None or dt >= since

    interviews = [
        _interview_detail(i)
        for i in sorted(user.interviews, key=lambda i: i.started_at or datetime.min, reverse=True)
        if i.status != "failed" and in_window(i.started_at)
    ]
    apt_rows = (db.query(AptitudeAttempt)
                .filter(AptitudeAttempt.user_id == user.id, AptitudeAttempt.status == "completed")
                .order_by(AptitudeAttempt.started_at.desc()).all())
    aptitude = [_aptitude_detail(db, a) for a in apt_rows if in_window(a.started_at)]
    cod_rows = (db.query(CodingAttempt)
                .filter(CodingAttempt.user_id == user.id, CodingAttempt.status == "completed")
                .order_by(CodingAttempt.started_at.desc()).all())
    coding = [_coding_detail(db, c) for c in cod_rows if in_window(c.started_at)]

    return {
        "student": _student_track_record(user, org_state(db, user)),
        "since": to_utc_iso(since) if since else None,
        "overall": _overall_feedback(interviews, aptitude, coding),
        "interviews": interviews,
        "aptitude": aptitude,
        "coding": coding,
    }



# ============================================================
# COMPILED FEEDBACK OF ALL STUDENTS + FULL EXCEL DOWNLOAD
# Same rule as the single-student report: only activity since each student
# joined the organization; failed sessions are ignored.
# ============================================================
def _collect(db: Session, org: Organization) -> list:
    """One dict per student with their in-window interviews / aptitude / coding rows."""
    members = sorted(org.members, key=lambda u: (u.name or "").lower())
    ids = [u.id for u in members]
    apt_by, cod_by = {}, {}
    if ids:
        for a in db.query(AptitudeAttempt).filter(
                AptitudeAttempt.user_id.in_(ids), AptitudeAttempt.status == "completed").all():
            apt_by.setdefault(a.user_id, []).append(a)
        for c in db.query(CodingAttempt).filter(
                CodingAttempt.user_id.in_(ids), CodingAttempt.status == "completed").all():
            cod_by.setdefault(c.user_id, []).append(c)

    out = []
    for u in members:
        joined = u.organization_joined_at or org.starts_at
        since = max(org.starts_at, joined) if org.starts_at and joined else (joined or org.starts_at)
        ok = lambda dt: since is None or dt is None or dt >= since
        in_window = sorted(
            [i for i in u.interviews if i.status != "failed" and ok(i.started_at)],
            key=lambda i: i.started_at or datetime.min)
        out.append({
            "user": u,
            "record": _student_track_record(u, org_state(db, u), interviews=in_window),
            "interviews": in_window,
            "apt": sorted([a for a in apt_by.get(u.id, []) if ok(a.started_at)], key=lambda a: a.started_at or datetime.min),
            "cod": sorted([c for c in cod_by.get(u.id, []) if ok(c.started_at)], key=lambda c: c.started_at or datetime.min),
        })
    return out


def _done(interviews):
    return [i for i in interviews if i.status in ("completed", "cheating_terminated")]


def _is_flagged(i: Interview) -> bool:
    v = (i.feedback.integrity_verdict or "") if i.feedback is not None else ""
    return i.status == "cheating_terminated" or v in ("Suspicious", "High Risk")


def _student_row(c: dict) -> dict:
    """Per-student numbers used by both the overview and the Excel 'Students' sheet."""
    done = _done(c["interviews"])
    fbs = [i.feedback for i in done if i.feedback is not None]
    apt = [a.score_percent for a in c["apt"] if a.score_percent is not None]
    cod = [x.score_percent for x in c["cod"] if x.score_percent is not None]
    return {
        "id": c["user"].id,
        "name": c["user"].name,
        "org_email": c["record"]["org_email"],
        "email": c["user"].email,
        "joined_at": c["record"]["joined_at"],
        "interviews_completed": len(done),
        "avg_score": _avg([i.overall_score for i in done]),
        "best_score": max([i.overall_score for i in done if i.overall_score is not None], default=None),
        "avg_technical": _avg([f.technical_score for f in fbs]),
        "avg_soft_skills": _avg([f.soft_skills_score for f in fbs]),
        "avg_integrity": _avg([f.integrity_score for f in fbs], 0),
        "flagged": len([i for i in done if _is_flagged(i)]),
        "aptitude_tests": len(apt),
        "aptitude_avg": _avg(apt),
        "coding_rounds": len(cod),
        "coding_avg": _avg(cod),
        "coding_solved": sum((x.solved_count or 0) for x in c["cod"] if x.score_percent is not None),
        "interviews_used": c["record"]["interviews_used"],
        "interviews_total": c["record"]["interviews_total"],
        "last_interview_at": c["record"]["last_interview_at"],
    }


_BANDS = [("0–39", 0, 40), ("40–59", 40, 60), ("60–79", 60, 80), ("80–100", 80, 101)]


def _compile_overview(collected: list) -> dict:
    rows = [_student_row(c) for c in collected]
    all_done = [i for c in collected for i in _done(c["interviews"])]
    fbs = [i.feedback for i in all_done if i.feedback is not None]

    apt = [a for c in collected for a in c["apt"] if a.score_percent is not None]
    cod = [x for c in collected for x in c["cod"] if x.score_percent is not None]

    scored = [r for r in rows if r["avg_score"] is not None]
    distribution = [
        {"band": label, "students": len([r for r in scored if lo <= r["avg_score"] < hi])}
        for label, lo, hi in _BANDS
    ]
    recs = Counter(f.hiring_recommendation.strip() for f in fbs if f.hiring_recommendation and f.hiring_recommendation.strip())

    roles = {}
    for i in all_done:
        roles.setdefault(i.role, []).append(i.overall_score)
    by_role = sorted(
        [{"role": r, "interviews": len(v), "avg_score": _avg(v)} for r, v in roles.items()],
        key=lambda x: -x["interviews"])[:6]

    ranked = sorted(scored, key=lambda r: -r["avg_score"])
    brief = lambda r, why=None: {"id": r["id"], "name": r["name"], "avg_score": r["avg_score"],
                                 "interviews_completed": r["interviews_completed"], "note": why}
    attention = []
    for r in rows:
        if r["interviews_completed"] == 0:
            attention.append(brief(r, "Has not completed an interview"))
        elif r["flagged"]:
            attention.append(brief(r, f"{r['flagged']} flagged interview(s)"))
        elif r["avg_score"] is not None and r["avg_score"] < 40:
            attention.append(brief(r, "Average score below 40"))

    return {
        "students_total": len(rows),
        "students_active": len([r for r in rows if r["interviews_completed"] > 0]),
        "students_not_started": len([r for r in rows if r["interviews_completed"] == 0]),
        "interviews_completed": len(all_done),
        "avg_interview_score": _avg([i.overall_score for i in all_done]),
        "avg_technical": _avg([f.technical_score for f in fbs]),
        "avg_soft_skills": _avg([f.soft_skills_score for f in fbs]),
        "avg_confidence": _avg([f.confidence_score for f in fbs]),
        "avg_engagement": _avg([f.engagement_score for f in fbs]),
        "avg_integrity": _avg([f.integrity_score for f in fbs], 0),
        "flagged_students": len([r for r in rows if r["flagged"]]),
        "aptitude_tests_taken": len(apt),
        "aptitude_students": len({a.user_id for a in apt}),
        "aptitude_avg_percent": _avg([a.score_percent for a in apt]),
        "coding_rounds_taken": len(cod),
        "coding_students": len({x.user_id for x in cod}),
        "coding_avg_percent": _avg([x.score_percent for x in cod]),
        "coding_questions_solved": sum((x.solved_count or 0) for x in cod),
        "score_distribution": distribution,
        "recommendations": [{"text": t, "count": n} for t, n in recs.most_common()],
        "top_strengths": _top([s for f in fbs for s in _loads(f.strengths, [])], 6),
        "top_areas_to_improve": _top([s for f in fbs for s in _loads(f.areas_to_improve, [])], 6),
        "by_role": by_role,
        "top_performers": [brief(r) for r in ranked[:5]],
        "needs_attention": attention[:15],
        "needs_attention_total": len(attention),
    }


@router.get("/org-portal/organizations/{org_id}/overview")
async def org_overview(org_id: int, ctx: dict = Depends(get_current_org_admin), db: Session = Depends(get_db)):
    org = _own_org(ctx, org_id)
    return _compile_overview(_collect(db, org))


# ---------------- Excel export ----------------
def _cell(ws, row):
    """Append a row; text starting with '=' is stored as TEXT so a student
    named '=HYPERLINK(...)' can never run as a formula."""
    ws.append(list(row))
    for c in ws[ws.max_row]:
        if isinstance(c.value, str) and c.value[:1] in ("=", "+", "-", "@"):
            c.data_type = "s"
            c.quotePrefix = True


def _dt(d):
    return d.strftime("%Y-%m-%d %H:%M") if d else None


def _iso_short(v):
    """'2026-11-23T17:24:54+00:00' -> '2026-11-23 17:24' (UTC)."""
    return v[:16].replace("T", " ") if v else None


@router.get("/org-portal/organizations/{org_id}/export.xlsx")
async def org_export_xlsx(org_id: int, ctx: dict = Depends(get_current_org_admin), db: Session = Depends(get_db)):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter

    org = _own_org(ctx, org_id)
    collected = _collect(db, org)
    ov = _compile_overview(collected)
    rows = [_student_row(c) for c in collected]

    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    _cell(ws, ["Organization", org.name])
    _cell(ws, ["Report generated (UTC)", _dt(datetime.utcnow())])
    _cell(ws, [])
    for label, key in [
        ("Students", "students_total"), ("Students who completed an interview", "students_active"),
        ("Students not started", "students_not_started"), ("Interviews completed", "interviews_completed"),
        ("Average interview score", "avg_interview_score"), ("Average technical", "avg_technical"),
        ("Average soft skills", "avg_soft_skills"), ("Average confidence", "avg_confidence"),
        ("Average engagement", "avg_engagement"), ("Average integrity %", "avg_integrity"),
        ("Students with flagged interviews", "flagged_students"),
        ("Aptitude tests taken", "aptitude_tests_taken"), ("Aptitude average %", "aptitude_avg_percent"),
        ("Coding rounds taken", "coding_rounds_taken"), ("Coding average %", "coding_avg_percent"),
        ("Coding questions solved", "coding_questions_solved"),
    ]:
        _cell(ws, [label, ov[key]])
    _cell(ws, [])
    _cell(ws, ["Score distribution (by student average)", "Students"])
    for d in ov["score_distribution"]:
        _cell(ws, [d["band"], d["students"]])
    _cell(ws, [])
    _cell(ws, ["Most common strengths", "Times mentioned"])
    for t in ov["top_strengths"]:
        _cell(ws, [t["text"], t["count"]])
    _cell(ws, [])
    _cell(ws, ["Most common areas to improve", "Times mentioned"])
    for t in ov["top_areas_to_improve"]:
        _cell(ws, [t["text"], t["count"]])
    ws.column_dimensions["A"].width = 44
    ws.column_dimensions["B"].width = 40
    ws["A1"].font = Font(bold=True)

    def sheet(title, header, data_rows, widths=None):
        sh = wb.create_sheet(title)
        sh.append(header)
        for c in sh[1]:
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = PatternFill("solid", fgColor="0B2A5B")
            c.alignment = Alignment(wrap_text=True, vertical="center")
        for r in data_rows:
            _cell(sh, r)
        sh.freeze_panes = "A2"
        for n, h in enumerate(header, 1):
            sh.column_dimensions[get_column_letter(n)].width = (widths or {}).get(h, max(12, min(34, len(h) + 4)))
        if data_rows:
            sh.auto_filter.ref = sh.dimensions
        return sh

    sheet("Students",
          ["Name", "Organization email", "Personal email", "Joined (UTC)", "Interviews completed", "Avg interview score",
           "Best score", "Avg technical", "Avg soft skills", "Avg integrity %", "Flagged interviews",
           "Aptitude tests", "Aptitude avg %", "Coding rounds", "Coding avg %", "Coding questions solved",
           "Interviews used", "Interviews allowed", "Last interview (UTC)"],
          [[r["name"], r["org_email"], r["email"], _iso_short(r["joined_at"]), r["interviews_completed"], r["avg_score"],
            r["best_score"], r["avg_technical"], r["avg_soft_skills"], r["avg_integrity"], r["flagged"],
            r["aptitude_tests"], r["aptitude_avg"], r["coding_rounds"], r["coding_avg"], r["coding_solved"],
            r["interviews_used"], r["interviews_total"], _iso_short(r["last_interview_at"])] for r in rows],
          {"Name": 26, "Organization email": 30, "Personal email": 30, "Joined (UTC)": 20, "Last interview (UTC)": 20})

    iv_rows, apt_rows, cod_rows = [], [], []
    for c in collected:
        name, em = c["user"].name, c["record"]["org_email"]
        for i in c["interviews"]:
            if i.status not in ("completed", "cheating_terminated"):
                continue
            f = i.feedback
            iv_rows.append([
                name, em, _dt(i.started_at), i.role, i.difficulty, i.interview_round, i.status, i.overall_score,
                f.technical_score if f else None, f.soft_skills_score if f else None,
                f.confidence_score if f else None, f.engagement_score if f else None, f.eye_contact_score if f else None,
                f.integrity_score if f else None, f.integrity_verdict if f else None,
                f.tab_switches if f else None, f.window_switches if f else None,
                f.hiring_recommendation if f else None, f.summary if f else None,
                "; ".join(_loads(f.strengths, [])) if f else None,
                "; ".join(_loads(f.areas_to_improve, [])) if f else None,
                f.next_steps if f else None,
            ])
        for a in c["apt"]:
            apt_rows.append([name, em, _dt(a.started_at), a.topic or "Mixed", a.difficulty or "Mixed",
                             a.total_questions, a.correct_count, a.score_percent, a.time_taken_seconds])
        for x in c["cod"]:
            cod_rows.append([name, em, _dt(x.started_at), x.topic or "Mixed", x.difficulty or "Mixed",
                             x.total_questions, x.solved_count, x.score_percent, x.time_taken_seconds])

    sheet("Interviews",
          ["Student", "Organization email", "Date (UTC)", "Role", "Difficulty", "Round", "Status", "Overall score",
           "Technical", "Soft skills", "Confidence", "Engagement", "Eye contact", "Integrity %", "Integrity verdict",
           "Tab switches", "Window switches", "Hiring recommendation", "Summary", "Strengths", "Areas to improve", "Next steps"],
          iv_rows, {"Student": 24, "Organization email": 30, "Date (UTC)": 18, "Summary": 60, "Strengths": 40,
                    "Areas to improve": 40, "Next steps": 40, "Role": 22})
    sheet("Aptitude tests",
          ["Student", "Organization email", "Date (UTC)", "Topic", "Difficulty", "Questions", "Correct", "Score %", "Time (sec)"],
          apt_rows, {"Student": 24, "Organization email": 30, "Date (UTC)": 18})
    sheet("Coding rounds",
          ["Student", "Organization email", "Date (UTC)", "Topic", "Difficulty", "Questions", "Solved", "Score %", "Time (sec)"],
          cod_rows, {"Student": 24, "Organization email": 30, "Date (UTC)": 18})

    buf = io.BytesIO()
    wb.save(buf)
    safe_name = re.sub(r"[^A-Za-z0-9_-]+", "_", org.name).strip("_") or "organization"
    filename = f"{safe_name}_full_report_{datetime.utcnow():%Y-%m-%d}.xlsx"
    return Response(
        content=buf.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )