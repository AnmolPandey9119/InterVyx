# ============================================================
# Admin Routes
# File: routes/admin.py
#
# A single pre-provisioned admin account (no self-registration —
# credentials come from ADMIN_USERNAME / ADMIN_PASSWORD_HASH env
# vars). Every route below except /admin/login requires a valid
# admin JWT (separate token type from normal user tokens — it
# carries {"admin": True} and a normal user token will NOT work
# here, and vice versa).
#
# Covers full CRUD on:
#   - Users
#   - Organizations (organization plan — admin-only; students are grouped
#     under their organization, everyone else is an "individual")
#   - Interviews
#   - Interview questions/answers
#   - Feedback
# ============================================================

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy import func
from sqlalchemy.orm import Session, object_session
from datetime import timedelta, datetime, date
from typing import Optional
import logging
import re
from pydantic import BaseModel

import config
from models.database import get_db, User, Interview, InterviewQuestion, Feedback, SiteVisit, Transaction, Organization, OrganizationEmail, OrganizationAdmin, Coupon, ManualRevenueEntry, to_utc_iso
from models.plans import get_access, org_state, DEFAULT_ORG_INTERVIEWS_PER_STUDENT
from models.email_utils import canonicalize_email
from routes.email_Service import send_org_approval_email
from models.rate_limiter import is_limited, record_failure, clear, get_client_ip, format_retry_after
from models.auth_utils import (
    hash_password, verify_password, create_access_token, decode_access_token,
    validate_password_strength,
)
from models.schemas import (
    AdminLogin, AdminToken,
    AdminUserUpdate, AdminInterviewUpdate,
    AdminQuestionUpdate, AdminFeedbackUpdate,
    AdminOrganizationCreate, AdminOrganizationUpdate, AdminAssignStudents, AdminUserOrganization,
    AdminOrganizationEmails,
)

logger = logging.getLogger(__name__)
router = APIRouter()
security = HTTPBearer()


# ============================================================
# DEPENDENCY: verify the caller holds a valid ADMIN token
# ============================================================
def get_current_admin(credentials: HTTPAuthorizationCredentials = Depends(security)) -> dict:
    payload = decode_access_token(credentials.credentials)
    if not payload or not payload.get("admin"):
        raise HTTPException(status_code=401, detail="Invalid or expired admin session")
    return payload


# ============================================================
# LOGIN
# ============================================================
@router.post("/admin/login", response_model=AdminToken)
async def admin_login(payload: AdminLogin, request: Request):
    if not config.ADMIN_USERNAME or not config.ADMIN_PASSWORD_HASH:
        raise HTTPException(
            status_code=503,
            detail="Admin login is not configured on the server. Set ADMIN_USERNAME and ADMIN_PASSWORD_HASH.",
        )

    ip = get_client_ip(request)
    ip_key = f"admin_login_ip:{ip}"

    # Tighter than the regular user login limiter — this is a single,
    # high-privilege account, so there's no legitimate reason for anywhere
    # near this many attempts from one IP in 15 minutes.
    limited, retry_after = is_limited(ip_key, max_attempts=5, window_seconds=900)
    if limited:
        logger.warning(f"Admin login rate-limited for IP {ip}")
        raise HTTPException(
            status_code=429,
            detail=f"Too many login attempts. Please try again in {format_retry_after(retry_after)}."
        )

    valid_username = payload.username == config.ADMIN_USERNAME
    valid_password = verify_password(payload.password, config.ADMIN_PASSWORD_HASH)

    if not valid_username or not valid_password:
        record_failure(ip_key, window_seconds=900)
        logger.warning(f"Failed admin login attempt (username tried: {payload.username})")
        raise HTTPException(status_code=401, detail="Invalid admin credentials")

    clear(ip_key)
    token = create_access_token(
        data={"admin": True, "sub": payload.username},
        expires_delta=timedelta(minutes=config.ADMIN_TOKEN_EXPIRE_MINUTES),
    )
    logger.info("Admin logged in")
    return AdminToken(access_token=token)


# ============================================================
# DASHBOARD STATS
# ============================================================
@router.get("/admin/stats")
async def get_stats(db: Session = Depends(get_db), _admin=Depends(get_current_admin)):
    visit_row = db.query(SiteVisit).first()

    # Real AI token usage (recorded by /api/chat). Only interviews that have
    # data count towards the average, so old rows don't drag it down.
    tok_in, tok_out, tracked = db.query(
        func.coalesce(func.sum(Interview.ai_input_tokens), 0),
        func.coalesce(func.sum(Interview.ai_output_tokens), 0),
        func.count(Interview.id),
    ).filter(
        (func.coalesce(Interview.ai_input_tokens, 0) + func.coalesce(Interview.ai_output_tokens, 0)) > 0
    ).one()
    tok_in, tok_out, tracked = int(tok_in), int(tok_out), int(tracked)

    return {
        "ai_input_tokens_total": tok_in,
        "ai_output_tokens_total": tok_out,
        "interviews_with_token_data": tracked,
        "avg_ai_input_tokens_per_interview": round(tok_in / tracked) if tracked else 0,
        "avg_ai_output_tokens_per_interview": round(tok_out / tracked) if tracked else 0,
        "total_users": db.query(User).count(),
        "total_interviews": db.query(Interview).count(),
        "completed_interviews": db.query(Interview).filter(Interview.status == "completed").count(),
        "verified_users": db.query(User).filter(User.is_verified == True).count(),  # noqa: E712
        "premium_users": db.query(User).filter(User.subscription_active_until > datetime.utcnow()).count(),
        "total_organizations": db.query(Organization).count(),
        "organization_students": db.query(User).filter(User.organization_id.isnot(None)).count(),
        "individual_users": db.query(User).filter(User.organization_id.is_(None)).count(),
        "pending_registration_requests": db.query(OrganizationEmail).filter(OrganizationEmail.status == "pending_approval").count(),
        "private_interviews": db.query(Interview).filter(Interview.sector == "private").count(),
        "government_interviews": db.query(Interview).filter(Interview.sector == "government").count(),
        "total_visitors": visit_row.total_visits if visit_row else 0,
    }


@router.get("/admin/government-domains")
async def list_government_domains(db: Session = Depends(get_db), _admin=Depends(get_current_admin)):
    """Distinct government_domain values in use, for building a category filter dropdown."""
    rows = (
        db.query(Interview.government_domain)
        .filter(Interview.sector == "government", Interview.government_domain.isnot(None))
        .distinct()
        .all()
    )
    return sorted({r[0] for r in rows if r[0]})


# ============================================================
# USERS — list / detail / update / delete
# ============================================================
def _user_serial_map(db: Session) -> dict:
    """Maps real user.id -> stable 1,2,3... serial number, oldest-first.

    Computed fresh on every request (not stored in the DB), so when a user
    is deleted, everyone registered after them automatically shifts up by
    one the next time this is computed. This is the SAME numbering shown
    as `serial_no` in the Users tab, so it can be reused anywhere a user
    needs to be referenced by a human-friendly, gap-free number (e.g. the
    "User S.No." column on the Interviews tab) instead of the raw,
    permanent database primary key.
    """
    users = db.query(User).order_by(User.id.asc()).all()
    return {u.id: idx for idx, u in enumerate(users, start=1)}


def _interview_serial_map(db: Session) -> dict:
    """Maps real interview.id -> stable 1,2,3... serial number, oldest-first.

    Same idea as `_user_serial_map`, but for interviews. It's computed over
    ALL interviews (ignoring any sector/domain filter) so a given
    interview's serial number stays the same no matter how the list is
    currently filtered or sorted for display.
    """
    interviews = db.query(Interview).order_by(Interview.id.asc()).all()
    return {i.id: idx for idx, i in enumerate(interviews, start=1)}


def _latest_transaction_map(db: Session) -> dict:
    """user_id -> that user's most recent Transaction row.

    One query for the whole user list, instead of a per-user query in a
    loop — same batching pattern as _user_serial_map/_interview_serial_map
    above.
    """
    txns = db.query(Transaction).order_by(Transaction.created_at.desc()).all()
    latest = {}
    for t in txns:
        if t.user_id not in latest:  # first time we see this user = most recent, since already sorted desc
            latest[t.user_id] = t
    return latest


def _membership_info(user: User, latest_txn: Transaction = None) -> dict:
    """Derives current membership status from subscription_plan/subscription_active_until,
    plus when the current/most recent plan was actually purchased (from Transaction).

    membership_status is one of:
      "active"  — subscription_plan is set AND subscription_active_until is in the future
      "expired" — subscription_plan is set but subscription_active_until has passed
                  (someone who WAS a paying member, distinct from someone who never paid)
      "never"   — subscription_plan was never set at all

    "active" only requires BOTH a plan AND a still-future active_until — mirrors
    the same check the public dashboard uses to decide whether to show the gold crown.
    """
    is_active = bool(
        user.subscription_plan
        and user.subscription_active_until
        and user.subscription_active_until > datetime.utcnow()
    )

    if user.subscription_plan and user.subscription_active_until:
        membership_status = "active" if is_active else "expired"
    else:
        membership_status = "never"

    return {
        "is_premium": is_active,
        "membership_status": membership_status,
        "subscription_plan": user.subscription_plan,
        "subscription_active_until": to_utc_iso(user.subscription_active_until),
        # When the current (or most recently held) plan was actually
        # bought — each purchase resets active_until to "now + plan days"
        # at the moment of payment, so the latest transaction's
        # created_at IS the start of the current/last active window.
        "membership_started_at": to_utc_iso(latest_txn.created_at) if latest_txn else None,
    }


@router.get("/admin/users")
async def list_users(db: Session = Depends(get_db), _admin=Depends(get_current_admin)):
    # Ordered oldest-first so serial_no reflects registration order: 1, 2, 3, ...
    # `id` (the real, permanent database primary key) is kept separate and
    # unchanged — it's what edit/delete actions actually use under the hood.
    users = db.query(User).order_by(User.id.asc()).all()
    latest_txns = _latest_transaction_map(db)
    return [
        {
            "serial_no": idx,
            "id": u.id,
            "name": u.name,
            "email": u.email,
            "is_verified": u.is_verified,
            "created_at": to_utc_iso(u.created_at),
            "interview_count": len(u.interviews),
            "account_type": "organization" if u.organization_id else "individual",
            "organization_id": u.organization_id,
            "organization_name": u.organization.name if u.organization else None,
            **_membership_info(u, latest_txns.get(u.id)),
        }
        for idx, u in enumerate(users, start=1)
    ]


@router.get("/admin/users/{user_id}")
async def get_user(user_id: int, db: Session = Depends(get_db), _admin=Depends(get_current_admin)):
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    interview_serial_map = _interview_serial_map(db)
    transactions = (
        db.query(Transaction)
        .filter(Transaction.user_id == user.id)
        .order_by(Transaction.created_at.desc())
        .all()
    )

    return {
        "id": user.id,
        "serial_no": _user_serial_map(db).get(user.id),
        "name": user.name,
        "email": user.email,
        "is_verified": user.is_verified,
        "created_at": to_utc_iso(user.created_at),
        **_membership_info(user, transactions[0] if transactions else None),
        "account_type": "organization" if user.organization_id else "individual",
        "organization_id": user.organization_id,
        "organization_name": user.organization.name if user.organization else None,
        "access": _access_summary(db, user),
        "transactions": [
            {
                "id": t.id,
                "plan": t.plan,
                "interviews_granted": t.interviews_granted,
                "amount_paise": t.amount_paise,
                "currency": t.currency,
                "status": t.status,
                "active_until": to_utc_iso(t.active_until),
                "created_at": to_utc_iso(t.created_at),
                "razorpay_payment_id": t.razorpay_payment_id,
            }
            for t in transactions
        ],
        "interviews": [
            _serialize_interview(i, include_details=False, serial_no=interview_serial_map.get(i.id))
            for i in user.interviews
        ],
    }


@router.put("/admin/users/{user_id}")
async def update_user(
    user_id: int,
    payload: AdminUserUpdate,
    db: Session = Depends(get_db),
    _admin=Depends(get_current_admin),
):
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    if payload.email is not None:
        new_email = canonicalize_email(payload.email)
        if new_email != user.email:
            clash = db.query(User).filter(User.email == new_email, User.id != user_id).first()
            if clash:
                raise HTTPException(status_code=400, detail="Another account already uses that email")
            # The new email must not be reserved in some college's whitelist
            # (except by this very student's own entry).
            reserved = db.query(OrganizationEmail).filter(
                OrganizationEmail.email == new_email,
                (OrganizationEmail.user_id.is_(None)) | (OrganizationEmail.user_id != user.id),
            ).first()
            if reserved:
                raise HTTPException(
                    status_code=400,
                    detail="That email is saved in a college's allowed-emails list. Remove it there first.",
                )
            # Keep the college whitelist row in sync, otherwise the old email
            # stays locked and the student's row points at a stale address.
            db.query(OrganizationEmail).filter(OrganizationEmail.user_id == user.id).update(
                {"email": new_email}, synchronize_session=False
            )
            user.email = new_email

    if payload.name is not None:
        user.name = payload.name
    if payload.is_verified is not None:
        user.is_verified = payload.is_verified
    if payload.new_password:
        is_valid, error = validate_password_strength(payload.new_password)
        if not is_valid:
            raise HTTPException(status_code=400, detail=error)
        user.password_hash = hash_password(payload.new_password)

    db.commit()
    db.refresh(user)
    logger.info(f"Admin updated user {user.id}")
    return {"message": "User updated", "id": user.id}


@router.delete("/admin/users/{user_id}")
async def delete_user(user_id: int, db: Session = Depends(get_db), _admin=Depends(get_current_admin)):
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    # A deleted organization student's email goes back to "invited" so they
    # can sign up again later (their whitelist row must not point at a dead user).
    db.query(OrganizationEmail).filter(OrganizationEmail.user_id == user.id).update(
        {"user_id": None, "status": "invited", "registered_at": None}, synchronize_session=False
    )
    db.delete(user)  # cascades to interviews -> questions/feedback (see relationship() cascade config)
    db.commit()
    logger.info(f"Admin deleted user {user_id}")
    return {"message": "User and all related data deleted"}


# ============================================================
# ORGANIZATIONS — the "organizational plan" (admin-only)
#
# Students never buy or join an organization themselves. The admin:
#   1. creates an organization (name, interviews per student, validity),
#   2. assigns existing student accounts to it (by email),
#   3. can see every organization's students as a group, while users
#      who belong to no organization stay "individual", exactly as before.
# A student's interviews are covered by the organization plan until the
# organization's validity ends or the student uses up their quota
# (rules live in models/plans.py).
# ============================================================
def _access_summary(db: Session, user: User) -> dict:
    """Compact version of models/plans.get_access() for admin screens."""
    a = get_access(db, user)
    return {
        "source": a["source"],
        "can_start": a["can_start"],
        "remaining": a["remaining"],
        "total": a["total"],
        "used": a["used"],
        "blocked_reason": a["blocked_reason"],
        "free_remaining": a["free"]["remaining"],
    }


def _naive_utc(dt: datetime) -> datetime:
    """DB stores naive-UTC datetimes; convert anything tz-aware first."""
    if dt.tzinfo is not None:
        from datetime import timezone
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _portal_login_status(org: Organization) -> dict:
    """Has this college's admin set a password / opened the Organization Portal?
    portal_status: not_set_up -> no password yet
                   set_up     -> password set, never logged in
                   active     -> has logged in at least once"""
    out = {"portal_status": "not_set_up", "portal_setup_at": None, "portal_last_login_at": None}
    db = object_session(org)
    if db is None or not org.contact_email:
        return out
    account = db.query(OrganizationAdmin).filter(
        OrganizationAdmin.email == canonicalize_email(org.contact_email)
    ).first()
    if not account:
        return out
    out["portal_setup_at"] = to_utc_iso(account.created_at)
    out["portal_last_login_at"] = to_utc_iso(account.last_login_at)
    out["portal_status"] = "active" if account.last_login_at else "set_up"
    return out


def _org_summary(org: Organization, member_count: int) -> dict:
    now = datetime.utcnow()
    is_live = bool(org.is_active and org.active_until and org.active_until > now)
    if not org.is_active:
        status = "disabled"
    elif is_live:
        status = "active"
    else:
        status = "expired"
    return {
        "id": org.id,
        "name": org.name,
        "interviews_per_student": org.interviews_per_student,
        "starts_at": to_utc_iso(org.starts_at),
        "active_until": to_utc_iso(org.active_until),
        "is_active": org.is_active,
        "status": status,
        "max_students": org.max_students,
        "student_count": member_count,
        "allowed_email_count": len(org.allowed_emails),
        "pending_requests": len([e for e in org.allowed_emails if e.status == "pending_approval"]),
        "contact_name": org.contact_name,
        "contact_email": org.contact_email,
        "notes": org.notes,
        "created_at": to_utc_iso(org.created_at),
        **_portal_login_status(org),
    }


def _email_row(e: OrganizationEmail) -> dict:
    return {
        "id": e.id,
        "email": e.email,
        "status": e.status,           # invited | pending_approval | approved | registered
        "user_id": e.user_id,
        "requested_at": to_utc_iso(e.requested_at),
        "approved_at": to_utc_iso(e.approved_at),
        "registered_at": to_utc_iso(e.registered_at),
        "created_at": to_utc_iso(e.created_at),
    }


_STATUS_ORDER = {"pending_approval": 0, "approved": 1, "invited": 2, "registered": 3}


def _sorted_entries(org: Organization):
    return sorted(org.allowed_emails, key=lambda e: (_STATUS_ORDER.get(e.status, 9), e.email))


def _drop_email_entry_for_user(db: Session, user: User):
    """When a student leaves an organization their whitelist entry goes too,
    otherwise the email would stay locked to the old college."""
    db.query(OrganizationEmail).filter(
        (OrganizationEmail.user_id == user.id) | (OrganizationEmail.email == user.email)
    ).delete(synchronize_session=False)


def _mark_registered_entry(db: Session, org: Organization, user: User):
    """Keeps the whitelist in sync when the admin assigns an existing
    account to an organization by hand."""
    entry = db.query(OrganizationEmail).filter(OrganizationEmail.email == user.email).first()
    now = datetime.utcnow()
    if entry is None:
        db.add(OrganizationEmail(
            organization_id=org.id, email=user.email, status="registered",
            user_id=user.id, registered_at=now,
        ))
    elif entry.organization_id == org.id:
        entry.status = "registered"
        entry.user_id = user.id
        entry.registered_at = now


def _student_track_record(u: User, state, interviews=None) -> dict:
    """One student's track record for the organization review table.
    Only finished interviews with a score count towards averages; 'failed'
    sessions (tab closed, network drop...) are not the student's fault and
    are ignored. An interview is 'flagged' when it was terminated for
    cheating or its integrity verdict is Suspicious / High Risk."""
    valid = [i for i in (u.interviews if interviews is None else interviews) if i.status != "failed"]
    done = [i for i in valid if i.status in ("completed", "cheating_terminated")]
    scores = [i.overall_score for i in done if i.overall_score is not None]
    integ = [i.feedback.integrity_score for i in done
             if i.feedback is not None and i.feedback.integrity_score is not None]
    flagged = 0
    for i in done:
        verdict = (i.feedback.integrity_verdict or "") if i.feedback is not None else ""
        if i.status == "cheating_terminated" or verdict in ("Suspicious", "High Risk"):
            flagged += 1
    last_dt = max((i.completed_at or i.started_at for i in valid if (i.completed_at or i.started_at)), default=None)
    return {
        "id": u.id,
        "name": u.name,
        "email": u.email,
        "org_email": u.org_email or u.email,
        "is_verified": u.is_verified,
        "joined_at": to_utc_iso(u.organization_joined_at),
        "interview_count": len(valid),
        "completed_count": len(done),
        "avg_score": round(sum(scores) / len(scores), 1) if scores else None,
        "best_score": round(max(scores), 1) if scores else None,
        "avg_integrity": round(sum(integ) / len(integ)) if integ else None,
        "flagged_count": flagged,
        "last_interview_at": to_utc_iso(last_dt) if last_dt else None,
        "interviews_used": state["used"] if state else 0,
        "interviews_remaining": state["remaining"] if state else 0,
        "interviews_total": state["total"] if state else 0,
    }


@router.get("/admin/organizations")
async def list_organizations(db: Session = Depends(get_db), _admin=Depends(get_current_admin)):
    orgs = db.query(Organization).order_by(Organization.created_at.desc()).all()
    return [_org_summary(o, len(o.members)) for o in orgs]


@router.post("/admin/organizations")
async def create_organization(
    payload: AdminOrganizationCreate,
    db: Session = Depends(get_db),
    _admin=Depends(get_current_admin),
):
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Organization name is required")
    if db.query(Organization).filter(Organization.name == name).first():
        raise HTTPException(status_code=400, detail="An organization with this name already exists")

    per_student = payload.interviews_per_student or DEFAULT_ORG_INTERVIEWS_PER_STUDENT
    if per_student < 1:
        raise HTTPException(status_code=400, detail="Interviews per student must be at least 1")
    if payload.valid_days < 1:
        raise HTTPException(status_code=400, detail="Validity must be at least 1 day")
    if payload.max_students is not None and payload.max_students < 1:
        raise HTTPException(status_code=400, detail="Student limit must be at least 1")

    now = datetime.utcnow()
    org = Organization(
        name=name,
        interviews_per_student=per_student,
        starts_at=now,
        active_until=now + timedelta(days=payload.valid_days),
        is_active=True,
        max_students=payload.max_students,
        contact_name=(payload.contact_name or "").strip() or None,
        contact_email=(payload.contact_email or "").strip() or None,
        notes=(payload.notes or "").strip() or None,
    )
    db.add(org)
    db.commit()
    db.refresh(org)
    logger.info(f"Admin created organization {org.id} ({org.name})")
    return _org_summary(org, 0)


@router.get("/admin/organizations/{org_id}")
async def get_organization(org_id: int, db: Session = Depends(get_db), _admin=Depends(get_current_admin)):
    org = db.query(Organization).filter(Organization.id == org_id).first()
    if not org:
        raise HTTPException(status_code=404, detail="Organization not found")

    students = sorted(org.members, key=lambda u: (u.name or "").lower())
    student_rows = []
    for u in students:
        state = org_state(db, u)
        student_rows.append(_student_track_record(u, state))

    # College-level summary, so the admin can review the whole batch at a glance.
    scored = [r["avg_score"] for r in student_rows if r["avg_score"] is not None]
    summary = {
        "students_total": len(student_rows),
        "students_active": len([r for r in student_rows if r["completed_count"] > 0]),
        "students_not_started": len([r for r in student_rows if r["completed_count"] == 0]),
        "interviews_completed": sum(r["completed_count"] for r in student_rows),
        "avg_score": round(sum(scored) / len(scored), 1) if scored else None,
        "flagged_students": len([r for r in student_rows if r["flagged_count"] > 0]),
    }

    return {
        **_org_summary(org, len(students)),
        "students": student_rows,
        "track_summary": summary,
        "allowed_emails": [_email_row(e) for e in _sorted_entries(org)],
    }


@router.put("/admin/organizations/{org_id}")
async def update_organization(
    org_id: int,
    payload: AdminOrganizationUpdate,
    db: Session = Depends(get_db),
    _admin=Depends(get_current_admin),
):
    org = db.query(Organization).filter(Organization.id == org_id).first()
    if not org:
        raise HTTPException(status_code=404, detail="Organization not found")

    if payload.name is not None:
        name = payload.name.strip()
        if not name:
            raise HTTPException(status_code=400, detail="Organization name cannot be empty")
        clash = db.query(Organization).filter(Organization.name == name, Organization.id != org_id).first()
        if clash:
            raise HTTPException(status_code=400, detail="Another organization already uses that name")
        org.name = name

    if payload.interviews_per_student is not None:
        if payload.interviews_per_student < 1:
            raise HTTPException(status_code=400, detail="Interviews per student must be at least 1")
        org.interviews_per_student = payload.interviews_per_student

    if payload.unlimited_students:
        org.max_students = None
    elif payload.max_students is not None:
        if payload.max_students < 1:
            raise HTTPException(status_code=400, detail="Student limit must be at least 1")
        if payload.max_students < len(org.members):
            raise HTTPException(
                status_code=400,
                detail=f"This organization already has {len(org.members)} students — the limit can't be lower than that.",
            )
        org.max_students = payload.max_students

    now = datetime.utcnow()
    if payload.active_until is not None:
        org.active_until = _naive_utc(payload.active_until)
    elif payload.extend_days:
        base = org.active_until if (org.active_until and org.active_until > now) else now
        org.active_until = base + timedelta(days=payload.extend_days)

    if payload.reset_quota:
        # New term: everyone's used-count restarts from today.
        org.starts_at = now

    if payload.is_active is not None:
        org.is_active = payload.is_active
    if payload.contact_name is not None:
        org.contact_name = payload.contact_name.strip() or None
    if payload.contact_email is not None:
        org.contact_email = payload.contact_email.strip() or None
    if payload.notes is not None:
        org.notes = payload.notes.strip() or None

    db.commit()
    db.refresh(org)
    logger.info(f"Admin updated organization {org.id}")
    return _org_summary(org, len(org.members))


@router.delete("/admin/organizations/{org_id}")
async def delete_organization(org_id: int, db: Session = Depends(get_db), _admin=Depends(get_current_admin)):
    org = db.query(Organization).filter(Organization.id == org_id).first()
    if not org:
        raise HTTPException(status_code=404, detail="Organization not found")

    # Students are NOT deleted — they simply become individual users again.
    detached = 0
    for u in list(org.members):
        u.organization_id = None
        u.organization_joined_at = None
        detached += 1

    db.delete(org)
    db.commit()
    logger.info(f"Admin deleted organization {org_id}; {detached} students are now individual")
    return {"message": "Organization deleted", "students_detached": detached}


@router.post("/admin/organizations/{org_id}/students")
async def assign_students(
    org_id: int,
    payload: AdminAssignStudents,
    db: Session = Depends(get_db),
    _admin=Depends(get_current_admin),
):
    """Assigns EXISTING user accounts (matched by email) to the organization.
    Students who haven't signed up yet are reported back as not_found so the
    admin can ask them to register first, then assign again."""
    org = db.query(Organization).filter(Organization.id == org_id).first()
    if not org:
        raise HTTPException(status_code=404, detail="Organization not found")

    emails = []
    for e in payload.emails:
        e = (e or "").strip().lower()
        if e and e not in emails:
            emails.append(e)
    if not emails:
        raise HTTPException(status_code=400, detail="Provide at least one email")

    now = datetime.utcnow()
    assigned, already_here, in_other_org, not_found = [], [], [], []
    current_count = len(org.members)

    for email in emails:
        user = db.query(User).filter(User.email == email).first()
        if not user:
            not_found.append(email)
            continue
        if user.organization_id == org.id:
            already_here.append(email)
            continue
        if user.organization_id is not None:
            in_other_org.append({"email": email, "organization": user.organization.name if user.organization else None})
            continue
        if org.max_students is not None and current_count >= org.max_students:
            raise HTTPException(
                status_code=400,
                detail=f"Student limit ({org.max_students}) reached. {len(assigned)} students were assigned before the limit hit.",
            )
        user.organization_id = org.id
        user.organization_joined_at = now
        _mark_registered_entry(db, org, user)
        current_count += 1
        assigned.append(email)

    db.commit()
    logger.info(f"Admin assigned {len(assigned)} students to organization {org.id}")
    return {
        "assigned": assigned,
        "already_in_this_organization": already_here,
        "in_another_organization": in_other_org,
        "not_found": not_found,
    }


@router.delete("/admin/organizations/{org_id}/students/{user_id}")
async def remove_student(
    org_id: int,
    user_id: int,
    db: Session = Depends(get_db),
    _admin=Depends(get_current_admin),
):
    user = db.query(User).filter(User.id == user_id, User.organization_id == org_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="Student not found in this organization")
    user.organization_id = None
    user.organization_joined_at = None
    _drop_email_entry_for_user(db, user)
    db.commit()
    logger.info(f"Admin removed user {user_id} from organization {org_id}")
    return {"message": "Student removed — now an individual user"}


@router.put("/admin/users/{user_id}/organization")
async def set_user_organization(
    user_id: int,
    payload: AdminUserOrganization,
    db: Session = Depends(get_db),
    _admin=Depends(get_current_admin),
):
    """Move one user into an organization, or back to individual (organization_id = null)."""
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    if payload.organization_id is None:
        user.organization_id = None
        user.organization_joined_at = None
        _drop_email_entry_for_user(db, user)
    else:
        org = db.query(Organization).filter(Organization.id == payload.organization_id).first()
        if not org:
            raise HTTPException(status_code=404, detail="Organization not found")
        if user.organization_id != org.id:
            if org.max_students is not None and len(org.members) >= org.max_students:
                raise HTTPException(status_code=400, detail=f"Student limit ({org.max_students}) reached for this organization")
            user.organization_id = org.id
            user.organization_joined_at = datetime.utcnow()
            _mark_registered_entry(db, org, user)

    db.commit()
    return {"message": "User updated", "organization_id": user.organization_id}


# ============================================================
# ORGANIZATION ALLOWED EMAILS + REGISTRATION APPROVALS
#
# The college sends us its student emails; the admin saves them here under
# that organization. Only those emails can sign up through the
# "Organization" tab. The first time a student registers they set their own
# password and are placed under the college automatically.
#
# If the organization's max_students limit is already full, the student's
# signup is blocked and shows up as a "pending_approval" request. It stays
# blocked until the admin approves it from here.
# ============================================================
def _looks_like_email(e: str) -> bool:
    if e.count("@") != 1:
        return False
    local, domain = e.split("@")
    return bool(local) and "." in domain and not domain.startswith(".") and not domain.endswith(".") and " " not in e


def _save_allowed_emails(db: Session, org: Organization, raw_emails: list, max_new: Optional[int] = None) -> dict:
    """Shared by the admin portal and the organization portal: saves emails as
    allowed signups for `org`. Raises 400 on empty / oversized input."""
    cleaned = []
    for raw in raw_emails:
        e = canonicalize_email(raw)
        if e and e not in cleaned:
            cleaned.append(e)
    if not cleaned:
        raise HTTPException(status_code=400, detail="Provide at least one email")
    if len(cleaned) > 2000:
        raise HTTPException(status_code=400, detail="Add at most 2000 emails at a time")

    added, already_here, in_other_org, invalid, has_account, over_limit = [], [], [], [], [], []
    for email in cleaned:
        if not _looks_like_email(email):
            invalid.append(email)
            continue

        existing_entry = db.query(OrganizationEmail).filter(OrganizationEmail.email == email).first()
        if existing_entry:
            if existing_entry.organization_id == org.id:
                already_here.append(email)
            else:
                other = db.query(Organization).filter(Organization.id == existing_entry.organization_id).first()
                in_other_org.append({"email": email, "organization": other.name if other else None})
            continue

        if db.query(User).filter(User.email == email).first():
            # Already has an account — those are attached with "Assign students".
            has_account.append(email)
            continue

        if max_new is not None and len(added) >= max_new:
            over_limit.append(email)       # organization is out of seats
            continue
        db.add(OrganizationEmail(organization_id=org.id, email=email, status="invited"))
        added.append(email)

    db.commit()
    return {
        "added": added,
        "already_in_this_organization": already_here,
        "in_another_organization": in_other_org,
        "invalid": invalid,
        "already_have_account": has_account,
        "not_added_limit_reached": over_limit,
    }


@router.get("/admin/organizations/{org_id}/emails")
async def list_organization_emails(org_id: int, db: Session = Depends(get_db), _admin=Depends(get_current_admin)):
    org = db.query(Organization).filter(Organization.id == org_id).first()
    if not org:
        raise HTTPException(status_code=404, detail="Organization not found")
    return [_email_row(e) for e in _sorted_entries(org)]


@router.post("/admin/organizations/{org_id}/emails")
async def add_organization_emails(
    org_id: int,
    payload: AdminOrganizationEmails,
    db: Session = Depends(get_db),
    _admin=Depends(get_current_admin),
):
    """Saves college-provided emails as allowed signups for this organization.
    The student-limit is NOT checked here — it is enforced when each student
    actually registers (and that is where approvals come in)."""
    org = db.query(Organization).filter(Organization.id == org_id).first()
    if not org:
        raise HTTPException(status_code=404, detail="Organization not found")

    result = _save_allowed_emails(db, org, payload.emails)
    logger.info(f"Admin saved {len(result['added'])} allowed emails for organization {org.id}")
    return result


@router.delete("/admin/organizations/{org_id}/emails/{entry_id}")
async def remove_organization_email(
    org_id: int,
    entry_id: int,
    db: Session = Depends(get_db),
    _admin=Depends(get_current_admin),
):
    entry = db.query(OrganizationEmail).filter(
        OrganizationEmail.id == entry_id, OrganizationEmail.organization_id == org_id
    ).first()
    if not entry:
        raise HTTPException(status_code=404, detail="Email not found in this organization")
    if entry.status == "registered":
        raise HTTPException(
            status_code=400,
            detail="This student has already registered. Remove them from the organization's students list instead.",
        )
    db.delete(entry)
    db.commit()
    return {"message": "Email removed"}


@router.get("/admin/registration-requests")
async def list_registration_requests(db: Session = Depends(get_db), _admin=Depends(get_current_admin)):
    """Students who tried to register while their organization was full."""
    rows = (
        db.query(OrganizationEmail)
        .filter(OrganizationEmail.status == "pending_approval")
        .order_by(OrganizationEmail.requested_at.asc())
        .all()
    )
    out = []
    for e in rows:
        org = e.organization
        out.append({
            **_email_row(e),
            "organization_id": e.organization_id,
            "organization_name": org.name if org else None,
            "max_students": org.max_students if org else None,
            "student_count": len(org.members) if org else 0,
        })
    return out


@router.post("/admin/organizations/{org_id}/emails/{entry_id}/approve")
async def approve_registration_request(
    org_id: int,
    entry_id: int,
    db: Session = Depends(get_db),
    _admin=Depends(get_current_admin),
):
    """Lets ONE blocked student register even though the organization's
    student limit is full. To make room for many students at once, raise
    the organization's max_students instead."""
    entry = db.query(OrganizationEmail).filter(
        OrganizationEmail.id == entry_id, OrganizationEmail.organization_id == org_id
    ).first()
    if not entry:
        raise HTTPException(status_code=404, detail="Request not found")
    if entry.status != "pending_approval":
        raise HTTPException(status_code=400, detail="This email has no pending request")
    entry.status = "approved"
    entry.approved_at = datetime.utcnow()
    db.commit()
    logger.info(f"Admin approved registration of {entry.email} for organization {org_id}")

    # Tell the student they can register now (best-effort — approval stays
    # valid even if the email fails).
    org = db.query(Organization).filter(Organization.id == org_id).first()
    notified = await send_org_approval_email(entry.email, org.name if org else "")
    msg = f"{entry.email} can now register" + (" — notified by email" if notified else " (email not sent — tell them directly)")
    return {"message": msg, "email": _email_row(entry), "notified": notified}


@router.post("/admin/organizations/{org_id}/emails/{entry_id}/reject")
async def reject_registration_request(
    org_id: int,
    entry_id: int,
    db: Session = Depends(get_db),
    _admin=Depends(get_current_admin),
):
    """Declines a pending request — the email goes back to 'invited' (still
    allowed, but blocked again while the limit is full)."""
    entry = db.query(OrganizationEmail).filter(
        OrganizationEmail.id == entry_id, OrganizationEmail.organization_id == org_id
    ).first()
    if not entry:
        raise HTTPException(status_code=404, detail="Request not found")
    if entry.status != "pending_approval":
        raise HTTPException(status_code=400, detail="This email has no pending request")
    entry.status = "invited"
    entry.requested_at = None
    db.commit()
    return {"message": "Request declined", "email": _email_row(entry)}


# ============================================================
# INTERVIEWS — list / detail / update / delete
# ============================================================
def _serialize_interview(
    interview: Interview,
    include_details: bool = True,
    serial_no: Optional[int] = None,
    user_serial_no: Optional[int] = None,
) -> dict:
    data = {
        "id": interview.id,
        "serial_no": serial_no,
        "user_id": interview.user_id,
        "user_serial_no": user_serial_no,
        "role": interview.role,
        "difficulty": interview.difficulty,
        "status": interview.status,
        "overall_score": interview.overall_score,
        "started_at": to_utc_iso(interview.started_at),
        "completed_at": to_utc_iso(interview.completed_at),
        "sector": interview.sector,
        "government_domain": interview.government_domain,
        "government_role": interview.government_role,
        "candidate_summary": interview.candidate_summary,
        "ai_input_tokens": interview.ai_input_tokens,
        "ai_output_tokens": interview.ai_output_tokens,
    }
    if include_details:
        data["questions"] = [
            {
                "id": q.id,
                "question_text": q.question_text,
                "answer_text": q.answer_text,
                "order_index": q.order_index,
            }
            for q in sorted(interview.questions, key=lambda q: q.order_index)
        ]
        if interview.feedback:
            f = interview.feedback
            data["feedback"] = {
                "id": f.id,
                "overall_score": f.overall_score,
                "hiring_recommendation": f.hiring_recommendation,
                "summary": f.summary,
                "technical_score": f.technical_score,
                "soft_skills_score": f.soft_skills_score,
                "eye_contact_score": f.eye_contact_score,
                "confidence_score": f.confidence_score,
                "engagement_score": f.engagement_score,
                "strengths": f.strengths,
                "areas_to_improve": f.areas_to_improve,
                "next_steps": f.next_steps,
                "integrity_score": f.integrity_score,
                "integrity_verdict": f.integrity_verdict,
                "tab_switches": f.tab_switches,
                "window_switches": f.window_switches,
                "camera_unavailable": bool(f.camera_unavailable),
            }
        else:
            data["feedback"] = None
    return data


@router.get("/admin/interviews")
async def list_interviews(
    sector: Optional[str] = Query(None, description="Filter by 'private' or 'government'"),
    government_domain: Optional[str] = Query(None, description="Filter by domain, e.g. 'UPSC' (only with sector=government)"),
    db: Session = Depends(get_db),
    _admin=Depends(get_current_admin),
):
    query = db.query(Interview)
    if sector:
        query = query.filter(Interview.sector == sector)
    if government_domain:
        query = query.filter(Interview.government_domain == government_domain)
    interviews = query.order_by(Interview.id.desc()).all()

    # Built over the FULL unfiltered table so a given interview keeps the
    # same serial number regardless of which sector/domain filter is applied.
    interview_serial_map = _interview_serial_map(db)
    user_serial_map = _user_serial_map(db)

    return [
        _serialize_interview(
            i,
            include_details=False,
            serial_no=interview_serial_map.get(i.id),
            user_serial_no=user_serial_map.get(i.user_id),
        )
        for i in interviews
    ]


@router.get("/admin/interviews/{interview_id}")
async def get_interview(interview_id: int, db: Session = Depends(get_db), _admin=Depends(get_current_admin)):
    interview = db.query(Interview).filter(Interview.id == interview_id).first()
    if not interview:
        raise HTTPException(status_code=404, detail="Interview not found")
    return _serialize_interview(
        interview,
        include_details=True,
        serial_no=_interview_serial_map(db).get(interview.id),
        user_serial_no=_user_serial_map(db).get(interview.user_id),
    )


@router.put("/admin/interviews/{interview_id}")
async def update_interview(
    interview_id: int,
    payload: AdminInterviewUpdate,
    db: Session = Depends(get_db),
    _admin=Depends(get_current_admin),
):
    interview = db.query(Interview).filter(Interview.id == interview_id).first()
    if not interview:
        raise HTTPException(status_code=404, detail="Interview not found")

    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(interview, field, value)

    db.commit()
    logger.info(f"Admin updated interview {interview_id}")
    return {"message": "Interview updated"}


@router.delete("/admin/interviews/{interview_id}")
async def delete_interview(interview_id: int, db: Session = Depends(get_db), _admin=Depends(get_current_admin)):
    interview = db.query(Interview).filter(Interview.id == interview_id).first()
    if not interview:
        raise HTTPException(status_code=404, detail="Interview not found")

    db.delete(interview)  # cascades to questions/feedback
    db.commit()
    logger.info(f"Admin deleted interview {interview_id}")
    return {"message": "Interview deleted"}


# ============================================================
# QUESTIONS — update / delete (created only via the interview flow)
# ============================================================
@router.put("/admin/questions/{question_id}")
async def update_question(
    question_id: int,
    payload: AdminQuestionUpdate,
    db: Session = Depends(get_db),
    _admin=Depends(get_current_admin),
):
    question = db.query(InterviewQuestion).filter(InterviewQuestion.id == question_id).first()
    if not question:
        raise HTTPException(status_code=404, detail="Question not found")

    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(question, field, value)

    db.commit()
    logger.info(f"Admin updated question {question_id}")
    return {"message": "Question updated"}


@router.delete("/admin/questions/{question_id}")
async def delete_question(question_id: int, db: Session = Depends(get_db), _admin=Depends(get_current_admin)):
    question = db.query(InterviewQuestion).filter(InterviewQuestion.id == question_id).first()
    if not question:
        raise HTTPException(status_code=404, detail="Question not found")

    db.delete(question)
    db.commit()
    logger.info(f"Admin deleted question {question_id}")
    return {"message": "Question deleted"}


# ============================================================
# FEEDBACK — update / delete
# ============================================================
@router.put("/admin/feedback/{feedback_id}")
async def update_feedback(
    feedback_id: int,
    payload: AdminFeedbackUpdate,
    db: Session = Depends(get_db),
    _admin=Depends(get_current_admin),
):
    feedback = db.query(Feedback).filter(Feedback.id == feedback_id).first()
    if not feedback:
        raise HTTPException(status_code=404, detail="Feedback not found")

    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(feedback, field, value)

    db.commit()
    logger.info(f"Admin updated feedback {feedback_id}")
    return {"message": "Feedback updated"}


@router.delete("/admin/feedback/{feedback_id}")
async def delete_feedback(feedback_id: int, db: Session = Depends(get_db), _admin=Depends(get_current_admin)):
    feedback = db.query(Feedback).filter(Feedback.id == feedback_id).first()
    if not feedback:
        raise HTTPException(status_code=404, detail="Feedback not found")

    db.delete(feedback)
    db.commit()
    logger.info(f"Admin deleted feedback {feedback_id}")
    return {"message": "Feedback deleted"}


# ============================================================
# COUPONS (discount codes students apply at checkout, up to 100% off)
# ============================================================
_COUPON_CODE_RE = re.compile(r"^[A-Z0-9_-]{3,30}$")


class AdminCouponIn(BaseModel):
    code: Optional[str] = None            # create only; ignored on update
    percent_off: Optional[int] = None     # 1..100
    plan: Optional[str] = None            # "weekly" | "monthly" | null/"" = all plans
    expires_on: Optional[str] = None      # "YYYY-MM-DD" (valid through the end of that day, India time) | "" = never
    max_uses: Optional[int] = None        # null/0 = unlimited
    per_user_limit: Optional[int] = None  # default 1
    is_active: Optional[bool] = None
    notes: Optional[str] = None


def _end_of_day_ist_as_utc(day: str) -> datetime:
    try:
        d = datetime.strptime(day, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(status_code=400, detail="Expiry date must look like 2026-12-31")
    # 23:59:59 IST == 18:29:59 UTC the same day; DB stores naive UTC.
    return d + timedelta(hours=18, minutes=29, seconds=59)


def _coupon_row(c: Coupon) -> dict:
    now = datetime.utcnow()
    expired = bool(c.expires_at and c.expires_at < now)
    exhausted = c.max_uses is not None and c.used_count >= c.max_uses
    status = "disabled" if not c.is_active else "expired" if expired else "used up" if exhausted else "active"
    return {
        "id": c.id, "code": c.code, "percent_off": c.percent_off, "plan": c.plan,
        "is_active": c.is_active, "status": status,
        "expires_at": to_utc_iso(c.expires_at), "max_uses": c.max_uses, "used_count": c.used_count,
        "per_user_limit": c.per_user_limit, "notes": c.notes, "created_at": to_utc_iso(c.created_at),
    }


def _validate_coupon_fields(percent, plan, max_uses, per_user):
    if percent is not None and not (1 <= percent <= 100):
        raise HTTPException(status_code=400, detail="Discount must be between 1% and 100%")
    if plan not in (None, "weekly", "monthly"):
        raise HTTPException(status_code=400, detail="Plan must be weekly, monthly or empty (all plans)")
    if max_uses is not None and max_uses < 0:
        raise HTTPException(status_code=400, detail="Max uses can't be negative")
    if per_user is not None and per_user < 1:
        raise HTTPException(status_code=400, detail="Uses per student must be at least 1")


@router.get("/admin/coupons")
async def list_coupons(db: Session = Depends(get_db), _admin=Depends(get_current_admin)):
    return [_coupon_row(c) for c in db.query(Coupon).order_by(Coupon.id.desc()).all()]


@router.post("/admin/coupons")
async def create_coupon(payload: AdminCouponIn, db: Session = Depends(get_db), _admin=Depends(get_current_admin)):
    code = (payload.code or "").strip().upper()
    if not _COUPON_CODE_RE.match(code):
        raise HTTPException(status_code=400, detail="Code must be 3-30 characters: letters, numbers, - or _")
    if payload.percent_off is None:
        raise HTTPException(status_code=400, detail="Enter the discount percentage")
    plan = (payload.plan or "").strip().lower() or None
    _validate_coupon_fields(payload.percent_off, plan, payload.max_uses, payload.per_user_limit)
    if db.query(Coupon).filter(Coupon.code == code).first():
        raise HTTPException(status_code=400, detail="A coupon with this code already exists")

    c = Coupon(
        code=code, percent_off=payload.percent_off, plan=plan,
        expires_at=_end_of_day_ist_as_utc(payload.expires_on) if payload.expires_on else None,
        max_uses=payload.max_uses or None,
        per_user_limit=payload.per_user_limit or 1,
        is_active=True if payload.is_active is None else payload.is_active,
        notes=(payload.notes or "").strip() or None,
    )
    db.add(c)
    db.commit()
    logger.info(f"Admin created coupon {code} ({c.percent_off}%)")
    return _coupon_row(c)


@router.put("/admin/coupons/{coupon_id}")
async def update_coupon(coupon_id: int, payload: AdminCouponIn, db: Session = Depends(get_db), _admin=Depends(get_current_admin)):
    c = db.query(Coupon).filter(Coupon.id == coupon_id).first()
    if not c:
        raise HTTPException(status_code=404, detail="Coupon not found")
    fields = payload.model_dump(exclude_unset=True)
    plan = (fields.get("plan") or "").strip().lower() or None if "plan" in fields else c.plan
    _validate_coupon_fields(fields.get("percent_off"), plan, fields.get("max_uses"), fields.get("per_user_limit"))

    if "percent_off" in fields and fields["percent_off"] is not None:
        c.percent_off = fields["percent_off"]
    if "plan" in fields:
        c.plan = plan
    if "expires_on" in fields:
        c.expires_at = _end_of_day_ist_as_utc(fields["expires_on"]) if fields["expires_on"] else None
    if "max_uses" in fields:
        c.max_uses = fields["max_uses"] or None
    if "per_user_limit" in fields and fields["per_user_limit"]:
        c.per_user_limit = fields["per_user_limit"]
    if "is_active" in fields and fields["is_active"] is not None:
        c.is_active = fields["is_active"]
    if "notes" in fields:
        c.notes = (fields["notes"] or "").strip() or None
    db.commit()
    return _coupon_row(c)


@router.delete("/admin/coupons/{coupon_id}")
async def delete_coupon(coupon_id: int, db: Session = Depends(get_db), _admin=Depends(get_current_admin)):
    c = db.query(Coupon).filter(Coupon.id == coupon_id).first()
    if not c:
        raise HTTPException(status_code=404, detail="Coupon not found")
    # Past payments keep the code as plain text on the transaction, so deleting is safe.
    db.delete(c)
    db.commit()
    return {"message": "Coupon deleted"}



# ============================================================
# GST TURNOVER TRACKER
#
# Aggregate turnover for GST registration = everything received in the
# financial year (April-March, IST), EXCLUDING any GST charged. We add up:
#   1. LIVE Razorpay payments (Transaction rows with is_live = True; test-key
#      payments are excluded), and
#   2. Manual entries (ManualRevenueEntry) -- direct tie-ups with
#      colleges/organizations paid outside Razorpay, plus anything else
#      the admin wants counted.
# Services threshold: Rs 20 lakh (normal-category state). Warning from
# Rs 17 lakh so the GSTIN is ready before the limit is crossed.
# ============================================================
TURNOVER_THRESHOLD_PAISE = 20_00_000 * 100
TURNOVER_WARN_PAISE = 17_00_000 * 100
_IST = timedelta(hours=5, minutes=30)
_MONTHS = ["Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec", "Jan", "Feb", "Mar"]
_PAY_MODES = {"bank_transfer", "upi", "cheque", "cash", "other"}


def _current_fy_start_year() -> int:
    now_ist = datetime.utcnow() + _IST
    return now_ist.year if now_ist.month >= 4 else now_ist.year - 1


def _parse_day(day: str) -> date:
    try:
        return datetime.strptime((day or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(status_code=400, detail="Date must look like 2026-12-31")


def _month_index(d: date) -> int:
    """0 = April ... 11 = March."""
    return (d.month - 4) % 12


class AdminTurnoverEntryIn(BaseModel):
    organization_id: Optional[int] = None
    party_name: Optional[str] = None
    amount: Optional[float] = None          # rupees, EXCLUDING GST; negative = refund
    received_on: Optional[str] = None       # YYYY-MM-DD (IST)
    payment_mode: Optional[str] = None
    reference: Optional[str] = None
    note: Optional[str] = None


def _entry_row(e: ManualRevenueEntry) -> dict:
    org_name = e.organization.name if e.organization else None
    return {
        "id": e.id,
        "organization_id": e.organization_id,
        "organization_name": org_name,
        "party_name": e.party_name,
        "label": org_name or e.party_name or "—",
        "amount_paise": e.amount_paise,
        "received_on": e.received_on,
        "payment_mode": e.payment_mode,
        "reference": e.reference,
        "note": e.note,
    }


def _clean_entry_fields(db: Session, payload: AdminTurnoverEntryIn, partial: bool) -> dict:
    """Validates + normalises the fields that were sent. For POST (partial=False)
    amount, date and (organization or party name) are required."""
    f = payload.model_dump(exclude_unset=True)
    out = {}

    if "amount" in f or not partial:
        amt = f.get("amount")
        if amt is None:
            raise HTTPException(status_code=400, detail="Enter the amount received")
        paise = int(round(float(amt) * 100))
        if paise == 0:
            raise HTTPException(status_code=400, detail="Amount can't be zero")
        if abs(paise) > 100_00_00_000 * 100:
            raise HTTPException(status_code=400, detail="Amount looks too large — please check it")
        out["amount_paise"] = paise

    if "received_on" in f or not partial:
        out["received_on"] = _parse_day(f.get("received_on")).isoformat()

    if "organization_id" in f:
        oid = f.get("organization_id")
        if oid:
            if not db.query(Organization).filter(Organization.id == oid).first():
                raise HTTPException(status_code=404, detail="Organization not found")
            out["organization_id"] = oid
        else:
            out["organization_id"] = None
    if "party_name" in f:
        out["party_name"] = (f.get("party_name") or "").strip()[:150] or None
    if "payment_mode" in f:
        mode = (f.get("payment_mode") or "").strip().lower() or None
        if mode and mode not in _PAY_MODES:
            raise HTTPException(status_code=400, detail="Payment mode must be bank_transfer, upi, cheque, cash or other")
        out["payment_mode"] = mode
    if "reference" in f:
        out["reference"] = (f.get("reference") or "").strip()[:120] or None
    if "note" in f:
        out["note"] = (f.get("note") or "").strip()[:1000] or None
    return out


@router.get("/admin/turnover")
async def get_turnover(
    fy: Optional[int] = Query(None, description="Financial year START year, e.g. 2026 = Apr 2026 - Mar 2027"),
    include_ledger: bool = Query(False),
    db: Session = Depends(get_db),
    _admin=Depends(get_current_admin),
):
    fy = fy or _current_fy_start_year()
    if fy < 2020 or fy > 2100:
        raise HTTPException(status_code=400, detail="Invalid financial year")

    fy_start = date(fy, 4, 1)
    fy_end = date(fy + 1, 3, 31)
    start_utc = datetime(fy, 4, 1) - _IST
    end_utc = datetime(fy + 1, 4, 1) - _IST

    events = []  # (day, id_for_sorting, paise, source, label, details)

    txns = (
        db.query(Transaction)
        .filter(Transaction.created_at >= start_utc, Transaction.created_at < end_utc)
        .all()
    )
    test_excluded_count = 0
    test_excluded_paise = 0
    for t in txns:
        if (t.status or "success") != "success" or not t.amount_paise:
            continue
        if t.is_live is not True:
            # Taken with Razorpay TEST keys (or before live/test was tracked):
            # not real money, so it must not count toward GST turnover.
            test_excluded_count += 1
            test_excluded_paise += t.amount_paise
            continue
        day = (t.created_at + _IST).date()
        events.append({
            "day": day, "sort": (0, t.id), "paise": t.amount_paise, "source": "razorpay",
            "label": f"{(t.plan or '').title()} plan",
            "details": t.razorpay_payment_id,
        })

    entries = (
        db.query(ManualRevenueEntry)
        .filter(ManualRevenueEntry.received_on >= fy_start.isoformat(),
                ManualRevenueEntry.received_on <= fy_end.isoformat())
        .order_by(ManualRevenueEntry.received_on.asc(), ManualRevenueEntry.id.asc())
        .all()
    )
    for e in entries:
        row = _entry_row(e)
        events.append({
            "day": _parse_day(e.received_on), "sort": (1, e.id), "paise": e.amount_paise,
            "source": "manual", "label": row["label"], "details": e.reference or e.note or "",
        })

    events.sort(key=lambda x: (x["day"], x["sort"]))

    online_total = sum(x["paise"] for x in events if x["source"] == "razorpay")
    manual_total = sum(x["paise"] for x in events if x["source"] == "manual")
    total = online_total + manual_total

    # Walk the ledger in date order to find when each limit was first hit.
    running = 0
    warn_on = crossed_on = None
    for x in events:
        running += x["paise"]
        if warn_on is None and running >= TURNOVER_WARN_PAISE:
            warn_on = x["day"]
        if crossed_on is None and running > TURNOVER_THRESHOLD_PAISE:
            crossed_on = x["day"]

    months = [{"month": m, "online_paise": 0, "manual_paise": 0} for m in _MONTHS]
    for x in events:
        key = "online_paise" if x["source"] == "razorpay" else "manual_paise"
        months[_month_index(x["day"])][key] += x["paise"]

    # Per-organization totals (manual entries only -- students' own Razorpay
    # payments are individual purchases, not the organization's).
    org_totals = {}
    for e in entries:
        if e.organization_id:
            o = org_totals.setdefault(e.organization_id, {
                "organization_id": e.organization_id,
                "name": e.organization.name if e.organization else (e.party_name or "(deleted organization)"),
                "total_paise": 0, "entries": 0,
            })
            o["total_paise"] += e.amount_paise
            o["entries"] += 1

    if total > TURNOVER_THRESHOLD_PAISE:
        status = "crossed"
    elif total >= TURNOVER_WARN_PAISE:
        status = "warning"
    else:
        status = "ok"

    result = {
        "fy_start_year": fy,
        "fy_label": f"FY {fy}-{str(fy + 1)[-2:]}",
        "fy_from": fy_start.isoformat(),
        "fy_to": fy_end.isoformat(),
        "available_fys": list(range(_current_fy_start_year(), 2023, -1)),
        "threshold_paise": TURNOVER_THRESHOLD_PAISE,
        "warn_paise": TURNOVER_WARN_PAISE,
        "online_paise": online_total,
        "test_excluded_count": test_excluded_count,
        "test_excluded_paise": test_excluded_paise,
        "manual_paise": manual_total,
        "total_paise": total,
        "remaining_paise": max(0, TURNOVER_THRESHOLD_PAISE - total),
        "percent_used": round(total * 100 / TURNOVER_THRESHOLD_PAISE, 1),
        "status": status,
        "warn_reached_on": warn_on.isoformat() if warn_on else None,
        "crossed_on": crossed_on.isoformat() if crossed_on else None,
        # GST law: apply for registration within 30 days of becoming liable.
        "register_by": (crossed_on + timedelta(days=30)).isoformat() if crossed_on else None,
        "months": months,
        "organizations": sorted(org_totals.values(), key=lambda o: -o["total_paise"]),
        "manual_entries": [_entry_row(e) for e in reversed(entries)],
    }
    if include_ledger:
        result["ledger"] = [
            {"date": x["day"].isoformat(), "source": x["source"], "party": x["label"],
             "reference": x["details"], "amount_paise": x["paise"]}
            for x in events
        ]
    return result


@router.post("/admin/turnover/manual")
async def add_turnover_entry(payload: AdminTurnoverEntryIn, db: Session = Depends(get_db), _admin=Depends(get_current_admin)):
    fields = _clean_entry_fields(db, payload, partial=False)
    if not fields.get("organization_id") and not fields.get("party_name"):
        raise HTTPException(status_code=400, detail="Pick an organization or type who the payment is from")
    if fields.get("organization_id") and not fields.get("party_name"):
        # Snapshot the name so the record still reads correctly if the organization is deleted later.
        fields["party_name"] = db.query(Organization).filter(Organization.id == fields["organization_id"]).first().name
    e = ManualRevenueEntry(**fields)
    db.add(e)
    db.commit()
    db.refresh(e)
    logger.info(f"Admin added manual turnover entry #{e.id}: {e.amount_paise} paise on {e.received_on}")
    return _entry_row(e)


@router.put("/admin/turnover/manual/{entry_id}")
async def update_turnover_entry(entry_id: int, payload: AdminTurnoverEntryIn, db: Session = Depends(get_db), _admin=Depends(get_current_admin)):
    e = db.query(ManualRevenueEntry).filter(ManualRevenueEntry.id == entry_id).first()
    if not e:
        raise HTTPException(status_code=404, detail="Entry not found")
    for k, v in _clean_entry_fields(db, payload, partial=True).items():
        setattr(e, k, v)
    if not e.organization_id and not e.party_name:
        raise HTTPException(status_code=400, detail="Pick an organization or type who the payment is from")
    db.commit()
    db.refresh(e)
    return _entry_row(e)


@router.delete("/admin/turnover/manual/{entry_id}")
async def delete_turnover_entry(entry_id: int, db: Session = Depends(get_db), _admin=Depends(get_current_admin)):
    e = db.query(ManualRevenueEntry).filter(ManualRevenueEntry.id == entry_id).first()
    if not e:
        raise HTTPException(status_code=404, detail="Entry not found")
    db.delete(e)
    db.commit()
    return {"message": "Entry deleted"}