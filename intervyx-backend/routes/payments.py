# ============================================================
# Payment Routes
# File: routes/payments.py
# Razorpay integration: create an order for a plan, then verify
# the payment signature Razorpay sends back after checkout.
#
# Flow:
#   1. Frontend calls POST /api/payments/create-order with a plan
#      ("weekly" or "monthly"). We create a Razorpay Order and
#      return its id + amount + the public Key ID.
#   2. Frontend opens Razorpay Checkout with that order id.
#   3. On success, Razorpay gives the frontend a payment id +
#      signature. Frontend sends those to POST /api/payments/verify.
#   4. We verify the signature server-side (never trust the
#      frontend alone) and only THEN activate the subscription.
#
# This is a one-time payment per plan (no auto-renewal), matching
# the existing subscription_plan / subscription_active_until fields
# on the User model — see models/database.py.
#
# Plans (defined in models/plans.py):
#   Weekly  ₹149 — 7 days,  15 interviews
#   Monthly ₹499 — 30 days, 60 interviews
#
# Coupons (admin portal -> Coupons), applied at checkout:
#   POST /api/payments/validate-coupon  -> price preview for a plan + code
#   POST /api/payments/create-order     -> accepts an optional "coupon"
# The discounted amount is computed here on the server. A 100%-off coupon
# skips Razorpay entirely (Razorpay cannot create a zero-amount order) and
# activates the plan immediately.
# ============================================================

import hashlib
import hmac
import json
import logging
import os
from typing import Optional
from datetime import datetime, timedelta

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from sqlalchemy import update
from models.database import get_db, User, Transaction, Coupon, to_utc_iso
from models.plans import PLANS, personal_window
from routes.auth import get_current_user

logger = logging.getLogger(__name__)
router = APIRouter()

RAZORPAY_API_BASE = "https://api.razorpay.com/v1"

def _razorpay_is_live() -> bool:
    """True when the configured Razorpay key is a LIVE key (rzp_live_...).
    Stamped on every Transaction so test-mode payments never count as revenue."""
    return (os.environ.get("RAZORPAY_KEY_ID") or "").strip().startswith("rzp_live_")


def _razorpay_auth():
    key_id = os.environ.get("RAZORPAY_KEY_ID")
    key_secret = os.environ.get("RAZORPAY_KEY_SECRET")
    if not key_id or not key_secret:
        raise HTTPException(status_code=500, detail="Razorpay keys not configured")
    return key_id, key_secret


# ============================================================
# COUPONS
# ============================================================
MIN_RAZORPAY_PAISE = 100   # Razorpay rejects orders below ₹1


def _normalize_code(code) -> str:
    return (code or "").strip().upper()


def _price_with_coupon(db: Session, user: User, plan: str, code) -> dict:
    """Server-side price for `plan` with an optional coupon `code`.
    Raises HTTPException(400) with a student-friendly reason if the coupon
    can't be used. Returns the coupon row too (None when no code given)."""
    base = PLANS[plan]["amount_paise"]
    code = _normalize_code(code)
    if not code:
        return {"coupon": None, "original": base, "discount": 0, "final": base}

    coupon = db.query(Coupon).filter(Coupon.code == code).first()
    # One message for "doesn't exist" and "switched off", so codes can't be probed.
    if not coupon or not coupon.is_active:
        raise HTTPException(status_code=400, detail="This coupon code is not valid.")
    if coupon.expires_at and coupon.expires_at < datetime.utcnow():
        raise HTTPException(status_code=400, detail="This coupon has expired.")
    if coupon.plan and coupon.plan != plan:
        raise HTTPException(status_code=400, detail=f"This coupon is only valid for the {PLANS[coupon.plan]['label']}.")
    if coupon.max_uses is not None and coupon.used_count >= coupon.max_uses:
        raise HTTPException(status_code=400, detail="This coupon has reached its usage limit.")
    used_by_user = db.query(Transaction).filter(
        Transaction.user_id == user.id, Transaction.coupon_code == code
    ).count()
    if used_by_user >= (coupon.per_user_limit or 1):
        raise HTTPException(status_code=400, detail="You have already used this coupon.")

    discount = base * coupon.percent_off // 100
    return {"coupon": coupon, "original": base, "discount": discount, "final": base - discount}


@router.post("/payments/validate-coupon")
async def validate_coupon(
    request: dict,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Price preview for the checkout page (nothing is reserved or used here)."""
    plan = request.get("plan")
    if plan not in PLANS:
        raise HTTPException(status_code=400, detail="Invalid plan. Use 'weekly' or 'monthly'.")
    if not _normalize_code(request.get("code")):
        raise HTTPException(status_code=400, detail="Enter a coupon code.")
    p = _price_with_coupon(db, current_user, plan, request.get("code"))
    return {
        "valid": True,
        "code": p["coupon"].code,
        "percent_off": p["coupon"].percent_off,
        "plan": plan,
        "original_paise": p["original"],
        "discount_paise": p["discount"],
        "final_paise": p["final"],
        "free": p["final"] == 0,
    }


# ============================================================
# POST /api/payments/create-order
# ============================================================
@router.post("/payments/create-order")
async def create_order(
    request: dict,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    plan = request.get("plan")
    if plan not in PLANS:
        raise HTTPException(status_code=400, detail="Invalid plan. Use 'weekly' or 'monthly'.")

    plan_info = PLANS[plan]
    price = _price_with_coupon(db, current_user, plan, request.get("coupon"))
    coupon = price["coupon"]

    # 100% off: nothing to charge, so skip Razorpay and activate right away.
    if price["final"] == 0:
        # Claim a redemption atomically so two simultaneous requests can't
        # both squeeze past max_uses.
        claimed = db.execute(
            update(Coupon)
            .where(Coupon.id == coupon.id)
            .where((Coupon.max_uses.is_(None)) | (Coupon.used_count < Coupon.max_uses))
            .values(used_count=Coupon.used_count + 1)
        ).rowcount
        if not claimed:
            db.rollback()
            raise HTTPException(status_code=400, detail="This coupon has reached its usage limit.")
        _activate_subscription(
            db, current_user, plan,
            order_id="coupon_free",
            payment_id=f"free_{coupon.code}_{current_user.id}_{int(datetime.utcnow().timestamp())}",
            amount_paise=0, coupon_code=coupon.code, discount_percent=coupon.percent_off,
            count_coupon_use=False,   # already counted above
        )
        db.refresh(current_user)
        logger.info(f"Free activation via coupon {coupon.code}: user {current_user.id}, plan {plan}")
        return {
            "free": True,
            "status": "success",
            "plan": plan,
            "plan_label": plan_info["label"],
            "subscription_active_until": to_utc_iso(current_user.subscription_active_until),
        }

    key_id, key_secret = _razorpay_auth()
    amount = max(price["final"], MIN_RAZORPAY_PAISE)

    async with httpx.AsyncClient() as client:
        response = await client.post(
            f"{RAZORPAY_API_BASE}/orders",
            auth=(key_id, key_secret),
            json={
                "amount": amount,
                "currency": "INR",
                # Razorpay requires receipts to be unique and <=40 chars.
                "receipt": f"hv_{current_user.id}_{int(datetime.utcnow().timestamp())}",
                "notes": {
                    "user_id": str(current_user.id),
                    "email": current_user.email,
                    "plan": plan,
                    "coupon": coupon.code if coupon else "",
                }
            },
            timeout=15.0
        )

    if response.status_code != 200:
        logger.error(f"Razorpay order creation failed: {response.status_code} {response.text[:300]}")
        raise HTTPException(status_code=502, detail="Could not create payment order")

    order = response.json()

    return {
        "order_id": order["id"],
        "amount": order["amount"],       # paise — Razorpay Checkout wants this exact value
        "currency": order["currency"],
        "key_id": key_id,                # public, safe to send to frontend
        "plan": plan,
        "plan_label": plan_info["label"],
        "original_amount": price["original"],
        "coupon": coupon.code if coupon else None,
    }


# ============================================================
# POST /api/payments/verify
# ============================================================
def _activate_subscription(db: Session, user: User, plan: str, order_id: str, payment_id: str,
                           amount_paise: Optional[int] = None, coupon_code: Optional[str] = None,
                           discount_percent: Optional[int] = None, count_coupon_use: bool = True) -> bool:
    """Activates a plan for a user and logs the transaction.

    Idempotent by razorpay_payment_id: if this payment was already recorded
    (e.g. /verify handled it first and the webhook arrives right after, or
    vice versa), this is a no-op so the user is never double-charged in
    duration. Returns True if it activated something, False if it was
    already processed.
    """
    existing = db.query(Transaction).filter(Transaction.razorpay_payment_id == payment_id).first()
    if existing:
        return False

    plan_info = PLANS[plan]
    now = datetime.utcnow()

    # If they already have active time left, extend from that instead of
    # overwriting it (so an early renewal isn't wasted) — and ADD the new
    # plan's interviews on top of whatever they still have. If their plan
    # had lapsed, a fresh window starts now with just the new interviews.
    still_active = bool(user.subscription_active_until and user.subscription_active_until > now)
    if still_active:
        window_start, current_total = personal_window(user, now)
        base_time = user.subscription_active_until
        user.plan_window_start = window_start or now
        user.plan_interviews_total = (current_total or 0) + plan_info["interviews"]
    else:
        base_time = now
        user.plan_window_start = now
        user.plan_interviews_total = plan_info["interviews"]

    user.subscription_plan = plan
    user.subscription_active_until = base_time + timedelta(days=plan_info["days"])

    if coupon_code and count_coupon_use:
        # Money has already been taken, so no limit check here - just count it.
        db.execute(update(Coupon).where(Coupon.code == coupon_code).values(used_count=Coupon.used_count + 1))

    db.add(Transaction(
        user_id=user.id,
        plan=plan,
        amount_paise=plan_info["amount_paise"] if amount_paise is None else amount_paise,
        coupon_code=coupon_code or None,
        discount_percent=discount_percent if coupon_code else None,
        interviews_granted=plan_info["interviews"],
        currency="INR",
        razorpay_order_id=order_id,
        razorpay_payment_id=payment_id,
        status="success",
        is_live=_razorpay_is_live(),
        active_until=user.subscription_active_until
    ))
    db.commit()
    return True


# ============================================================
# POST /api/payments/verify
# ============================================================
async def _fetch_order(order_id: str, key_id: str, key_secret: str) -> dict:
    async with httpx.AsyncClient() as client:
        r = await client.get(f"{RAZORPAY_API_BASE}/orders/{order_id}", auth=(key_id, key_secret), timeout=15.0)
    if r.status_code != 200:
        logger.error(f"Razorpay order fetch failed: {r.status_code} {r.text[:300]}")
        raise HTTPException(status_code=502, detail="Could not confirm the payment right now. If money was deducted your plan will activate automatically within a few minutes.")
    return r.json()


def _coupon_percent(db: Session, code: Optional[str]) -> Optional[int]:
    if not code:
        return None
    c = db.query(Coupon).filter(Coupon.code == _normalize_code(code)).first()
    return c.percent_off if c else None


@router.post("/payments/verify")
async def verify_payment(
    request: dict,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    order_id   = request.get("razorpay_order_id")
    payment_id = request.get("razorpay_payment_id")
    signature  = request.get("razorpay_signature")
    plan       = request.get("plan")

    if not (order_id and payment_id and signature and plan in PLANS):
        raise HTTPException(status_code=400, detail="Missing or invalid payment verification fields")

    key_id, key_secret = _razorpay_auth()

    # This is the step that actually matters: recompute the signature
    # ourselves from the secret key. If it doesn't match, someone is
    # trying to fake a successful payment — never trust order_id/
    # payment_id from the frontend alone.
    payload = f"{order_id}|{payment_id}"
    expected_signature = hmac.new(
        key_secret.encode(),
        payload.encode(),
        hashlib.sha256
    ).hexdigest()

    if not hmac.compare_digest(expected_signature, signature):
        logger.warning(f"Razorpay signature mismatch for user {current_user.id}, order {order_id}")
        raise HTTPException(status_code=400, detail="Payment verification failed")

    # Signature is genuine. Read the plan, coupon and amount from the Razorpay
    # ORDER our server created (not from the browser), so a student can't pay
    # for one plan and claim another, or invent a discount.
    order = await _fetch_order(order_id, key_id, key_secret)
    notes = order.get("notes") or {}
    if notes.get("user_id") and str(notes["user_id"]) != str(current_user.id):
        logger.warning(f"Order {order_id} belongs to user {notes['user_id']}, verified by {current_user.id}")
        raise HTTPException(status_code=400, detail="Payment verification failed")
    if notes.get("plan") in PLANS:
        plan = notes["plan"]
    coupon_code = (notes.get("coupon") or "").strip() or None
    paid = order.get("amount_paid") or order.get("amount")

    # Activate (idempotent: if the webhook already processed this payment_id,
    # this just confirms it).
    _activate_subscription(db, current_user, plan, order_id, payment_id,
                           amount_paise=paid, coupon_code=coupon_code,
                           discount_percent=_coupon_percent(db, coupon_code))
    db.refresh(current_user)

    logger.info(f"Payment verified: user {current_user.id}, plan {plan}, payment {payment_id}")

    return {
        "status": "success",
        "plan": plan,
        "subscription_active_until": to_utc_iso(current_user.subscription_active_until)
    }


# ============================================================
# POST /api/payments/webhook
# Razorpay calls this server-to-server the moment a payment is
# captured — independent of whether the user's browser stayed open
# long enough to call /verify. This is the safety net: if the
# frontend never calls /verify (tab closed, network drop, app
# crash after paying), the subscription still activates here.
#
# Configure this URL in Razorpay Dashboard -> Webhooks, subscribed
# to the "payment.captured" event, and set RAZORPAY_WEBHOOK_SECRET
# in the environment to the secret shown there (different from the
# API key secret).
# ============================================================
@router.post("/payments/webhook")
async def razorpay_webhook(request: Request, db: Session = Depends(get_db)):
    webhook_secret = os.environ.get("RAZORPAY_WEBHOOK_SECRET")
    if not webhook_secret:
        logger.error("RAZORPAY_WEBHOOK_SECRET not configured — rejecting webhook")
        raise HTTPException(status_code=500, detail="Webhook not configured")

    raw_body = await request.body()
    signature = request.headers.get("X-Razorpay-Signature", "")

    expected_signature = hmac.new(
        webhook_secret.encode(),
        raw_body,
        hashlib.sha256
    ).hexdigest()

    if not hmac.compare_digest(expected_signature, signature):
        logger.warning("Razorpay webhook signature mismatch — possible spoofed request")
        raise HTTPException(status_code=400, detail="Invalid webhook signature")

    try:
        event = json.loads(raw_body)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid JSON payload")

    if event.get("event") != "payment.captured":
        # We only care about captured payments; acknowledge everything else
        # so Razorpay doesn't keep retrying events we don't act on.
        return {"status": "ignored"}

    payment_entity = event.get("payload", {}).get("payment", {}).get("entity", {})
    order_id   = payment_entity.get("order_id")
    payment_id = payment_entity.get("id")
    notes      = payment_entity.get("notes", {})
    user_id    = notes.get("user_id")
    plan       = notes.get("plan")

    if not (order_id and payment_id and user_id and plan in PLANS):
        logger.error(f"Webhook payment.captured missing expected fields: order={order_id} payment={payment_id} notes={notes}")
        # Acknowledge with 200 anyway — this is a data problem on our side
        # (e.g. an order created before notes were added), not something
        # Razorpay retrying will fix.
        return {"status": "skipped_missing_data"}

    user = db.query(User).filter(User.id == int(user_id)).first()
    if not user:
        logger.error(f"Webhook payment.captured for unknown user_id {user_id}, payment {payment_id}")
        return {"status": "skipped_unknown_user"}

    coupon_code = (notes.get("coupon") or "").strip() or None
    activated = _activate_subscription(db, user, plan, order_id, payment_id,
                                       amount_paise=payment_entity.get("amount"),
                                       coupon_code=coupon_code,
                                       discount_percent=_coupon_percent(db, coupon_code))
    logger.info(f"Webhook payment.captured: user {user.id}, plan {plan}, payment {payment_id}, activated={activated}")

    return {"status": "processed" if activated else "already_processed"}


# ============================================================
# GET /api/payments/history
# Returns the current user's past successful payments, most
# recent first. Powers the "Payment & Subscription" history
# list on the dashboard.
# ============================================================
@router.get("/payments/history")
async def payment_history(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    transactions = (
        db.query(Transaction)
        .filter(Transaction.user_id == current_user.id)
        .order_by(Transaction.created_at.desc())
        .all()
    )

    return {
        "transactions": [
            {
                "id": t.id,
                "plan": t.plan,
                "plan_label": PLANS.get(t.plan, {}).get("label", t.plan.title()),
                "amount_paise": t.amount_paise,
                "coupon_code": t.coupon_code,
                "discount_percent": t.discount_percent,
                "interviews_granted": t.interviews_granted if t.interviews_granted is not None else PLANS.get(t.plan, {}).get("interviews"),
                "currency": t.currency,
                "razorpay_payment_id": t.razorpay_payment_id,
                "status": t.status,
                "active_until": to_utc_iso(t.active_until),
                "created_at": to_utc_iso(t.created_at)
            }
            for t in transactions
        ]
    }