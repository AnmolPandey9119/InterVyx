# ============================================================
# Database Models
# File: models/database.py
# Defines all tables: Users, Interviews, Resumes, Feedback
# ============================================================

from sqlalchemy import create_engine, Column, Integer, String, Float, Text, DateTime, ForeignKey, Boolean, inspect, text
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker, relationship
from datetime import datetime, timezone

import config


def to_utc_iso(dt):
    """Serializes a datetime to an ISO string the browser will parse correctly.

    Every timestamp in this app is stored via datetime.utcnow(), which
    returns a "naive" datetime (no timezone attached) that nonetheless
    represents UTC. Calling .isoformat() on that directly produces a string
    like "2026-07-30T05:49:12" with no "Z"/offset — JavaScript's Date parser
    then treats a string like that as LOCAL time instead of UTC, so it never
    gets shifted to the viewer's actual timezone (e.g. IST) and the raw UTC
    value gets displayed as-is. Attaching tzinfo=utc before formatting fixes
    that: the string becomes "...T05:49:12+00:00", which every JS Date
    parser correctly converts to the browser's local time.
    """
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()

# ============================================================
# DATABASE SETUP
# ============================================================
# SQLite needs check_same_thread=False; Postgres (Neon) doesn't
# accept that arg at all, so only pass it when actually on SQLite.
connect_args = {"check_same_thread": False} if config.DATABASE_URL.startswith("sqlite") else {}

if config.DATABASE_URL.startswith("sqlite"):
    # Local development: keep SQLite exactly as it was.
    engine = create_engine(
        config.DATABASE_URL,
        connect_args=connect_args,
        pool_pre_ping=True,
    )
else:
    # Postgres (Neon). A bounded pool so a burst of students can never open
    # more connections than the free Neon plan allows; stale connections are
    # checked before use (Neon auto-suspends) and recycled every 5 minutes.
    # Use Neon's POOLED connection string (host contains "-pooler") in DATABASE_URL.
    engine = create_engine(
        config.DATABASE_URL,
        connect_args=connect_args,
        pool_size=10,
        max_overflow=10,
        pool_pre_ping=True,
        pool_recycle=300,
    )

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


# ============================================================
# USER TABLE
# ============================================================
class User(Base):
    __tablename__ = "users"

    id               = Column(Integer, primary_key=True, index=True)
    name             = Column(String, nullable=False)
    email            = Column(String, unique=True, index=True, nullable=False)
    password_hash    = Column(String, nullable=False)
    is_verified      = Column(Boolean, default=False, nullable=False)
    # Stored as a base64 data URL (e.g. "data:image/jpeg;base64,...").
    # Frontend resizes/compresses before upload — see MAX_PROFILE_PICTURE_BYTES
    # in config.py for the enforced size cap.
    profile_picture  = Column(Text, nullable=True)

    # Subscription tracking — Weekly ₹149 (7 days, 15 interviews) /
    # Monthly ₹499 (30 days, 60 interviews), one-time pass, no auto-renewal.
    # "plan" is 'weekly' or 'monthly'; access is valid up to (and hard-cuts
    # off at) active_until, OR when the plan's interviews are used up —
    # whichever comes first. The numbers live in models/plans.py.
    subscription_plan         = Column(String, nullable=True)
    subscription_active_until = Column(DateTime, nullable=True)

    # Current individual-plan "window": when it started and how many
    # interviews it includes in total (stacked if the user buys again while
    # still active). Interviews started on/after plan_window_start count
    # against plan_interviews_total. NULL for accounts that bought under the
    # old unlimited model — models/plans.py handles that fallback.
    plan_window_start      = Column(DateTime, nullable=True)
    plan_interviews_total  = Column(Integer, nullable=True)

    # Organization membership. NULL = individual user. Set ONLY by the admin
    # (admin portal -> Organizations); users cannot join an organization
    # themselves. A member's interviews are covered by the organization's plan.
    organization_id        = Column(Integer, ForeignKey("organizations.id"), nullable=True, index=True)
    organization_joined_at = Column(DateTime, nullable=True)
    # The college-issued email this student registered under (checked against
    # the organization's allowed list). `email` above is their PERSONAL email:
    # it receives the OTP and is used to log in. NULL for individuals and for
    # older org students whose login email IS their college email.
    org_email              = Column(String, nullable=True)

    created_at       = Column(DateTime, default=datetime.utcnow)

    # Relationships
    interviews = relationship("Interview", back_populates="user", cascade="all, delete")
    transactions = relationship("Transaction", back_populates="user", cascade="all, delete")
    organization = relationship("Organization", back_populates="members")


# ============================================================
# ORGANIZATION TABLE
# An organization plan is created and managed ONLY from the admin portal
# (college, training institute, company...). Admin assigns existing
# students to it; every member gets `interviews_per_student` interviews
# until `active_until`. A user with organization_id = NULL is an individual.
# ============================================================
class Organization(Base):
    __tablename__ = "organizations"

    id                      = Column(Integer, primary_key=True, index=True)
    name                    = Column(String, unique=True, index=True, nullable=False)

    interviews_per_student  = Column(Integer, nullable=False, default=60)
    starts_at               = Column(DateTime, default=datetime.utcnow, nullable=False)
    active_until            = Column(DateTime, nullable=False)
    is_active               = Column(Boolean, default=True, nullable=False)

    # Optional cap on how many students can be assigned (NULL = no cap).
    max_students            = Column(Integer, nullable=True)

    contact_name            = Column(String, nullable=True)
    contact_email           = Column(String, nullable=True)
    notes                   = Column(Text, nullable=True)

    created_at              = Column(DateTime, default=datetime.utcnow)

    members = relationship("User", back_populates="organization")

    # Emails the college has handed to us. Only these emails can sign up
    # through the "Organization" tab of the signup form.
    allowed_emails = relationship(
        "OrganizationEmail", back_populates="organization", cascade="all, delete-orphan"
    )


# ============================================================
# ORGANIZATION ALLOWED EMAIL TABLE
# The college gives us the student emails; the admin saves them here under
# that organization. Organization signup works ONLY for these emails.
#
# status lifecycle:
#   invited           -> saved by admin, student hasn't registered yet
#   pending_approval  -> student tried to register but the organization's
#                        max_students limit was already full. The request
#                        waits here until the admin approves it.
#   approved          -> admin approved this one extra seat; the student may
#                        now register even though the limit is full
#   registered        -> student registered and is a member of the organization
#
# Emails are stored canonicalized (models/email_utils.canonicalize_email) and
# are globally unique: one email can belong to one organization only.
# ============================================================
class OrganizationEmail(Base):
    __tablename__ = "organization_emails"

    id              = Column(Integer, primary_key=True, index=True)
    organization_id = Column(Integer, ForeignKey("organizations.id"), nullable=False, index=True)
    email           = Column(String, unique=True, index=True, nullable=False)

    status          = Column(String, default="invited", nullable=False)
    user_id         = Column(Integer, ForeignKey("users.id"), nullable=True)

    requested_at    = Column(DateTime, nullable=True)   # when it hit the limit (pending_approval)
    approved_at     = Column(DateTime, nullable=True)
    registered_at   = Column(DateTime, nullable=True)
    created_at      = Column(DateTime, default=datetime.utcnow)

    organization = relationship("Organization", back_populates="allowed_emails")


# ============================================================
# ORGANIZATION PORTAL ACCOUNT
# Login for the college side (org-portal page). The login email is the
# organization's contact_email that the admin saved in the admin portal.
# One row per email; the same email can manage several organizations if
# the admin set it as contact_email on more than one. The password is set
# by the college itself (OTP-verified), the admin never sees it.
# If the admin changes an organization's contact_email, the old email
# simply stops matching and loses access; the new email sets up fresh.
# ============================================================
class OrganizationAdmin(Base):
    __tablename__ = "organization_admins"

    id            = Column(Integer, primary_key=True, index=True)
    email         = Column(String, unique=True, index=True, nullable=False)   # canonicalized
    password_hash = Column(String, nullable=False)
    created_at    = Column(DateTime, default=datetime.utcnow)
    last_login_at = Column(DateTime, nullable=True)


# ============================================================
# TRANSACTION TABLE
# One row per successful (signature-verified) Razorpay payment.
# This is the permanent purchase history — separate from
# User.subscription_plan / subscription_active_until, which only
# track the CURRENT active plan and get overwritten on renewal.
# ============================================================
class Transaction(Base):
    __tablename__ = "transactions"

    id                   = Column(Integer, primary_key=True, index=True)
    user_id              = Column(Integer, ForeignKey("users.id"), nullable=False)

    plan                 = Column(String, nullable=False)   # "weekly" or "monthly"
    amount_paise         = Column(Integer, nullable=False)  # amount actually paid, in paise
    currency             = Column(String, default="INR", nullable=False)

    razorpay_order_id    = Column(String, nullable=False)
    razorpay_payment_id  = Column(String, nullable=False, unique=True, index=True)

    interviews_granted   = Column(Integer, nullable=True)   # interviews this purchase added (NULL on pre-quota-model rows)

    status               = Column(String, default="success", nullable=False)  # only successful payments are ever stored
    active_until          = Column(DateTime, nullable=False)  # subscription_active_until AFTER this payment was applied

    # Discount applied at checkout (NULL = paid full price). amount_paise above is
    # what was actually charged, so a 100%-off coupon shows 0 here.
    coupon_code          = Column(String, nullable=True, index=True)
    discount_percent     = Column(Integer, nullable=True)

    # True  = taken with LIVE Razorpay keys (rzp_live_...), i.e. real revenue.
    # False = taken with TEST keys. NULL  = recorded before this column existed
    # (treated as test: the GST turnover tracker only counts is_live == True).
    is_live              = Column(Boolean, nullable=True)

    created_at           = Column(DateTime, default=datetime.utcnow)

    # Relationships
    user = relationship("User", back_populates="transactions")


# ============================================================
# COUPON TABLE
# Discount codes created in the admin portal and applied by students at
# checkout (up to 100% off). The discount is always computed on the SERVER
# from this table; the browser only sends the code.
#   plan          : NULL = valid for every plan, or "weekly" / "monthly"
#   max_uses      : NULL = unlimited total redemptions
#   per_user_limit: how many times ONE student may use it (default 1)
#   expires_at    : NULL = never expires (naive UTC like every other column)
#   used_count    : successful redemptions (incl. 100%-off free activations)
# ============================================================
class Coupon(Base):
    __tablename__ = "coupons"

    id             = Column(Integer, primary_key=True, index=True)
    code           = Column(String, unique=True, index=True, nullable=False)   # stored UPPERCASE
    percent_off    = Column(Integer, nullable=False)                           # 1..100
    plan           = Column(String, nullable=True)
    is_active      = Column(Boolean, default=True, nullable=False)
    expires_at     = Column(DateTime, nullable=True)
    max_uses       = Column(Integer, nullable=True)
    used_count     = Column(Integer, default=0, nullable=False)
    per_user_limit = Column(Integer, default=1, nullable=False)
    notes          = Column(Text, nullable=True)
    created_at     = Column(DateTime, default=datetime.utcnow)


# ============================================================
# MANUAL REVENUE ENTRY TABLE
# Money Intervyx received OUTSIDE Razorpay (direct tie-ups with colleges /
# organizations paid by bank transfer, UPI, cheque...). Razorpay payments
# already live in `transactions`; this table lets the admin record the rest
# so the GST turnover tracker (Admin -> Turnover) sees ALL turnover.
# Amounts are stored EXCLUDING GST, in paise. A negative amount records a
# refund / credit note. `received_on` is the IST calendar date (YYYY-MM-DD).
# ============================================================
class ManualRevenueEntry(Base):
    __tablename__ = "manual_revenue_entries"

    id              = Column(Integer, primary_key=True, index=True)
    organization_id = Column(Integer, ForeignKey("organizations.id", ondelete="SET NULL"), nullable=True, index=True)
    party_name      = Column(String, nullable=True)     # free text when it isn't a registered organization
    amount_paise    = Column(Integer, nullable=False)
    received_on     = Column(String, nullable=False, index=True)
    payment_mode    = Column(String, nullable=True)     # bank_transfer | upi | cheque | cash | other
    reference       = Column(String, nullable=True)     # UTR / cheque no. / invoice no.
    note            = Column(Text, nullable=True)
    created_at      = Column(DateTime, default=datetime.utcnow)

    organization = relationship("Organization")


# ============================================================
# OTP VERIFICATION TABLE
# One active row per (email, purpose). Used for:
#   - "register"        -> verifying email right after signup
#   - "login"            -> OTP-based login (passwordless)
#   - "reset_password"   -> forgot password flow
# The OTP itself is never stored in plain text, only its hash.
# ============================================================
class OTPVerification(Base):
    __tablename__ = "otp_verifications"

    id           = Column(Integer, primary_key=True, index=True)
    email        = Column(String, index=True, nullable=False)
    purpose      = Column(String, nullable=False)   # register | login | reset_password
    otp_hash     = Column(String, nullable=False)
    attempts     = Column(Integer, default=0)        # failed verify attempts
    expires_at   = Column(DateTime, nullable=False)
    created_at   = Column(DateTime, default=datetime.utcnow)


# ============================================================
# INTERVIEW TABLE
# ============================================================
class Interview(Base):
    __tablename__ = "interviews"

    id              = Column(Integer, primary_key=True, index=True)
    user_id         = Column(Integer, ForeignKey("users.id"), nullable=False)

    role            = Column(String, nullable=False)        # e.g. "Frontend Developer"
    difficulty      = Column(String, nullable=False)        # e.g. "medium"
    duration_limit  = Column(Integer, default=300)          # seconds

    status          = Column(String, default="in_progress") # in_progress / completed / cheating_terminated / failed
    overall_score   = Column(Float, nullable=True)

    started_at      = Column(DateTime, default=datetime.utcnow)
    completed_at    = Column(DateTime, nullable=True)

    # Set only when status == "failed" — human-readable reason the
    # interview never finished (tab closed, network drop, API error,
    # stale/abandoned session, etc). Shown in history so the candidate
    # understands what happened; these interviews are excluded from
    # the free-trial quota count since they were never the user's fault.
    failure_reason  = Column(Text, nullable=True)

    # New fields for government sector
    sector               = Column(String, nullable=True, default="private")  # "private" or "government"
    government_domain    = Column(String, nullable=True)  # e.g. "UPSC", "SSC", "Banking"
    government_role      = Column(String, nullable=True)  # e.g. "IAS", "CGL", "PO"
    biodata              = Column(Text, nullable=True)  # JSON string or raw text of biodata
    biodata_source       = Column(String, nullable=True)  # "upload" or "form"
    candidate_summary    = Column(Text, nullable=True)  # Candidate's self-intro summary (max 200 words)

    # Optional, private sector only — the company the candidate is prepping
    # for (e.g. "Google", "TCS"). Used only to silently shape Arjun's
    # question style server/prompt-side; never spoken aloud in the interview.
    target_company       = Column(String, nullable=True)

    # Optional, private sector only — 'technical' | 'hr' | 'mixed'.
    # Defaults to 'mixed' (the original, always-available behavior).
    interview_round       = Column(String, nullable=True, default='mixed')

    # How many times /api/chat has been called for this interview — caps
    # per-interview LLM usage so the proxy endpoint can't be hammered for
    # free/unlimited AI calls unrelated to the actual interview. Nullable
    # because rows created before this column existed won't have a value
    # (the auto-migration ADDs the column but doesn't backfill old rows);
    # the /chat route treats a NULL/missing value as 0.
    chat_call_count        = Column(Integer, nullable=True, default=0)
    # AI token usage reported by Groq / Gemini for this interview (read-only
    # data for cost tracking; NULL on old rows or when a provider sent none).
    ai_input_tokens        = Column(Integer, nullable=True, default=0)
    ai_output_tokens       = Column(Integer, nullable=True, default=0)

    # Relationships
    user      = relationship("User", back_populates="interviews")
    questions = relationship("InterviewQuestion", back_populates="interview", cascade="all, delete")
    feedback  = relationship("Feedback", back_populates="interview", uselist=False, cascade="all, delete")


# ============================================================
# INTERVIEW QUESTION/ANSWER TABLE
# ============================================================
class InterviewQuestion(Base):
    __tablename__ = "interview_questions"

    id            = Column(Integer, primary_key=True, index=True)
    interview_id  = Column(Integer, ForeignKey("interviews.id"), nullable=False)

    question_text = Column(Text, nullable=False)
    answer_text   = Column(Text, nullable=True)

    order_index   = Column(Integer, default=0)
    created_at    = Column(DateTime, default=datetime.utcnow)

    # Relationships
    interview = relationship("Interview", back_populates="questions")


# ============================================================
# FEEDBACK / REPORT TABLE
# ============================================================
class Feedback(Base):
    __tablename__ = "feedback"

    id               = Column(Integer, primary_key=True, index=True)
    interview_id     = Column(Integer, ForeignKey("interviews.id"), unique=True, nullable=False)

    overall_score         = Column(Float, default=0)
    hiring_recommendation = Column(String, nullable=True)
    summary                = Column(Text, nullable=True)

    technical_score      = Column(Float, default=0)
    soft_skills_score    = Column(Float, default=0)

    eye_contact_score    = Column(Float, nullable=True)
    confidence_score     = Column(Float, nullable=True)
    engagement_score     = Column(Float, nullable=True)

    strengths            = Column(Text, nullable=True)   # JSON string
    areas_to_improve     = Column(Text, nullable=True)   # JSON string
    next_steps           = Column(Text, nullable=True)
    personal_note        = Column(Text, nullable=True)

    # Integrity report — captured client-side during the interview
    # (js/cheating.js) and persisted here so it survives past the results
    # screen: viewable later in history and by admin, not just once at
    # the moment the interview ends.
    integrity_score      = Column(Float, nullable=True)   # null = camera was unavailable, not "100 = clean"
    integrity_verdict    = Column(String, nullable=True)
    tab_switches         = Column(Integer, nullable=True)
    window_switches      = Column(Integer, nullable=True)
    camera_unavailable   = Column(Boolean, nullable=True, default=False)
    integrity_details    = Column(Text, nullable=True)   # JSON string: face_detection/response_timing/off_turn_audio

    created_at           = Column(DateTime, default=datetime.utcnow)

    # Relationships
    interview = relationship("Interview", back_populates="feedback")


# ============================================================
# SITE VISIT COUNTER
# A single row (id=1) holding a running total of website visits.
# Incremented via an atomic UPDATE from routes/visits.py so
# concurrent requests can't stomp on each other's count.
# ============================================================
class SiteVisit(Base):
    __tablename__ = "site_visits"

    id           = Column(Integer, primary_key=True, index=True)
    total_visits = Column(Integer, default=0, nullable=False)
    updated_at   = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


# ============================================================
# QUESTION BANK TABLES — append to models/database.py
# Add these class definitions anywhere before the "CREATE ALL TABLES"
# section (i.e. before init_db()), so Base.metadata.create_all() picks
# them up automatically. No other change to database.py is needed —
# init_db()'s existing _sync_missing_columns() will also auto-add any
# columns if these models grow later, same as every other table here.
# ============================================================

# ============================================================
# QUESTION BANK TABLE
# One row per question, shared across all three categories
# (aptitude / coding / interview) since they share the same core
# fields (category, topic, difficulty, prompt). Category-specific
# fields are simply nullable when not applicable.
# ============================================================
class QuestionBank(Base):
    __tablename__ = "question_bank"

    id            = Column(Integer, primary_key=True, index=True)

    category      = Column(String, nullable=False, index=True)   # 'aptitude' | 'coding' | 'interview'
    topic         = Column(String, nullable=False, index=True)   # e.g. 'percentages', 'arrays', 'behavioral'
    difficulty    = Column(String, nullable=False, index=True)   # 'easy' | 'medium' | 'hard'

    prompt        = Column(Text, nullable=False)                 # the question text itself

    # --- Aptitude-only fields (MCQ) ---
    options       = Column(Text, nullable=True)   # JSON array of strings, e.g. ["12%", "15%", "18%", "20%"]
    correct_index = Column(Integer, nullable=True)  # index into options[] — which one is correct
    explanation   = Column(Text, nullable=True)    # shown after the user answers, any category

    # --- Coding-only fields ---
    starter_code  = Column(Text, nullable=True)    # boilerplate shown in the editor (Phase 4)
    constraints   = Column(Text, nullable=True)    # e.g. "1 <= n <= 10^5, time limit 1s"

    # --- Interview-only fields ---
    guidance_notes = Column(Text, nullable=True)   # what a strong answer should cover — used by
                                                    # feedback scoring in a later phase, not shown to candidate

    is_active     = Column(Boolean, default=True, nullable=False)  # soft-disable a bad question without deleting it
    created_at    = Column(DateTime, default=datetime.utcnow)

    # Relationships
    test_cases    = relationship("CodingTestCase", back_populates="question", cascade="all, delete")


# ============================================================
# CODING TEST CASE TABLE
# Only used by category == 'coding' questions. Kept as a separate
# table (not JSON on QuestionBank) because a question can have many
# cases and the coding-round grader (Phase 4) needs to run each one
# individually and report pass/fail per case.
# ============================================================
class CodingTestCase(Base):
    __tablename__ = "coding_test_cases"

    id              = Column(Integer, primary_key=True, index=True)
    question_id     = Column(Integer, ForeignKey("question_bank.id"), nullable=False)

    input           = Column(Text, nullable=False)
    expected_output = Column(Text, nullable=False)

    # Sample cases are shown to the candidate alongside the problem
    # statement (so they know the expected format); non-sample cases
    # are hidden and only used for grading in Phase 4.
    is_sample       = Column(Boolean, default=False, nullable=False)

    order_index     = Column(Integer, default=0)

    # Relationships
    question = relationship("QuestionBank", back_populates="test_cases")


# ============================================================
# APTITUDE ATTEMPT TABLE
# One row per aptitude-test session a candidate takes from
# /aptitude (Phase 3). Stores which questions were served, what the
# candidate answered, and the graded outcome, so results can be
# re-shown later in My Reports (history.html) without re-grading.
# ============================================================
class AptitudeAttempt(Base):
    __tablename__ = "aptitude_attempts"

    id              = Column(Integer, primary_key=True, index=True)
    user_id         = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)

    topic           = Column(String, nullable=True)   # null = mixed across all topics
    difficulty      = Column(String, nullable=True)   # null = mixed across all difficulties

    question_ids    = Column(Text, nullable=False)    # JSON array of QuestionBank ids, in the order served
    answers         = Column(Text, nullable=True)      # JSON object: { "<question_id>": selected_index }

    total_questions = Column(Integer, nullable=False)
    correct_count   = Column(Integer, nullable=True)   # null until submitted
    score_percent   = Column(Float, nullable=True)     # null until submitted
    time_taken_seconds = Column(Integer, nullable=True)

    status          = Column(String, default="in_progress", nullable=False)  # in_progress | completed | abandoned

    started_at      = Column(DateTime, default=datetime.utcnow)
    completed_at    = Column(DateTime, nullable=True)

    # Relationships
    user = relationship("User")


# ============================================================
# CODING ROUND ATTEMPT TABLE
# One row per Coding Round session a candidate starts (mirrors
# AptitudeAttempt). Holds which questions were served in this round
# and the aggregate outcome once the round is finished; the actual
# code + per-test-case grading for each question lives in
# CodingSubmission below (one attempt can have many submissions per
# question — re-runs while solving — but only the LATEST submission
# per question counts toward the round's final score).
# ============================================================
class CodingAttempt(Base):
    __tablename__ = "coding_attempts"

    id              = Column(Integer, primary_key=True, index=True)
    user_id         = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)

    topic           = Column(String, nullable=True)   # null = mixed across all topics
    difficulty      = Column(String, nullable=True)   # null = mixed across all difficulties

    question_ids    = Column(Text, nullable=False)    # JSON array of QuestionBank ids, in the order served

    total_questions = Column(Integer, nullable=False)
    solved_count    = Column(Integer, nullable=True)   # null until finished — # of questions where all test cases passed
    score_percent   = Column(Float, nullable=True)      # null until finished — avg % of test cases passed across questions
    time_taken_seconds = Column(Integer, nullable=True)

    status          = Column(String, default="in_progress", nullable=False)  # in_progress | completed

    started_at      = Column(DateTime, default=datetime.utcnow)
    completed_at    = Column(DateTime, nullable=True)

    # Relationships
    user        = relationship("User")
    submissions = relationship("CodingSubmission", back_populates="attempt", cascade="all, delete")


# ============================================================
# CODING SUBMISSION TABLE
# One row per "Submit" click on a single coding question. Stores the
# candidate's exact source code, the language used, and the graded
# per-test-case result (produced by routes/coding.py, comparing output
# the browser ran locally — js/code-runner.js — against the stored
# expected_output). attempt_id is set when the
# submission happened inside a Coding Round session; it's left NULL
# for one-off practice submissions made from the Question Bank page,
# so both flows share the same grading engine and history.
# ============================================================
class CodingSubmission(Base):
    __tablename__ = "coding_submissions"

    id            = Column(Integer, primary_key=True, index=True)
    attempt_id    = Column(Integer, ForeignKey("coding_attempts.id"), nullable=True, index=True)
    user_id       = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    question_id   = Column(Integer, ForeignKey("question_bank.id"), nullable=False, index=True)

    language      = Column(String, nullable=False)   # 'c' | 'cpp' | 'python' | 'java' | 'javascript'
    source_code   = Column(Text, nullable=False)

    passed_count  = Column(Integer, nullable=False, default=0)
    total_count   = Column(Integer, nullable=False, default=0)
    is_solved     = Column(Boolean, nullable=False, default=False)  # passed_count == total_count (and total_count > 0)

    # JSON array of per-test-case results: [{ "is_sample": bool, "passed": bool,
    # "input": str|null (only for sample cases), "expected_output": str|null
    # (only for sample cases), "actual_output": str, "stderr": str }, ...]
    # Hidden-case inputs/expected outputs are deliberately never stored here
    # in a form the browser reads back — see _serialize_test_results in
    # routes/coding.py, same "never leak the answer key" rule as aptitude.
    test_results  = Column(Text, nullable=True)

    compile_error = Column(Text, nullable=True)   # stderr from the compile step, if compilation failed
    time_taken_seconds = Column(Integer, nullable=True)

    # One id per click of the Submit button (made by the browser). A re-sent
    # request with the same id returns the saved result instead of creating a
    # second row. NULL for old rows and for clients that don't send one.
    client_request_id = Column(String, nullable=True, index=True)

    created_at    = Column(DateTime, default=datetime.utcnow)

    # Relationships
    attempt  = relationship("CodingAttempt", back_populates="submissions")
    user     = relationship("User")
    question = relationship("QuestionBank")


# ============================================================
# CREATE ALL TABLES
# ============================================================
def init_db():
    """
    Create all tables in the database, then reconcile any columns that
    exist on the SQLAlchemy models but are missing from the actual
    tables (e.g. a column was added to a model after the table was
    already created in production — create_all() alone never ALTERs
    existing tables, so without this, a new nullable column silently
    breaks every query that touches it until someone manually migrates).

    This only ever ADDS missing nullable columns. It never drops or
    modifies existing columns, so it's safe to run on every startup.
    """
    Base.metadata.create_all(bind=engine)
    _sync_missing_columns()


def _sync_missing_columns():
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())

    # Map SQLAlchemy column types to basic SQL types for ALTER TABLE.
    # Keep this minimal — it only needs to cover types actually used
    # in the models above (Integer, String, Text, Boolean, Float, DateTime).
    type_map = {
        "INTEGER": "INTEGER",
        "VARCHAR": "VARCHAR",
        "TEXT": "TEXT",
        "BOOLEAN": "BOOLEAN",
        "FLOAT": "FLOAT",
        "DATETIME": "TIMESTAMP",
    }

    for table in Base.metadata.sorted_tables:
        if table.name not in existing_tables:
            continue  # create_all() just made it fresh; nothing to reconcile

        existing_columns = {col["name"] for col in inspector.get_columns(table.name)}

        for column in table.columns:
            if column.name in existing_columns:
                continue

            sql_type = type_map.get(str(column.type).split("(")[0], None)
            if sql_type is None:
                logger_msg = (
                    f"[init_db] Skipping auto-migration of {table.name}.{column.name}: "
                    f"unsupported type {column.type}. Add it manually."
                )
                print(logger_msg)
                continue

            print(f"[init_db] Adding missing column {table.name}.{column.name} ({sql_type})")
            with engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE {table.name} ADD COLUMN {column.name} {sql_type}"))


# ============================================================
# DEPENDENCY - Get DB session (used in routes)
# ============================================================
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()