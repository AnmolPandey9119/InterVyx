# ============================================================
# Coding Round Routes
# File: routes/coding.py
#
# Sits on top of the same QuestionBank/CodingTestCase tables
# questions.py already reads.
#
# -- Execution model (post-JDoodle) --
# Code no longer runs on this server, or on any external compiler
# API. Python and JavaScript now execute entirely in the candidate's
# own browser (js/code-runner.js -- Pyodide for Python, a sandboxed Web
# Worker for JavaScript). That means there's no shared daily execution
# quota to run out of for those two languages. C, C++, and Java have
# no in-browser runtime wired up and are marked "coming soon" -- see
# models/languages.py.
#
# Because execution happens client-side, grading now works in two
# steps instead of one:
#   1. GET /coding/questions/{id}/cases?mode=run|submit -- the browser
#      asks for the stdin it needs to run against. For `run` that's
#      just the sample cases (whose expected_output is already shown
#      on the problem anyway). For `submit` that's EVERY case, but
#      hidden cases only carry their `input`, never `expected_output`.
#   2. POST /coding/questions/{id}/run or /submit -- the browser sends
#      back the actual_output (+ error/timed_out) IT produced for each
#      case_id. This route looks up the real expected_output from the
#      database and does the comparison here -- the answer key never
#      leaves the server, same rule as aptitude's correct_index.
#
# Two ways this gets used:
#   1. Question Bank practice -- POST .../run and /submit directly, no
#      attempt_id. One-off, ungraded round.
#   2. Coding Round session -- POST /coding/start picks a set of
#      questions (mirrors /aptitude/start), the candidate solves each
#      one with the same /run + /submit endpoints (passing attempt_id),
#      then POST /coding/{attempt_id}/finish aggregates the round.
# ============================================================

import json
import threading
from datetime import datetime
from types import SimpleNamespace
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

import config
from models.database import (
    get_db, SessionLocal, QuestionBank, CodingTestCase, CodingAttempt, CodingSubmission,
    User, to_utc_iso,
)
from models.languages import (
    LANGUAGES, LANGUAGES_BY_ID, AVAILABLE_LANGUAGE_IDS,
    normalize_output, get_starter_code,
)
from routes.auth import get_current_user, security
from models.auth_utils import decode_access_token
from models.plans import get_round_access
from models import executor
from models import job_queue
import random

router = APIRouter()

# ------------------------------------------------
# Owner's decision: what happens when a Submit does not compile?
#   True  (today's behaviour, like a strict exam): the Submit is recorded
#         (0 passed) and uses up the one Submit; the student moves on.
#   False: the compile error is returned, NOTHING is saved, the student
#         stays on the problem, fixes the typo and can Submit again.
# ------------------------------------------------
COMPILE_ERROR_USES_SUBMIT = True

# Saving a Submit = "check there is no row yet, then insert". The backend runs
# as ONE process, so one lock makes that check+insert atomic: a double click or
# a re-sent request can never create two rows.
_save_lock = threading.Lock()


# ------------------------------------------------
# Schemas
# ------------------------------------------------
class StartCodingRoundRequest(BaseModel):
    topic: Optional[str] = None
    difficulty: Optional[str] = None
    count: int = 5


class CaseResult(BaseModel):
    """What the browser reports back after running the candidate's code
    against one test case's stdin -- never includes expected_output;
    this server already has that and does the comparison itself."""
    case_id: int
    actual_output: str = Field("", max_length=20000)
    error: Optional[str] = Field(None, max_length=2000)
    timed_out: bool = False


class RunCodeRequest(BaseModel):
    language: str
    # C / C++ / Java run on the server: send source_code, no results.
    source_code: Optional[str] = Field(None, max_length=config.MAX_SOURCE_CODE_CHARS)
    results: List[CaseResult] = Field(default_factory=list, max_length=config.MAX_CODE_TEST_CASES)


class SubmitCodeRequest(BaseModel):
    language: str
    source_code: str = Field(..., max_length=config.MAX_SOURCE_CODE_CHARS)
    results: List[CaseResult] = Field(default_factory=list, max_length=config.MAX_CODE_TEST_CASES)
    attempt_id: Optional[int] = None
    time_taken_seconds: int = 0
    # One id per click of Submit (the browser makes it). Re-sending the same
    # request with the same id never creates a second row.
    client_request_id: Optional[str] = Field(None, max_length=64, pattern=r"^[A-Za-z0-9_\-]+$")


class FinishCodingRoundRequest(BaseModel):
    time_taken_seconds: int = 0


class TerminateCodingRoundRequest(BaseModel):
    time_taken_seconds: int = 0
    reason: Optional[str] = Field(None, max_length=100)


# ------------------------------------------------
# Helpers
# ------------------------------------------------
def _question_public(q: QuestionBank) -> dict:
    """Question shape for the Coding Round question list -- no hidden
    test cases, just the prompt/constraints/sample cases (same fields
    _serialize_question in questions.py exposes for a coding question)."""
    sample_cases = [tc for tc in q.test_cases if tc.is_sample]
    return {
        "id": q.id,
        "topic": q.topic,
        "difficulty": q.difficulty,
        "prompt": q.prompt,
        "constraints": q.constraints,
        "sample_test_cases": [
            {"input": tc.input, "expected_output": tc.expected_output}
            for tc in sorted(sample_cases, key=lambda t: t.order_index)
        ],
    }


def _get_question_or_404(db: Session, question_id: int) -> QuestionBank:
    q = db.query(QuestionBank).filter(
        QuestionBank.id == question_id,
        QuestionBank.category == "coding",
        QuestionBank.is_active == True,  # noqa: E712
    ).first()
    if not q:
        raise HTTPException(status_code=404, detail="Coding question not found")
    return q


def _require_available_language(language: str):
    if language not in LANGUAGES_BY_ID:
        raise HTTPException(status_code=400, detail="Unsupported language")
    if language not in AVAILABLE_LANGUAGE_IDS:
        label = LANGUAGES_BY_ID[language]["label"]
        raise HTTPException(
            status_code=400,
            detail=f"{label} isn't available yet -- it's coming soon. Try another language for now.",
        )


def _snapshot_cases(cases) -> list:
    """Plain copies of the test cases, so a background job never touches a
    database session that has already been closed."""
    return [
        SimpleNamespace(id=tc.id, input=tc.input, expected_output=tc.expected_output,
                        is_sample=tc.is_sample, order_index=tc.order_index)
        for tc in sorted(cases, key=lambda t: t.order_index)
    ]


def _server_side_results(language: str, source_code: str, cases):
    """C / C++ / Java: compile and run on the server (models/executor.py).
    Runs INSIDE a queue job (models/job_queue.py), never in the web request.
    Returns (client_results, compile_error) so the same _grade_cases path can
    grade them. Nothing the browser says is trusted for these. Executor
    errors (busy / unavailable) propagate to the queue, which turns them into
    a friendly failed job."""
    ordered = sorted(cases, key=lambda t: t.order_index)
    out = executor.run_cases(language, source_code, [tc.input for tc in ordered])
    if out["compile_error"]:
        return [], out["compile_error"]
    results = [
        CaseResult(case_id=tc.id, actual_output=r["output"][:20000], error=r["error"], timed_out=r["timed_out"])
        for tc, r in zip(ordered, out["results"])
    ]
    return results, None


def _job_accepted(job, created: bool = True) -> JSONResponse:
    return JSONResponse(
        status_code=202,
        content={
            "job_id": job.id,
            "status": job.state,
            "kind": job.kind,
            "queue_position": job_queue.queue.queue_position(job),
        },
    )


def _too_many(detail: str, retry_after: int) -> HTTPException:
    return HTTPException(status_code=429, detail=detail, headers={"Retry-After": str(max(1, retry_after))})


def _grade_cases(cases: List[CodingTestCase], client_results: List[CaseResult], compile_error: Optional[str] = None) -> dict:
    """Compares the browser-reported actual_output for each case against
    this server's own expected_output. Any case the browser didn't
    report a result for (e.g. it crashed before finishing all of them)
    counts as failed, not skipped -- there's no quota to protect anymore,
    so every case is always expected to have been run."""
    by_id = {r.case_id: r for r in client_results}
    sorted_cases = sorted(cases, key=lambda t: t.order_index)

    results = []
    passed_count = 0
    for tc in sorted_cases:
        r = by_id.get(tc.id)
        error = r.error if r else "No result received for this test case."
        if compile_error:
            error = "Compilation failed -- see the compiler output above."
        timed_out = bool(r and r.timed_out)
        if timed_out:
            error = "Time limit exceeded -- your program took too long (possible infinite loop)."

        actual = (r.actual_output if r else "") or ""
        passed = (not compile_error) and (not timed_out) and (not (r and r.error)) and (
            normalize_output(actual) == normalize_output(tc.expected_output)
        )
        if passed:
            passed_count += 1

        results.append({
            "is_sample": tc.is_sample,
            "input": tc.input if tc.is_sample else None,
            "expected_output": tc.expected_output if tc.is_sample else None,
            "actual_output": actual[:2000],
            "passed": passed,
            "error": error,
        })

    return {
        "results": results,
        "passed_count": passed_count,
        "total_count": len(sorted_cases),
        "compile_error": compile_error,  # only set for server-side languages
    }


# ------------------------------------------------
# GET /coding/languages
# ------------------------------------------------
@router.get("/coding/languages")
def list_languages(current_user: User = Depends(get_current_user)):
    return {
        "languages": [
            {
                "id": l["id"],
                "label": l["label"],
                "monaco_language": l["monaco_language"],
                "available": l["available"],
                "server_side": l.get("server_side", False),
            }
            for l in LANGUAGES
        ]
    }


# ------------------------------------------------
# GET /coding/questions/{id}/starter?language=python
# ------------------------------------------------
@router.get("/coding/questions/{question_id}/starter")
def get_starter(
    question_id: int,
    language: str = Query(...),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if language not in LANGUAGES_BY_ID:
        raise HTTPException(status_code=400, detail="Unsupported language")
    q = _get_question_or_404(db, question_id)
    return {"starter_code": get_starter_code(language, q.starter_code)}


# ------------------------------------------------
# GET /coding/questions/{id}/cases?mode=run|submit
# What the browser needs in order to execute the candidate's code
# itself. `run` only ever returns sample cases (expected_output
# included -- it's already shown on the problem statement). `submit`
# returns every case, but hidden ones carry input only, never
# expected_output.
# ------------------------------------------------
@router.get("/coding/questions/{question_id}/cases")
def get_cases(
    question_id: int,
    mode: str = Query(..., pattern="^(run|submit)$"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    q = _get_question_or_404(db, question_id)
    all_cases = sorted(q.test_cases, key=lambda t: t.order_index)

    if mode == "run":
        cases = [tc for tc in all_cases if tc.is_sample]
        if not cases:
            raise HTTPException(status_code=400, detail="This question has no sample test cases to run against")
        return {"cases": [{"case_id": tc.id, "input": tc.input, "is_sample": True} for tc in cases]}

    if not all_cases:
        raise HTTPException(status_code=400, detail="This question has no test cases configured")
    return {
        "cases": [
            {"case_id": tc.id, "input": tc.input, "is_sample": tc.is_sample}
            for tc in all_cases
        ]
    }


# ------------------------------------------------
# Light login check for the long-poll endpoint.
# get_current_user keeps its database session open until the response is
# sent. A long-poll waits up to 20 s, and 100 students polling would pin
# 100 database connections. This version reads the user, closes the
# session immediately, and only then waits.
# ------------------------------------------------
def get_current_user_light(credentials=Depends(security)):
    payload = decode_access_token(credentials.credentials)
    if not payload:
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.id == payload.get("user_id")).first()
        user_id = user.id if user else None
    finally:
        db.close()
    if user_id is None:
        raise HTTPException(status_code=401, detail="User not found")
    return SimpleNamespace(id=user_id)


# ------------------------------------------------
# POST /coding/questions/{id}/run -- sample cases only, not saved
#   Python / JavaScript, or C / C++ / Java run in the browser (results sent):
#                        graded right here, answer in this response (200).
#   C / C++ / Java without browser results (server fallback):
#                        202 {"job_id"}; poll GET /coding/jobs/{job_id}.
# ------------------------------------------------
@router.post("/coding/questions/{question_id}/run")
def run_code(
    question_id: int,
    payload: RunCodeRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_available_language(payload.language)

    q = _get_question_or_404(db, question_id)
    sample_cases = [tc for tc in q.test_cases if tc.is_sample]
    if not sample_cases:
        raise HTTPException(status_code=400, detail="This question has no sample test cases to run against")

    # Python / JavaScript always run in the browser. C / C++ / Java ALSO run in the
    # browser now (js/native-runner.js, WebAssembly): the browser then sends the outputs it
    # got and we only compare them with the expected output, exactly like Python.
    # Run is practice only (nothing is saved, no score), so trusting the browser here is
    # fine. A Run WITHOUT browser results is the fallback (old browser, low memory, a
    # program that needs the real compiler): the server compiles it through the queue.
    # SUBMIT is never trusted to the browser: see submit_code().
    if payload.language not in executor.SERVER_LANGUAGES or payload.results:
        return _grade_cases(sample_cases, payload.results)

    if not payload.source_code or not payload.source_code.strip():
        raise HTTPException(status_code=400, detail="Write some code first.")

    # Soft limits (fair use). Friendly messages, HTTP 429 + Retry-After.
    limited = job_queue.run_limiter.check(current_user.id, question_id)
    if limited:
        reason, retry_after = limited
        if reason == "interval":
            raise _too_many(f"Please wait {retry_after} second{'s' if retry_after != 1 else ''} before running this problem again.", retry_after)
        raise _too_many(
            f"You have used today's {config.CODE_RUN_DAILY_LIMIT} test runs for this problem. "
            "You can still Submit, or try again tomorrow.", retry_after)

    snapshot = _snapshot_cases(sample_cases)
    language, source = payload.language, payload.source_code

    def work():
        results, compile_error = _server_side_results(language, source, snapshot)
        return _grade_cases(snapshot, results, compile_error)

    try:
        job, _created = job_queue.queue.enqueue("run", current_user.id, work)
    except job_queue.UserBusy as busy:
        raise _too_many("Your previous run is still in progress. Please wait for it to finish.", busy.retry_after)
    job_queue.run_limiter.record(current_user.id, question_id)
    return _job_accepted(job)


# ------------------------------------------------
# Saving a Submit (shared by the browser-run path and the queue jobs)
# ------------------------------------------------
def _submission_payload(sub: CodingSubmission) -> dict:
    """The response a Submit returns, rebuilt from a saved row (used for
    re-sent requests, so they get exactly the same answer)."""
    try:
        results = json.loads(sub.test_results) if sub.test_results else []
    except ValueError:
        results = []
    return {
        "submission_id": sub.id,
        "recorded": True,
        "passed_count": sub.passed_count,
        "total_count": sub.total_count,
        "is_solved": sub.is_solved,
        "compile_error": sub.compile_error,
        "results": results,
    }


def _find_replay(db: Session, user_id: int, question_id: int, client_request_id: Optional[str]):
    if not client_request_id:
        return None
    return db.query(CodingSubmission).filter(
        CodingSubmission.user_id == user_id,
        CodingSubmission.question_id == question_id,
        CodingSubmission.client_request_id == client_request_id,
    ).first()


def _already_submitted(db: Session, user_id: int, attempt_id: Optional[int], question_id: int) -> bool:
    """Submit is final: one SAVED submission per (student, round attempt,
    problem). Without an attempt_id (Question Bank practice) there is no limit."""
    if attempt_id is None:
        return False
    return db.query(CodingSubmission.id).filter(
        CodingSubmission.user_id == user_id,
        CodingSubmission.attempt_id == attempt_id,
        CodingSubmission.question_id == question_id,
    ).first() is not None


ALREADY_SUBMITTED_MSG = "You have already submitted this problem. Each problem can be submitted only once."


def _save_submission(db: Session, user_id: int, question_id: int, payload: SubmitCodeRequest, outcome: dict) -> dict:
    """Grades are already computed in `outcome`. Saves ONE row, or returns the
    answer that was already saved. Raises HTTPException(409) if the problem
    was submitted before with a different request."""
    with _save_lock:
        replay = _find_replay(db, user_id, question_id, payload.client_request_id)
        if replay:
            return _submission_payload(replay)
        if _already_submitted(db, user_id, payload.attempt_id, question_id):
            raise HTTPException(status_code=409, detail=ALREADY_SUBMITTED_MSG)
        if payload.attempt_id is not None:
            attempt = db.query(CodingAttempt).filter(CodingAttempt.id == payload.attempt_id).first()
            if attempt is not None and attempt.status != "in_progress":
                raise HTTPException(status_code=400, detail="This coding round has already ended.")

        submission = CodingSubmission(
            attempt_id=payload.attempt_id,
            user_id=user_id,
            question_id=question_id,
            language=payload.language,
            source_code=payload.source_code,
            passed_count=outcome["passed_count"],
            total_count=outcome["total_count"],
            is_solved=(outcome["total_count"] > 0 and outcome["passed_count"] == outcome["total_count"]),
            test_results=json.dumps(outcome["results"]),
            compile_error=outcome["compile_error"],
            time_taken_seconds=max(0, payload.time_taken_seconds or 0),
            client_request_id=payload.client_request_id,
        )
        db.add(submission)
        db.commit()
        db.refresh(submission)
        return _submission_payload(submission)


def _not_saved_payload(outcome: dict) -> dict:
    """COMPILE_ERROR_USES_SUBMIT = False: show the compile error, save nothing."""
    return {
        "submission_id": None,
        "recorded": False,
        "passed_count": outcome["passed_count"],
        "total_count": outcome["total_count"],
        "is_solved": False,
        "compile_error": outcome["compile_error"],
        "results": outcome["results"],
    }


# ------------------------------------------------
# POST /coding/questions/{id}/submit -- full grading, saved, FINAL
#   Python / JavaScript: graded here, saved here, answer in this response.
#   C / C++ / Java:      202 {"job_id"}; the SERVER saves the result when the
#                        job finishes (so a closed tab loses nothing).
#   409 if this problem was already submitted in this round attempt.
# ------------------------------------------------
@router.post("/coding/questions/{question_id}/submit")
def submit_code(
    question_id: int,
    payload: SubmitCodeRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_available_language(payload.language)

    # A re-sent request (same client_request_id) gets the saved answer back --
    # checked first, so it also works after the round has been finished.
    replay = _find_replay(db, current_user.id, question_id, payload.client_request_id)
    if replay:
        return _submission_payload(replay)

    q = _get_question_or_404(db, question_id)
    all_cases = list(q.test_cases)
    if not all_cases:
        raise HTTPException(status_code=400, detail="This question has no test cases configured")

    # If submitting inside a Coding Round, make sure the round belongs to
    # this user, is still open, and actually includes this question --
    # mirrors the tamper-protection aptitude's /submit does.
    if payload.attempt_id is not None:
        attempt = db.query(CodingAttempt).filter(
            CodingAttempt.id == payload.attempt_id,
            CodingAttempt.user_id == current_user.id,
        ).first()
        if not attempt:
            raise HTTPException(status_code=404, detail="Coding round attempt not found")
        if attempt.status == "completed":
            raise HTTPException(status_code=400, detail="This coding round was already finished")
        if question_id not in json.loads(attempt.question_ids):
            raise HTTPException(status_code=400, detail="This question isn't part of that coding round")

    # Submit is final. Checked BEFORE running any code: removing the
    # Previous button does not stop someone calling this API directly.
    if _already_submitted(db, current_user.id, payload.attempt_id, question_id):
        # A double click: the FIRST click may have been saved a moment ago, after the
        # replay check above. The same request id must get the saved answer, not a 409.
        replay = _find_replay(db, current_user.id, question_id, payload.client_request_id)
        if replay:
            return _submission_payload(replay)
        raise HTTPException(status_code=409, detail=ALREADY_SUBMITTED_MSG)

    if payload.language not in executor.SERVER_LANGUAGES:
        outcome = _grade_cases(all_cases, payload.results)
        return _save_submission(db, current_user.id, question_id, payload, outcome)

    if not payload.source_code.strip():
        raise HTTPException(status_code=400, detail="Write some code first.")

    snapshot = _snapshot_cases(all_cases)
    user_id = current_user.id

    def work():
        results, compile_error = _server_side_results(payload.language, payload.source_code, snapshot)
        outcome = _grade_cases(snapshot, results, compile_error)
        if outcome["compile_error"] and not COMPILE_ERROR_USES_SUBMIT:
            return _not_saved_payload(outcome)
        # Own short database session: the request's session is long closed.
        job_db = SessionLocal()
        try:
            return _save_submission(job_db, user_id, question_id, payload, outcome)
        except HTTPException as exc:      # 409 / round ended -> a readable failed job
            raise job_queue.JobError(str(exc.detail), code="conflict" if exc.status_code == 409 else "rejected")
        finally:
            job_db.close()

    try:
        job, _created = job_queue.queue.enqueue("submit", user_id, work, payload.client_request_id)
    except job_queue.UserBusy as busy:
        raise _too_many("Your previous answer is still being graded. Please wait for it to finish.", busy.retry_after)
    return _job_accepted(job)


# ------------------------------------------------
# GET /coding/jobs/{job_id}?wait=20 -- async long-poll
# Returns as soon as the job is done/failed, or after `wait` seconds with
# its current state. Uses an asyncio event: no worker thread is held while
# waiting. Only the student who made the job can read it.
# 404 = unknown job (finished long ago, or the server restarted): the
# browser then re-sends the same request with the same client_request_id.
# ------------------------------------------------
@router.get("/coding/jobs/{job_id}")
async def get_job(
    job_id: str,
    wait: int = Query(0, ge=0, le=20),
    current_user=Depends(get_current_user_light),
):
    job = job_queue.queue.get(job_id)
    if job is None or job.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Job not found")
    if wait and not job.is_finished:
        await job_queue.queue.wait(job, wait)
    body = {"job_id": job.id, "kind": job.kind, "status": job.state}
    if job.state == job_queue.QUEUED:
        body["queue_position"] = job_queue.queue.queue_position(job)
    elif job.state == job_queue.DONE:
        body["result"] = job.result
    elif job.state == job_queue.FAILED:
        body["error"] = job.error
        body["error_code"] = job.error_code
    return body


# ------------------------------------------------
# GET /coding/access -- remaining free rounds, for the setup screen
# ------------------------------------------------
@router.get("/coding/access")
def coding_access(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return get_round_access(db, current_user, "coding")


# ------------------------------------------------
# POST /coding/start -- begin a Coding Round session
# ------------------------------------------------
@router.post("/coding/start")
def start_coding_round(
    payload: StartCodingRoundRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    # Free-tier users get 2 coding rounds total; paid/organization users
    # are unlimited (models/plans.py -> get_round_access).
    access = get_round_access(db, current_user, "coding")
    if not access["can_start"]:
        raise HTTPException(
            status_code=402,
            detail={"error_code": access["blocked_reason"], "message": access["message"]},
        )

    count = max(1, min(payload.count or 5, 15))
    # Free tier: larger rounds are locked on the page; cap here too, so a
    # hand-made request cannot get around the lock.
    if access["max_questions"]:
        count = min(count, access["max_questions"])

    q = db.query(QuestionBank).filter(
        QuestionBank.category == "coding",
        QuestionBank.is_active == True,  # noqa: E712
    )
    if payload.topic:
        q = q.filter(QuestionBank.topic == payload.topic)
    if payload.difficulty:
        q = q.filter(QuestionBank.difficulty == payload.difficulty)

    pool = q.all()
    if not pool:
        raise HTTPException(status_code=404, detail="No coding questions available for that filter")

    chosen = random.sample(pool, k=min(count, len(pool)))

    attempt = CodingAttempt(
        user_id=current_user.id,
        topic=payload.topic,
        difficulty=payload.difficulty,
        question_ids=json.dumps([x.id for x in chosen]),
        total_questions=len(chosen),
        status="in_progress",
    )
    db.add(attempt)
    db.commit()
    db.refresh(attempt)

    return {
        "attempt_id": attempt.id,
        "total_questions": len(chosen),
        "languages": [
            {"id": l["id"], "label": l["label"], "monaco_language": l["monaco_language"], "available": l["available"], "server_side": l.get("server_side", False)}
            for l in LANGUAGES
        ],
        "questions": [_question_public(x) for x in chosen],
    }


# ------------------------------------------------
# POST /coding/{attempt_id}/finish
# ------------------------------------------------
@router.post("/coding/{attempt_id}/finish")
def finish_coding_round(
    attempt_id: int,
    payload: FinishCodingRoundRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    attempt = db.query(CodingAttempt).filter(
        CodingAttempt.id == attempt_id,
        CodingAttempt.user_id == current_user.id,
    ).first()
    if not attempt:
        raise HTTPException(status_code=404, detail="Coding round attempt not found")
    if attempt.status == "completed":
        raise HTTPException(status_code=400, detail="This coding round was already finished")

    question_ids = json.loads(attempt.question_ids)

    # For each question in the round, take the candidate's LATEST
    # submission (they may have submitted more than once while solving).
    solved_count = 0
    total_ratio = 0.0
    for qid in question_ids:
        latest = db.query(CodingSubmission).filter(
            CodingSubmission.attempt_id == attempt_id,
            CodingSubmission.question_id == qid,
        ).order_by(CodingSubmission.created_at.desc()).first()
        if latest:
            if latest.is_solved:
                solved_count += 1
            if latest.total_count:
                total_ratio += latest.passed_count / latest.total_count
        # unattempted questions contribute 0 to total_ratio, same as a
        # skipped aptitude question scoring 0 -- no special-casing needed.

    attempt.solved_count = solved_count
    attempt.score_percent = round((total_ratio / len(question_ids)) * 100, 1) if question_ids else 0.0
    attempt.time_taken_seconds = max(0, payload.time_taken_seconds or 0)
    attempt.status = "completed"
    attempt.completed_at = datetime.utcnow()
    db.commit()
    db.refresh(attempt)

    return _attempt_review(attempt, db)


# ------------------------------------------------
# POST /coding/{attempt_id}/terminate -- ended early by the frontend's
# fullscreen/tab-switch integrity guard (js/fullscreen-guard.js).
# Grades whatever was submitted up to this point, same aggregation as
# a normal /finish, but marks the attempt cheating_terminated instead
# of completed so My Reports and admin can tell the two apart.
# ------------------------------------------------
@router.post("/coding/{attempt_id}/terminate")
def terminate_coding_round(
    attempt_id: int,
    payload: TerminateCodingRoundRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    attempt = db.query(CodingAttempt).filter(
        CodingAttempt.id == attempt_id,
        CodingAttempt.user_id == current_user.id,
    ).first()
    if not attempt:
        raise HTTPException(status_code=404, detail="Coding round attempt not found")
    if attempt.status in ("completed", "cheating_terminated"):
        # Already finished (e.g. a duplicate/retried request) -- just
        # hand back the existing review instead of erroring.
        return _attempt_review(attempt, db)

    question_ids = json.loads(attempt.question_ids)
    solved_count = 0
    total_ratio = 0.0
    for qid in question_ids:
        latest = db.query(CodingSubmission).filter(
            CodingSubmission.attempt_id == attempt_id,
            CodingSubmission.question_id == qid,
        ).order_by(CodingSubmission.created_at.desc()).first()
        if latest:
            if latest.is_solved:
                solved_count += 1
            if latest.total_count:
                total_ratio += latest.passed_count / latest.total_count

    attempt.solved_count = solved_count
    attempt.score_percent = round((total_ratio / len(question_ids)) * 100, 1) if question_ids else 0.0
    attempt.time_taken_seconds = max(0, payload.time_taken_seconds or 0)
    attempt.status = "cheating_terminated"
    attempt.completed_at = datetime.utcnow()
    db.commit()
    db.refresh(attempt)

    return _attempt_review(attempt, db)


def _attempt_summary(a: CodingAttempt) -> dict:
    return {
        "id": a.id,
        "topic": a.topic,
        "difficulty": a.difficulty,
        "total_questions": a.total_questions,
        "solved_count": a.solved_count,
        "score_percent": a.score_percent,
        "time_taken_seconds": a.time_taken_seconds,
        "status": a.status,
        "started_at": to_utc_iso(a.started_at),
        "completed_at": to_utc_iso(a.completed_at),
    }


def _attempt_review(a: CodingAttempt, db: Session) -> dict:
    question_ids = json.loads(a.question_ids)
    questions_by_id = {
        q.id: q for q in db.query(QuestionBank).filter(QuestionBank.id.in_(question_ids)).all()
    }

    questions = []
    for qid in question_ids:
        q = questions_by_id.get(qid)
        if not q:
            continue
        latest = db.query(CodingSubmission).filter(
            CodingSubmission.attempt_id == a.id,
            CodingSubmission.question_id == qid,
        ).order_by(CodingSubmission.created_at.desc()).first()

        questions.append({
            "id": q.id,
            "topic": q.topic,
            "difficulty": q.difficulty,
            "prompt": q.prompt,
            "attempted": latest is not None,
            "language": latest.language if latest else None,
            "source_code": latest.source_code if latest else None,
            "passed_count": latest.passed_count if latest else 0,
            "total_count": latest.total_count if latest else 0,
            "is_solved": latest.is_solved if latest else False,
        })

    return {**_attempt_summary(a), "questions": questions}


# ------------------------------------------------
# GET /coding/attempts -- for My Reports
# ------------------------------------------------
@router.get("/coding/attempts")
def list_coding_attempts(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    attempts = db.query(CodingAttempt).filter(
        CodingAttempt.user_id == current_user.id,
        CodingAttempt.status.in_(["completed", "cheating_terminated"]),
    ).order_by(CodingAttempt.completed_at.desc()).all()

    return {"count": len(attempts), "attempts": [_attempt_summary(a) for a in attempts]}


# ------------------------------------------------
# GET /coding/attempts/{id} -- full review of one past round
# ------------------------------------------------
@router.get("/coding/attempts/{attempt_id}")
def get_coding_attempt(
    attempt_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    attempt = db.query(CodingAttempt).filter(
        CodingAttempt.id == attempt_id,
        CodingAttempt.user_id == current_user.id,
    ).first()
    if not attempt:
        raise HTTPException(status_code=404, detail="Attempt not found")
    if attempt.status not in ("completed", "cheating_terminated"):
        raise HTTPException(status_code=400, detail="This coding round hasn't been finished yet")

    return _attempt_review(attempt, db)