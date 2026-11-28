# ============================================================
# Authentication Routes
# File: routes/auth.py
#
# Two account types (chosen on the login/signup page):
#   - Individual    : anyone can sign up with any permanent email.
#   - Organization  : college/institute students. Signup works ONLY for
#                     emails the admin saved under that organization
#                     (admin portal -> Organizations -> Allowed emails).
#                     The student verifies that email by OTP, sets a
#                     password and is placed under the college
#                     automatically. If the organization's max_students
#                     limit is full, signup is blocked and a request is
#                     raised in the admin portal until the admin approves.
#
# Flow:
#   1. POST /auth/send-email-otp      -> email an OTP (no account yet)
#   2. POST /auth/verify-email-otp    -> verify it; marks email as
#                                         verified for 30 min
#   3. POST /auth/register            -> creates the account, only
#                                         allowed if step 2 just succeeded
#   4. POST /auth/login               -> normal password login
#   5. Forgot password (OTP-based): /forgot-password/request + /reset
# ============================================================

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.orm import Session
from datetime import timedelta, datetime
import base64
import logging

import config
from models.database import get_db, User, Organization, OrganizationEmail
from models.rate_limiter import is_limited, record_failure, clear, get_client_ip, format_retry_after
from models.schemas import (
    UserRegister, UserLogin, Token, UserResponse, MessageResponse,
    SendEmailOTPRequest, VerifyEmailOTPRequest,
    ForgotPasswordRequest, ForgotPasswordReset,
    UpdateProfileRequest, ChangeEmailRequest, ChangeEmailVerify,
    ChangePasswordRequest,
)
from models.auth_utils import hash_password, verify_password, create_access_token, decode_access_token, validate_password_strength
from models.otp_utils import create_otp, verify_otp, can_resend, mark_email_verified, consume_email_verified
from models.email_utils import canonicalize_email, is_disposable_email
from routes.email_Service import send_otp_email

logger = logging.getLogger(__name__)
router = APIRouter()
security = HTTPBearer()


# ============================================================
# DEPENDENCY: Get current logged-in user from JWT token
# ============================================================
def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db)
) -> User:
    token = credentials.credentials
    payload = decode_access_token(token)

    if not payload:
        raise HTTPException(status_code=401, detail="Invalid or expired token")

    user_id = payload.get("user_id")
    user = db.query(User).filter(User.id == user_id).first()

    if not user:
        raise HTTPException(status_code=401, detail="User not found")

    return user


# ============================================================
# ORGANIZATION SIGNUP HELPERS
# ============================================================
ACCOUNT_TYPES = ("individual", "organization")


def _clean_account_type(value) -> str:
    value = (value or "individual").strip().lower()
    if value not in ACCOUNT_TYPES:
        raise HTTPException(status_code=400, detail="Invalid account type")
    return value


def _get_org_email_entry(db: Session, email: str):
    return db.query(OrganizationEmail).filter(OrganizationEmail.email == email).first()


def _check_org_signup_allowed(db: Session, email: str) -> OrganizationEmail:
    """Validates that `email` may sign up as an organization student and
    returns its whitelist entry. Raises a clear HTTPException otherwise.

    Rules:
      - the email must have been saved by the admin under an organization
      - the organization must be enabled
      - if the organization already has max_students registered students,
        the signup is blocked and parked as 'pending_approval' (shows up in
        the admin portal) until the admin approves it.
    """
    entry = _get_org_email_entry(db, email)
    if not entry:
        raise HTTPException(
            status_code=403,
            detail=("This email is not registered under any college/organization. "
                    "Please ask your college to share your email with InterVyx, "
                    "or sign up as an Individual."),
        )

    org = db.query(Organization).filter(Organization.id == entry.organization_id).first()
    if not org or not org.is_active:
        raise HTTPException(
            status_code=403,
            detail="Your college's InterVyx plan is currently disabled. Please contact your college.",
        )

    if entry.status == "registered":
        raise HTTPException(status_code=400, detail="This email is already registered. Please log in instead.")

    if entry.status == "approved":
        return entry   # admin explicitly approved this seat, limit doesn't apply

    seats_full = org.max_students is not None and len(org.members) >= org.max_students
    if seats_full:
        if entry.status != "pending_approval":
            entry.status = "pending_approval"
            entry.requested_at = datetime.utcnow()
            db.commit()
            logger.info(f"Org signup request parked (limit full): {email} -> org {org.id}")
        raise HTTPException(
            status_code=403,
            detail=(f"{org.name} has reached its student limit ({org.max_students}). "
                    "Your request has been sent for approval. You can register once it is approved."),
        )

    return entry


def _issue_token(user: User) -> Token:
    token = create_access_token(
        data={"user_id": user.id, "email": user.email},
        expires_delta=timedelta(minutes=config.ACCESS_TOKEN_EXPIRE_MINUTES)
    )
    return Token(access_token=token, user=UserResponse.model_validate(user))


# ============================================================
# ORGANIZATION SIGNUP: org name + org email + personal email
#   - org email must be on the admin's allowed list (and its org enabled)
#   - org name must match that email's organization
#   - the student's PERSONAL email gets the OTP and becomes the login
# ============================================================
def _norm_name(s) -> str:
    return " ".join((s or "").split()).lower()


def _resolve_org_signup(db: Session, personal_email: str, org_name, org_email_raw) -> OrganizationEmail:
    if not (org_name or "").strip() or not (org_email_raw or "").strip():
        raise HTTPException(status_code=400, detail="Please enter your organization name and organization email.")

    org_email = canonicalize_email(org_email_raw)
    entry = _check_org_signup_allowed(db, org_email)

    org = db.query(Organization).filter(Organization.id == entry.organization_id).first()
    if _norm_name(org_name) != _norm_name(org.name):
        raise HTTPException(
            status_code=400,
            detail="The organization name doesn't match the one registered for this organization email. Please check and try again.",
        )

    # The personal email must not itself be some college's allowed email
    # (other than the org email entered), or it would be tangled up with that college.
    if personal_email != org_email and _get_org_email_entry(db, personal_email):
        raise HTTPException(
            status_code=400,
            detail="Please use your personal email here (not a college email) in the Personal email field.",
        )
    return entry


# ============================================================
# STEP 1: SEND EMAIL OTP  (before account exists)
# ============================================================
@router.post("/auth/send-email-otp", response_model=MessageResponse)
async def send_email_otp(payload: SendEmailOTPRequest, db: Session = Depends(get_db)):
    email = canonicalize_email(payload.email)

    if is_disposable_email(email):
        raise HTTPException(status_code=400, detail="Please use a permanent email address, not a temporary/disposable one.")

    account_type = _clean_account_type(payload.account_type)

    existing = db.query(User).filter(User.email == email).first()
    if existing and existing.is_verified:
        raise HTTPException(status_code=400, detail="This email is already registered. Please log in instead.")

    if account_type == "organization":
        # Fail BEFORE sending any OTP if the org email isn't allowed / limit is full
        # / org name doesn't match. The OTP itself goes to the personal email.
        _resolve_org_signup(db, email, payload.org_name, payload.org_email)
    elif _get_org_email_entry(db, email):
        raise HTTPException(
            status_code=400,
            detail="This email belongs to a college/organization. Please use the Organization sign up.",
        )

    allowed, wait_seconds = can_resend(db, email, "register")
    if not allowed:
        raise HTTPException(status_code=429, detail=f"Please wait {wait_seconds}s before requesting another code.")

    otp = create_otp(db, email, "register")
    sent = await send_otp_email(email, otp, "register")

    if not sent and config.BREVO_API_KEY:
        raise HTTPException(status_code=502, detail="Could not send OTP email. Please try again.")

    return MessageResponse(message="A verification code has been sent to your email.")


# ============================================================
# STEP 2: VERIFY EMAIL OTP  (marks email verified for 30 min)
# ============================================================
@router.post("/auth/verify-email-otp", response_model=MessageResponse)
async def verify_email_otp(payload: VerifyEmailOTPRequest, db: Session = Depends(get_db)):
    email = canonicalize_email(payload.email)

    success, error = verify_otp(db, email, "register", payload.otp)
    if not success:
        raise HTTPException(status_code=400, detail=error)

    mark_email_verified(db, email)
    logger.info(f"Email verified (pre-signup): {email}")

    return MessageResponse(message="Email verified successfully.")


# ============================================================
# STEP 3: REGISTER  (only works right after step 2 succeeded)
# ============================================================
@router.post("/auth/register", response_model=Token)
async def register(payload: UserRegister, db: Session = Depends(get_db)):
    email = canonicalize_email(payload.email)
    account_type = _clean_account_type(payload.account_type)

    # Re-check the organization rules BEFORE consuming the OTP flag, so a
    # blocked student (limit full / not whitelisted) doesn't burn their
    # verification and can retry after approval.
    org_entry = None
    if account_type == "organization":
        org_entry = _resolve_org_signup(db, email, payload.org_name, payload.org_email)
    elif _get_org_email_entry(db, email):
        raise HTTPException(
            status_code=400,
            detail="This email belongs to a college/organization. Please use the Organization sign up.",
        )

    if not consume_email_verified(db, email):
        raise HTTPException(
            status_code=400,
            detail="Please verify your email with the OTP before creating your account."
        )

    is_valid, error = validate_password_strength(payload.password)
    if not is_valid:
        raise HTTPException(status_code=400, detail=error)

    existing = db.query(User).filter(User.email == email).first()
    if existing:
        if existing.is_verified:
            raise HTTPException(status_code=400, detail="Email already registered")
        # An old unverified row from a previous flow — reuse it
        existing.name = payload.name
        existing.password_hash = hash_password(payload.password)
        existing.is_verified = True
        user = existing
    else:
        user = User(
            name=payload.name,
            email=email,
            password_hash=hash_password(payload.password),
            is_verified=True,  # email was already verified in step 2
        )
        db.add(user)
        db.flush()   # need user.id for the whitelist entry

    if org_entry is not None:
        # Student lands directly under their college — this is what makes
        # them show up inside that organization in the admin portal.
        now = datetime.utcnow()
        user.organization_id = org_entry.organization_id
        user.organization_joined_at = now
        user.org_email = org_entry.email
        org_entry.status = "registered"
        org_entry.user_id = user.id
        org_entry.registered_at = now

    db.commit()
    db.refresh(user)

    logger.info(f"New {account_type} user registered: {user.email}")
    return _issue_token(user)


# ============================================================
# LOGIN (password)
# ============================================================
@router.post("/auth/login", response_model=Token)
async def login(payload: UserLogin, request: Request, db: Session = Depends(get_db)):
    email = canonicalize_email(payload.email)
    ip = get_client_ip(request)

    # Per-IP: guards against one attacker hammering many accounts.
    # Per-email: guards against one account being targeted from many IPs.
    # Checked before touching the DB/bcrypt so a blocked caller costs us
    # almost nothing to reject.
    ip_key = f"login_ip:{ip}"
    email_key = f"login_email:{email}"

    limited, retry_after = is_limited(ip_key, max_attempts=20, window_seconds=900)
    if not limited:
        limited, retry_after = is_limited(email_key, max_attempts=5, window_seconds=900)

    if limited:
        raise HTTPException(
            status_code=429,
            detail=f"Too many login attempts. Please try again in {format_retry_after(retry_after)}."
        )

    user = db.query(User).filter(User.email == email).first()

    if not user or not verify_password(payload.password, user.password_hash):
        record_failure(ip_key, window_seconds=900)
        record_failure(email_key, window_seconds=900)

        # Organization tab, no account yet, but the college has saved this
        # email: tell the student what to do instead of a vague error. This
        # reveals nothing new — the org signup flow already tells people
        # whether an email is on a college's list. (Still counted as a
        # failure above, so it can't be used to probe emails quickly.)
        if not user and (payload.account_type or "").strip().lower() == "organization":
            entry = _get_org_email_entry(db, email)
            if entry and not entry.user_id:
                if entry.status == "pending_approval":
                    raise HTTPException(
                        status_code=403,
                        detail="Your registration request is waiting for approval. You'll get an email once it's approved.",
                    )
                if entry.status in ("invited", "approved"):
                    raise HTTPException(
                        status_code=403,
                        detail="No account yet for this college email. Please use 'Register' to set your password first.",
                    )
        raise HTTPException(status_code=401, detail="Incorrect email or password")

    if not user.is_verified:
        # Not a credential failure, so it doesn't count against the limiter —
        # a legitimate user who just hasn't verified yet shouldn't get locked out.
        raise HTTPException(status_code=403, detail="Please verify your email before logging in")

    # Login-tab check (only when the client says which tab was used). Done
    # AFTER the password check, so it can't be used to discover which
    # emails exist. It's not a credential failure, so no rate-limit hit.
    login_type = (payload.account_type or "").strip().lower()
    if login_type == "individual" and user.organization_id:
        raise HTTPException(
            status_code=403,
            detail="This account belongs to a college/organization. Please use the Organization login."
        )
    if login_type == "organization" and not user.organization_id:
        raise HTTPException(
            status_code=403,
            detail="This account is not linked to any college/organization. Please use the Individual login."
        )

    clear(email_key)
    logger.info(f"User logged in: {user.email}")
    return _issue_token(user)


# ============================================================
# FORGOT PASSWORD — step 1: request a code
# ============================================================
@router.post("/auth/forgot-password/request", response_model=MessageResponse)
async def forgot_password_request(payload: ForgotPasswordRequest, db: Session = Depends(get_db)):
    email = canonicalize_email(payload.email)
    user = db.query(User).filter(User.email == email).first()

    if user and user.is_verified:
        allowed, wait_seconds = can_resend(db, email, "reset_password")
        if not allowed:
            raise HTTPException(status_code=429, detail=f"Please wait {wait_seconds}s before requesting another code.")

        otp = create_otp(db, email, "reset_password")
        await send_otp_email(email, otp, "reset_password", name=user.name)

    # Same message whether or not the account exists — avoids leaking which emails are registered
    return MessageResponse(message="If that email is registered, a reset code has been sent.")


# ============================================================
# FORGOT PASSWORD — step 2: verify code + set new password
# ============================================================
@router.post("/auth/forgot-password/reset", response_model=MessageResponse)
async def forgot_password_reset(payload: ForgotPasswordReset, db: Session = Depends(get_db)):
    email = canonicalize_email(payload.email)
    user = db.query(User).filter(User.email == email).first()
    if not user:
        raise HTTPException(status_code=400, detail="Incorrect or expired code")

    is_valid, error = validate_password_strength(payload.new_password)
    if not is_valid:
        raise HTTPException(status_code=400, detail=error)

    success, error = verify_otp(db, email, "reset_password", payload.otp)
    if not success:
        raise HTTPException(status_code=400, detail=error)

    user.password_hash = hash_password(payload.new_password)
    db.commit()

    logger.info(f"Password reset: {user.email}")
    return MessageResponse(message="Password updated successfully. Please log in.")


# ============================================================
# GET CURRENT USER
# ============================================================
@router.get("/auth/me", response_model=UserResponse)
async def get_me(current_user: User = Depends(get_current_user)):
    return UserResponse.model_validate(current_user)


# ============================================================
# UPDATE PROFILE — name and/or profile picture
# (Email is intentionally NOT handled here — see change-email
# flow below, which requires OTP verification.)
# ============================================================
@router.put("/auth/profile", response_model=UserResponse)
async def update_profile(
    payload: UpdateProfileRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if payload.name is not None:
        name = payload.name.strip()
        if not name:
            raise HTTPException(status_code=400, detail="Name cannot be empty")
        if len(name) > 100:
            raise HTTPException(status_code=400, detail="Name is too long")
        current_user.name = name

    if payload.profile_picture is not None:
        pic = payload.profile_picture.strip()
        if pic == "":
            # Empty string = explicit removal
            current_user.profile_picture = None
        else:
            if not pic.startswith("data:image/"):
                raise HTTPException(status_code=400, detail="Profile picture must be an image data URL")

            try:
                _, b64_data = pic.split(",", 1)
                decoded_size = len(base64.b64decode(b64_data, validate=True))
            except Exception:
                raise HTTPException(status_code=400, detail="Invalid image data")

            if decoded_size > config.MAX_PROFILE_PICTURE_BYTES:
                max_kb = config.MAX_PROFILE_PICTURE_BYTES // 1024
                raise HTTPException(status_code=400, detail=f"Image is too large. Please use an image under {max_kb}KB.")

            current_user.profile_picture = pic

    db.commit()
    db.refresh(current_user)
    logger.info(f"Profile updated: {current_user.email}")
    return UserResponse.model_validate(current_user)


# ============================================================
# CHANGE PASSWORD — while logged in (requires current password)
# For users who forgot their password entirely, see the OTP-based
# forgot-password flow above instead.
# ============================================================
@router.post("/auth/change-password", response_model=MessageResponse)
async def change_password(
    payload: ChangePasswordRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not verify_password(payload.current_password, current_user.password_hash):
        raise HTTPException(status_code=400, detail="Current password is incorrect")

    is_valid, error = validate_password_strength(payload.new_password)
    if not is_valid:
        raise HTTPException(status_code=400, detail=error)

    if verify_password(payload.new_password, current_user.password_hash):
        raise HTTPException(status_code=400, detail="New password must be different from your current password")

    current_user.password_hash = hash_password(payload.new_password)
    db.commit()

    logger.info(f"Password changed: {current_user.email}")
    return MessageResponse(message="Password updated successfully.")


# ============================================================
# CHANGE EMAIL — step 1: send an OTP to the NEW email
# ============================================================
@router.post("/auth/change-email/request", response_model=MessageResponse)
async def change_email_request(
    payload: ChangeEmailRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    new_email = canonicalize_email(payload.new_email)

    if current_user.organization_id:
        raise HTTPException(
            status_code=403,
            detail="Your email is managed by your college/organization and can't be changed here. Please contact your college.",
        )

    if is_disposable_email(new_email):
        raise HTTPException(status_code=400, detail="Please use a permanent email address, not a temporary/disposable one.")

    if new_email == canonicalize_email(current_user.email):
        raise HTTPException(status_code=400, detail="That's already your current email")

    existing = db.query(User).filter(User.email == new_email).first()
    if existing:
        raise HTTPException(status_code=400, detail="This email is already in use by another account")

    allowed, wait_seconds = can_resend(db, new_email, "change_email")
    if not allowed:
        raise HTTPException(status_code=429, detail=f"Please wait {wait_seconds}s before requesting another code.")

    otp = create_otp(db, new_email, "change_email")
    sent = await send_otp_email(new_email, otp, "change_email", name=current_user.name)

    if not sent and config.BREVO_API_KEY:
        raise HTTPException(status_code=502, detail="Could not send verification email. Please try again.")

    return MessageResponse(message=f"A verification code has been sent to {new_email}.")


# ============================================================
# CHANGE EMAIL — step 2: verify the OTP, then swap the email
# ============================================================
@router.post("/auth/change-email/verify", response_model=Token)
async def change_email_verify(
    payload: ChangeEmailVerify,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    new_email = canonicalize_email(payload.new_email)

    success, error = verify_otp(db, new_email, "change_email", payload.otp)
    if not success:
        raise HTTPException(status_code=400, detail=error)

    # Re-check in case someone else claimed this email while the OTP was pending
    existing = db.query(User).filter(User.email == new_email).first()
    if existing and existing.id != current_user.id:
        raise HTTPException(status_code=400, detail="This email is already in use by another account")

    current_user.email = new_email
    db.commit()
    db.refresh(current_user)

    logger.info(f"Email changed for user {current_user.id}: now {current_user.email}")

    # Issue a fresh token — the old one's "email" claim is now stale
    return _issue_token(current_user)