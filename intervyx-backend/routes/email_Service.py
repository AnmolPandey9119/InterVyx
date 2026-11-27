# ============================================================
# Email Service (Brevo transactional email)
# File: services/email_service.py
#
# Sends OTP emails via Brevo's HTTP API. Kept in its own module
# so it's a drop-in swap later — e.g. if you move to sending OTPs
# via SMS, or generate them with a dedicated library like `pyotp`
# instead of the random-digit generator in models/otp_utils.py,
# nothing outside this file and otp_utils.py needs to change.
# ============================================================

import html
import logging
import os
import httpx

import config

logger = logging.getLogger(__name__)

BREVO_ENDPOINT = "https://api.brevo.com/v3/smtp/email"

# Subject/body copy per purpose, so one function handles all 3 OTP flows
_PURPOSE_COPY = {
    "register": {
        "subject": "Verify your Intervyx account",
        "heading": "Confirm your email",
        "body": "Use the code below to verify your email and finish creating your Intervyx account.",
    },
    "login": {
        "subject": "Your Intervyx login code",
        "heading": "Log in to Intervyx",
        "body": "Use the code below to log in to your Intervyx account.",
    },
    "reset_password": {
        "subject": "Reset your Intervyx password",
        "heading": "Reset your password",
        "body": "Use the code below to reset your Intervyx password. If you didn't request this, you can ignore this email.",
    },
    "org_portal_setup": {
        "subject": "Set up your Intervyx organization portal login",
        "heading": "Verify your organization email",
        "body": "Use the code below to verify this email and set the password for your Intervyx organization portal, where you can review your students' performance.",
    },
    "org_reset_password": {
        "subject": "Reset your Intervyx organization portal password",
        "heading": "Reset your password",
        "body": "Use the code below to reset the password of your Intervyx organization portal. If you didn't request this, you can ignore this email.",
    },
    "change_email": {
        "subject": "Verify your new email for Intervyx",
        "heading": "Confirm your new email",
        "body": "Use the code below to confirm this is your new email address for your Intervyx account.",
    },
}


def _build_html(name: str, otp: str, purpose: str) -> str:
    copy = _PURPOSE_COPY.get(purpose, _PURPOSE_COPY["login"])
    return f"""
    <div style="font-family: Arial, sans-serif; max-width: 480px; margin: 0 auto; padding: 24px;">
      <h2 style="color:#111;">{copy['heading']}</h2>
      <p>Hi {name or 'there'},</p>
      <p>{copy['body']}</p>
      <div style="font-size: 32px; font-weight: 700; letter-spacing: 8px; background:#f4f4f7; padding: 16px 24px; border-radius: 8px; text-align:center; margin: 20px 0;">
        {otp}
      </div>
      <p style="color:#666; font-size: 14px;">This code expires in {config.OTP_EXPIRY_MINUTES} minutes. Do not share it with anyone.</p>
      <p style="color:#999; font-size: 12px; margin-top: 32px;">If you didn't request this, you can safely ignore this email.</p>
    </div>
    """


async def send_otp_email(to_email: str, otp: str, purpose: str, name: str = "") -> bool:
    """
    Send an OTP email via Brevo. Returns True on success, False on failure
    (caller decides whether a failure should block the request or just be logged).
    """
    if not config.BREVO_API_KEY:
        # Fail loudly in logs but don't crash the request — lets you develop
        # locally without a Brevo key by reading the OTP from the server logs.
        logger.warning(f"BREVO_API_KEY not set. OTP for {to_email} ({purpose}): {otp}")
        return False

    copy = _PURPOSE_COPY.get(purpose, _PURPOSE_COPY["login"])

    payload = {
        "sender": {"name": config.BREVO_SENDER_NAME, "email": config.BREVO_SENDER_EMAIL},
        "to": [{"email": to_email, "name": name or to_email}],
        "subject": copy["subject"],
        "htmlContent": _build_html(name, otp, purpose),
    }

    headers = {
        "accept": "application/json",
        "api-key": config.BREVO_API_KEY,
        "content-type": "application/json",
    }

    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.post(BREVO_ENDPOINT, json=payload, headers=headers)

        if response.status_code in (200, 201):
            logger.info(f"OTP email sent to {to_email} (purpose={purpose})")
            return True

        logger.error(f"Brevo send failed ({response.status_code}) for {to_email}: {response.text}")
        return False

    except httpx.HTTPError as e:
        logger.error(f"Brevo request error for {to_email}: {e}")
        return False


# ------------------------------------------------------------
# Organization: "your registration was approved" notification
# Sent when the admin approves a student who was blocked because
# their college had reached its max-students limit.
# ------------------------------------------------------------
async def send_org_approval_email(to_email: str, org_name: str) -> bool:
    """Best-effort notification. Returns True if sent. Never raises, so a
    mail problem can't undo the admin's approval."""
    if not config.BREVO_API_KEY:
        logger.warning(f"BREVO_API_KEY not set. Approval mail for {to_email} ({org_name}) not sent.")
        return False

    site = (os.getenv("FRONTEND_URL") or "https://intervyx-ai.vercel.app").rstrip("/")
    link = f"{site}/auth?type=organization"
    safe_org = html.escape(org_name or "your college")

    content = f"""
    <div style="font-family: Arial, sans-serif; max-width: 480px; margin: 0 auto; padding: 24px;">
      <h2 style="color:#111;">You're approved</h2>
      <p>Good news — your registration request for <strong>{safe_org}</strong> on Intervyx has been approved.</p>
      <p>You can now sign up from the <strong>College / Organization</strong> tab using this same email address,
         verify it with an OTP and set your password.</p>
      <p style="margin: 24px 0;">
        <a href="{link}" style="background:#111;color:#fff;padding:12px 22px;border-radius:8px;text-decoration:none;">Register now</a>
      </p>
      <p style="color:#999; font-size: 12px; margin-top: 32px;">If you didn't ask to join this college on Intervyx, you can ignore this email.</p>
    </div>
    """

    payload = {
        "sender": {"name": config.BREVO_SENDER_NAME, "email": config.BREVO_SENDER_EMAIL},
        "to": [{"email": to_email, "name": to_email}],
        "subject": f"Your Intervyx registration for {org_name or 'your college'} is approved",
        "htmlContent": content,
    }
    headers = {
        "accept": "application/json",
        "api-key": config.BREVO_API_KEY,
        "content-type": "application/json",
    }

    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.post(BREVO_ENDPOINT, json=payload, headers=headers)
        if response.status_code in (200, 201):
            logger.info(f"Approval email sent to {to_email}")
            return True
        logger.error(f"Brevo approval mail failed ({response.status_code}) for {to_email}: {response.text}")
        return False
    except httpx.HTTPError as e:
        logger.error(f"Brevo approval mail error for {to_email}: {e}")
        return False