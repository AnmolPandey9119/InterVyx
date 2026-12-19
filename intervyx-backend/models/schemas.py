# ============================================================
# Pydantic Schemas
# File: models/schemas.py
# Defines request/response shapes for the API
# ============================================================

from pydantic import BaseModel, EmailStr, field_serializer
from typing import Optional, List
from datetime import datetime, timezone


def _serialize_utc(dt: Optional[datetime]) -> Optional[str]:
    """See models/database.py:to_utc_iso — same fix, needed here too because
    these Pydantic response models serialize datetimes independently of the
    plain-dict endpoints (FastAPI calls .isoformat() on the naive UTC
    datetime otherwise, which the browser then misreads as local time)."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


# ============================================================
# AUTH SCHEMAS
# ============================================================
class UserRegister(BaseModel):
    name: str
    email: EmailStr
    password: str
    # 'individual' (default) or 'organization' (college/institute signup).
    account_type: Optional[str] = "individual"
    # Organization signup only: `email` is the student's PERSONAL email (login),
    # these two identify the college and the college-issued email.
    org_name: Optional[str] = None
    org_email: Optional[str] = None

class UserLogin(BaseModel):
    email: EmailStr
    password: str
    # 'individual' | 'organization'. None = no tab check (older clients).
    account_type: Optional[str] = None

class UserResponse(BaseModel):
    id: int
    name: str
    email: str
    is_verified: bool
    profile_picture: Optional[str] = None
    organization_id: Optional[int] = None
    subscription_plan: Optional[str] = None
    subscription_active_until: Optional[datetime] = None
    created_at: datetime

    @field_serializer('subscription_active_until', 'created_at')
    def _fix_timezone(self, dt: Optional[datetime]) -> Optional[str]:
        return _serialize_utc(dt)

    class Config:
        from_attributes = True

class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserResponse

class MessageResponse(BaseModel):
    message: str


# ============================================================
# PROFILE SCHEMAS (Personal Info section)
# ============================================================
class UpdateProfileRequest(BaseModel):
    """Both fields optional — only what's sent gets changed.
    Email is NOT editable here; changing email goes through the
    separate OTP-verified change-email flow below."""
    name: Optional[str] = None
    profile_picture: Optional[str] = None  # base64 data URL

class ChangeEmailRequest(BaseModel):
    """Step 1: request an OTP be sent to the NEW email address."""
    new_email: EmailStr

class ChangeEmailVerify(BaseModel):
    """Step 2: verify the OTP sent to the new email, then swap it in."""
    new_email: EmailStr
    otp: str

class ChangePasswordRequest(BaseModel):
    """Change password while already logged in — requires the current
    password as proof, unlike the OTP-based forgot-password flow."""
    current_password: str
    new_password: str


# ============================================================
# OTP SCHEMAS
# ============================================================
class SendEmailOTPRequest(BaseModel):
    """Step 1 of signup: send an OTP to an email before the account exists."""
    email: EmailStr                                # personal email for organization signups
    account_type: Optional[str] = "individual"   # 'individual' | 'organization'
    org_name: Optional[str] = None                 # organization signup only
    org_email: Optional[str] = None                # organization signup only

class VerifyEmailOTPRequest(BaseModel):
    """Step 2 of signup: verify that OTP. On success, the email is marked
    verified for a short window so /auth/register can be called next."""
    email: EmailStr
    otp: str
    account_type: Optional[str] = "individual"   # 'individual' | 'organization'
    org_name: Optional[str] = None                 # organization signup only
    org_email: Optional[str] = None                # organization signup only

class ForgotPasswordRequest(BaseModel):
    email: EmailStr

class ForgotPasswordReset(BaseModel):
    email: EmailStr
    otp: str
    new_password: str


# ============================================================
# VOICE SCHEMAS
# ============================================================
class SpeakRequest(BaseModel):
    text: str
    speed: float = 1.0


# ============================================================
# INTERVIEW SCHEMAS
# ============================================================
class InterviewCreate(BaseModel):
    role: str
    difficulty: str
    duration_limit: int = 300
    sector: Optional[str] = "private"  # "private" or "government"
    government_domain: Optional[str] = None
    government_role: Optional[str] = None
    biodata: Optional[str] = None
    biodata_source: Optional[str] = None
    candidate_summary: Optional[str] = None
    target_company: Optional[str] = None  # optional, private sector only
    interview_round: Optional[str] = "mixed"  # 'technical' | 'hr' | 'mixed' — private sector only
    # Top of the resume text (private sector), so the server can check that the
    # name on the resume matches the account name. Used for that check, NOT stored.
    resume_text: Optional[str] = None

class QuestionAnswer(BaseModel):
    question_text: str
    answer_text: str
    order_index: int = 0

class FailInterviewRequest(BaseModel):
    """Frontend reports why an interview couldn't finish — network drop,
    Groq/API error, mic/camera failure, tab closed mid-session, etc."""
    reason: str

class InterviewResponse(BaseModel):
    id: int
    role: str
    difficulty: str
    status: str
    overall_score: Optional[float]
    started_at: datetime
    completed_at: Optional[datetime]
    sector: Optional[str]
    government_domain: Optional[str]
    government_role: Optional[str]
    biodata: Optional[str]
    biodata_source: Optional[str]
    candidate_summary: Optional[str]
    target_company: Optional[str] = None
    interview_round: Optional[str] = None
    failure_reason: Optional[str] = None

    @field_serializer('started_at', 'completed_at')
    def _fix_timezone(self, dt: Optional[datetime]) -> Optional[str]:
        return _serialize_utc(dt)

    class Config:
        from_attributes = True


# ============================================================
# ADMIN SCHEMAS
# ============================================================
class AdminLogin(BaseModel):
    username: str
    password: str

class AdminToken(BaseModel):
    access_token: str
    token_type: str = "bearer"

class AdminUserUpdate(BaseModel):
    """All fields optional — only what's sent gets changed."""
    name: Optional[str] = None
    email: Optional[EmailStr] = None
    is_verified: Optional[bool] = None
    new_password: Optional[str] = None

class AdminInterviewUpdate(BaseModel):
    role: Optional[str] = None
    difficulty: Optional[str] = None
    status: Optional[str] = None
    overall_score: Optional[float] = None
    sector: Optional[str] = None
    government_domain: Optional[str] = None
    government_role: Optional[str] = None
    candidate_summary: Optional[str] = None

class AdminQuestionUpdate(BaseModel):
    question_text: Optional[str] = None
    answer_text: Optional[str] = None
    order_index: Optional[int] = None

class AdminFeedbackUpdate(BaseModel):
    overall_score: Optional[float] = None
    hiring_recommendation: Optional[str] = None
    summary: Optional[str] = None
    technical_score: Optional[float] = None
    soft_skills_score: Optional[float] = None
    eye_contact_score: Optional[float] = None
    confidence_score: Optional[float] = None
    engagement_score: Optional[float] = None
    strengths: Optional[str] = None
    areas_to_improve: Optional[str] = None
    next_steps: Optional[str] = None


# ============================================================
# FEEDBACK SCHEMAS
# ============================================================
class FeedbackCreate(BaseModel):
    overall_score: float
    hiring_recommendation: Optional[str] = None
    summary: Optional[str] = None
    technical_score: float = 0
    soft_skills_score: float = 0
    eye_contact_score: Optional[float] = None
    confidence_score: Optional[float] = None
    engagement_score: Optional[float] = None
    strengths: Optional[List[str]] = []
    areas_to_improve: Optional[List[str]] = []
    next_steps: Optional[str] = None
    personal_note: Optional[str] = None
    integrity_flags: Optional[dict] = None


# ============================================================
# ORGANIZATION SCHEMAS (admin only)
# ============================================================
class AdminOrganizationCreate(BaseModel):
    name: str
    interviews_per_student: Optional[int] = None   # defaults to models/plans.py DEFAULT_ORG_INTERVIEWS_PER_STUDENT
    valid_days: int = 30                           # plan validity, counted from today
    max_students: Optional[int] = None             # None = no cap
    contact_name: Optional[str] = None
    contact_email: Optional[str] = None
    notes: Optional[str] = None

class AdminOrganizationUpdate(BaseModel):
    """All fields optional — only what's sent gets changed."""
    name: Optional[str] = None
    interviews_per_student: Optional[int] = None
    active_until: Optional[datetime] = None        # set a new expiry date directly
    extend_days: Optional[int] = None              # OR push the expiry out by N days
    reset_quota: Optional[bool] = None             # True = start a fresh term today (everyone's count restarts)
    max_students: Optional[int] = None
    unlimited_students: Optional[bool] = None      # True = remove the student cap
    is_active: Optional[bool] = None
    contact_name: Optional[str] = None
    contact_email: Optional[str] = None
    notes: Optional[str] = None

class AdminAssignStudents(BaseModel):
    """Assign existing users to an organization, by email."""
    emails: List[str]

class AdminUserOrganization(BaseModel):
    """organization_id = null makes the user an individual again."""
    organization_id: Optional[int] = None

class AdminOrganizationEmails(BaseModel):
    """College-provided student emails to whitelist under an organization."""
    emails: List[str]