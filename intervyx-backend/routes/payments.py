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
# ============================================================

import hashlib
import hmac
import json
import logging
import os
from datetime import datetime, timedelta

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from models.database import get_db, User, Transaction, to_utc_iso
from models.plans import PLANS, personal_window
from routes.auth import get_current_user

logger = logging.getLogger(__name__)
router = APIRouter()

RAZORPAY_API_BASE = "https://api.razorpay.com/v1"

def _razorpay_auth():
    key_id = os.environ.get("RAZORPAY_KEY_ID")
    key_secret = os.environ.get("RAZORPAY_KEY_SECRET")
    if not key_id or not key_secret:
        raise HTTPException(status_code=500, detail="Razorpay keys not configured")
    return key_id, key_secret


# ============================================================
# POST /api/payments/create-order
# ============================================================
@router.post("/payments/create-order")
async def create_order(
    request: dict,
    current_user: User = Depends(get_current_user)
):
    plan = request.get("plan")
    if plan not in PLANS:
        raise HTTPException(status_code=400, detail="Invalid plan. Use 'weekly' or 'monthly'.")

    key_id, key_secret = _razorpay_auth()
    plan_info = PLANS[plan]

    async with httpx.AsyncClient() as client:
        response = await client.post(
            f"{RAZORPAY_API_BASE}/orders",
            auth=(key_id, key_secret),
            json={
                "amount": plan_info["amount_paise"],
                "currency": "INR",
                # Razorpay requires receipts to be unique and <=40 chars.
                "receipt": f"hv_{current_user.id}_{int(datetime.utcnow().timestamp())}",
                "notes": {
                    "user_id": str(current_user.id),
                    "email": current_user.email,
                    "plan": plan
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
        "plan_label": plan_info["label"]
    }


# ============================================================
# POST /api/payments/verify
# ============================================================
def _activate_subscription(db: Session, user: User, plan: str, order_id: str, payment_id: str) -> bool:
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

    db.add(Transaction(
        user_id=user.id,
        plan=plan,
        amount_paise=plan_info["amount_paise"],
        interviews_granted=plan_info["interviews"],
        currency="INR",
        razorpay_order_id=order_id,
        razorpay_payment_id=payment_id,
        status="success",
        active_until=user.subscription_active_until
    ))
    db.commit()
    return True


# ============================================================
# POST /api/payments/verify
# ============================================================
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

    _, key_secret = _razorpay_auth()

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

    # Signature is genuine — activate the subscription (idempotent: if the
    # webhook already processed this payment_id, this just confirms it).
    _activate_subscription(db, current_user, plan, order_id, payment_id)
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

    activated = _activate_subscription(db, user, plan, order_id, payment_id)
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