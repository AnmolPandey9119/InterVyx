# ============================================================
# Plans & Interview Quota
# File: models/plans.py
#
# Single source of truth for:
#   - Individual plan prices / validity / interview counts
#   - Free-trial interview count
#   - "Can this user start another interview right now?" logic,
#     covering all three ways a user can get access:
#         1. Organization plan (assigned by admin only)
#         2. Individual paid plan (Weekly / Monthly)
#         3. Free trial
#
# Every route (interviews, payments, admin) imports from here so the
# numbers can never drift apart again. To change a price or a count,
# change it HERE (and the matching text on the frontend pages).
# ============================================================

from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from models.database import (
    Interview, Transaction, User, Organization, AptitudeAttempt, CodingAttempt,
)

# ------------------------------------------------------------
# INDIVIDUAL PLANS
# amount_paise = price in paise (Razorpay wants paise).
# interviews   = how many interviews the plan includes in total.
# Weekly  ₹149 / 7 days  / 15 interviews
# Monthly ₹499 / 30 days / 60 interviews
# ------------------------------------------------------------
PLANS = {
    "weekly":  {"amount_paise": 14900, "days": 7,  "interviews": 15, "label": "Weekly Plan"},
    "monthly": {"amount_paise": 49900, "days": 30, "interviews": 60, "label": "Monthly Plan"},
}

# Free interviews every new account gets (lifetime, one-time).
FREE_INTERVIEWS = 2

# Free Aptitude / Coding rounds every free-tier account gets (lifetime,
# one-time). Paid-plan and active-organization users are not limited.
FREE_APTITUDE_ROUNDS = 2
FREE_CODING_ROUNDS = 2

# Most problems a free-tier user can pick in one Coding round. Paid-plan and
# active-organization users are not limited.
FREE_CODING_MAX_QUESTIONS = 3

# Most questions a free-tier user can get in one Aptitude round. Paid-plan and
# active-organization users are not limited by this.
FREE_APTITUDE_MAX_QUESTIONS = 10

# Default per-student interview quota when admin creates an organization
# without specifying one.
DEFAULT_ORG_INTERVIEWS_PER_STUDENT = 60


# ------------------------------------------------------------
# Counting helper — "failed" sessions never count (same rule as before:
# they weren't the candidate's fault).
# ------------------------------------------------------------
def _count_interviews(db: Session, user_id: int, since: Optional[datetime] = None,
                      before: Optional[datetime] = None) -> int:
    q = db.query(Interview).filter(
        Interview.user_id == user_id,
        Interview.status != "failed",
    )
    if since is not None:
        q = q.filter(Interview.started_at >= since)
    if before is not None:
        q = q.filter(Interview.started_at < before)
    return q.count()


# ------------------------------------------------------------
# "Free window" cut-off: anything started BEFORE the user first got a
# paid/organization benefit counts against the free quota; anything after
# is covered by that plan. Shared by interviews and the Aptitude/Coding
# rounds so the rule stays identical everywhere.
# ------------------------------------------------------------
def _free_floor(db: Session, user: User) -> Optional[datetime]:
    floor_candidates = []
    first_txn = (
        db.query(Transaction)
        .filter(Transaction.user_id == user.id)
        .order_by(Transaction.created_at.asc())
        .first()
    )
    if first_txn and first_txn.created_at:
        floor_candidates.append(first_txn.created_at)
    if user.organization_joined_at:
        floor_candidates.append(user.organization_joined_at)
    return min(floor_candidates) if floor_candidates else None


# ------------------------------------------------------------
# Individual plan window
# A "window" starts when a plan is bought after the previous one has
# lapsed, and is extended (validity + interview count both added) if the
# user buys again while still active.
# Users who bought under the OLD unlimited model have no stored window,
# so they get a sensible fallback instead of being locked out.
# ------------------------------------------------------------
def personal_window(user: User, now: Optional[datetime] = None):
    """Returns (window_start, total_interviews) for the user's current
    individual plan, or (None, 0) if they have no active plan."""
    now = now or datetime.utcnow()
    active_until = user.subscription_active_until
    if not (active_until and active_until > now and user.subscription_plan):
        return None, 0

    plan_info = PLANS.get(user.subscription_plan)
    total = user.plan_interviews_total
    start = user.plan_window_start

    if total is None:
        total = plan_info["interviews"] if plan_info else 0
    if start is None:
        days = plan_info["days"] if plan_info else 7
        start = max(active_until - timedelta(days=days), now - timedelta(days=days))
    return start, total


# ------------------------------------------------------------
# Organization window
# ------------------------------------------------------------
def org_state(db: Session, user: User, now: Optional[datetime] = None) -> Optional[dict]:
    """None if the user is an individual. Otherwise the state of their
    organization plan for THIS student."""
    org = user.organization
    if org is None:
        return None
    now = now or datetime.utcnow()

    is_active = bool(org.is_active and org.active_until and org.active_until > now)
    joined = user.organization_joined_at or org.starts_at
    start = max(org.starts_at, joined) if org.starts_at else joined
    total = org.interviews_per_student or 0
    used = _count_interviews(db, user.id, since=start) if is_active else 0

    return {
        "id": org.id,
        "name": org.name,
        "is_active": is_active,
        "active_until": org.active_until,
        "window_start": start,
        "total": total,
        "used": used,
        "remaining": max(0, total - used) if is_active else 0,
    }


# ------------------------------------------------------------
# MAIN ENTRY POINT
# ------------------------------------------------------------
def get_access(db: Session, user: User) -> dict:
    """Decides whether the user can start an interview and where the
    interview would be counted from (organization → plan → free)."""
    now = datetime.utcnow()

    # --- organization ---
    org = org_state(db, user, now)

    # --- individual plan ---
    p_start, p_total = personal_window(user, now)
    plan_active = p_start is not None
    p_used = _count_interviews(db, user.id, since=p_start) if plan_active else 0
    p_remaining = max(0, p_total - p_used) if plan_active else 0

    # --- free trial ---
    # Free interviews are the ones taken BEFORE the user first got any
    # paid/organization benefit, so paid usage never eats the free quota
    # and vice-versa.
    floor = _free_floor(db, user)

    free_used = _count_interviews(db, user.id, before=floor)
    free_remaining = max(0, FREE_INTERVIEWS - free_used)

    result = {
        "source": "none",
        "can_start": False,
        "remaining": 0,
        "total": None,
        "used": 0,
        "blocked_reason": None,
        "message": None,
        "free": {"total": FREE_INTERVIEWS, "used": min(free_used, FREE_INTERVIEWS), "remaining": free_remaining},
        "plan": {
            "plan": user.subscription_plan,
            "active": plan_active,
            "active_until": user.subscription_active_until,
            "total": p_total,
            "used": p_used,
            "remaining": p_remaining,
        } if (plan_active or user.subscription_plan) else None,
        "organization": org,
    }

    # Pick the first source that still has interviews left.
    if org and org["is_active"] and org["remaining"] > 0:
        result.update(source="organization", can_start=True, remaining=org["remaining"],
                      total=org["total"], used=org["used"])
        return result
    if plan_active and p_remaining > 0:
        result.update(source="plan", can_start=True, remaining=p_remaining,
                      total=p_total, used=p_used)
        return result
    if free_remaining > 0:
        result.update(source="free", can_start=True, remaining=free_remaining,
                      total=FREE_INTERVIEWS, used=min(free_used, FREE_INTERVIEWS))
        return result

    # Nothing left — work out the most useful reason to show.
    if plan_active:
        result.update(
            blocked_reason="plan_quota_exceeded",
            message=(f"You've used all {p_total} interviews in your plan. "
                     "Buy another plan to continue."),
        )
    elif org and org["is_active"]:
        result.update(
            blocked_reason="org_quota_exceeded",
            message=(f"You've used all {org['total']} interviews of your organization plan "
                     f"({org['name']}). Please contact your organization admin, "
                     "or buy an individual plan to continue."),
        )
    elif org and not org["is_active"]:
        result.update(
            blocked_reason="org_expired",
            message=(f"Your organization plan ({org['name']}) has expired. Please contact your "
                     "organization admin, or buy an individual plan to continue."),
        )
    elif user.subscription_plan:
        result.update(
            blocked_reason="plan_expired",
            message="Your plan has expired. Please buy a plan to continue taking interviews.",
        )
    else:
        result.update(
            blocked_reason="free_quota_exceeded",
            message=f"You've used all {FREE_INTERVIEWS} free interviews. Please purchase a plan to continue.",
        )
    return result


# ------------------------------------------------------------
# APTITUDE / CODING ROUND ACCESS
# Free-tier users (no active paid plan, no active organization) get
# FREE_*_ROUNDS attempts each, lifetime. Paid-plan and active-organization
# users are unrestricted. Every started attempt counts (finished, cheating-
# terminated or abandoned) so a user can't peek at questions and walk away
# to keep their free attempts.
# ------------------------------------------------------------
_ROUND_CONFIG = {
    "aptitude": (AptitudeAttempt, FREE_APTITUDE_ROUNDS, "Aptitude"),
    "coding":   (CodingAttempt,   FREE_CODING_ROUNDS,   "Coding"),
}


def get_round_access(db: Session, user: User, kind: str) -> dict:
    """kind = \"aptitude\" | \"coding\". Returns:
    {can_start, unlimited, source, total, used, remaining,
     blocked_reason, message}"""
    model, free_total, label = _ROUND_CONFIG[kind]
    now = datetime.utcnow()

    org = org_state(db, user, now)
    p_start, _ = personal_window(user, now)

    if (org and org["is_active"]) or p_start is not None:
        return {
            "can_start": True, "unlimited": True,
            "source": "organization" if (org and org["is_active"]) else "plan",
            "total": None, "used": 0, "remaining": None,
            "blocked_reason": None, "message": None,
            "max_questions": None,
        }

    q = db.query(model).filter(model.user_id == user.id)
    floor = _free_floor(db, user)
    if floor is not None:
        q = q.filter(model.started_at < floor)
    used = q.count()
    remaining = max(0, free_total - used)

    result = {
        "can_start": remaining > 0, "unlimited": False, "source": "free",
        "total": free_total, "used": min(used, free_total), "remaining": remaining,
        "blocked_reason": None, "message": None,
        "max_questions": FREE_CODING_MAX_QUESTIONS if kind == "coding" else FREE_APTITUDE_MAX_QUESTIONS,
    }
    if remaining == 0:
        result.update(
            blocked_reason=f"{kind}_trial_exhausted",
            message=(f"You've used all {free_total} free {label} rounds. "
                     "Please purchase a plan to continue."),
        )
    return result