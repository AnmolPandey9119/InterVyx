"""Shared test setup: throw-away SQLite database, fake login, helper to wait for jobs.

    cd intervyx-backend && pip install pytest "httpx<0.28" && pytest -v tests

Needs gcc, g++ and a JDK (javac) for the compiler tests. No .env, no network.
"""
import os
import sys
import tempfile
from types import SimpleNamespace

import pytest

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BACKEND)

_db_file = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
os.environ["DATABASE_URL"] = f"sqlite:///{_db_file.name}"
os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("LOG_FILE", os.path.join(tempfile.gettempdir(), "intervyx-test.log"))
for k in ("CODE_EXEC_URLS", "CODE_EXEC_KEY", "CODE_EXEC_BACKEND"):
    os.environ.pop(k, None)

from fastapi import Request  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import json  # noqa: E402
import main  # noqa: E402
from models import database as db_mod  # noqa: E402
from models import job_queue  # noqa: E402
from routes import coding  # noqa: E402
from routes.auth import get_current_user  # noqa: E402

SOLUTIONS = {
    "c": '#include <stdio.h>\nint main(){ int a,b; scanf("%d %d",&a,&b); printf("%d\\n",a+b); return 0; }',
    "cpp": '#include <iostream>\nint main(){ int a,b; std::cin>>a>>b; std::cout<<a+b<<"\\n"; }',
    "java": "import java.util.*;\npublic class Main { public static void main(String[] x){ Scanner s=new Scanner(System.in); System.out.println(s.nextInt()+s.nextInt()); } }",
}
BAD_C = "int main( { return 0; }"   # does not compile


def _fake_user(request: Request):
    """Whoever the test says it is: header X-Test-User (default 1)."""
    return SimpleNamespace(id=int(request.headers.get("X-Test-User", "1")))


@pytest.fixture(scope="session")
def client():
    db_mod.init_db()
    session = db_mod.SessionLocal()
    q = db_mod.QuestionBank(category="coding", topic="math", difficulty="easy",
                            prompt="Add two numbers", is_active=True)
    session.add(q)
    session.flush()
    for i, (inp, out, sample) in enumerate([("1 2", "3", True), ("10 20", "30", True),
                                            ("-5 5", "0", False), ("100 200", "300", False)]):
        session.add(db_mod.CodingTestCase(question_id=q.id, input=inp, expected_output=out,
                                          is_sample=sample, order_index=i))
    session.commit()
    main.app.state.qid = q.id
    session.close()
    main.app.dependency_overrides[get_current_user] = _fake_user
    main.app.dependency_overrides[coding.get_current_user_light] = _fake_user
    yield TestClient(main.app)
    main.app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def _clean_limits():
    """Every test starts with no Run limits (tests that need them set their own)."""
    job_queue.run_limiter.reset()
    job_queue.run_limiter.min_interval = 0
    job_queue.run_limiter.daily_limit = 30
    yield
    job_queue.run_limiter.reset()


@pytest.fixture
def qid(client):
    return main.app.state.qid


def new_attempt(user_id, question_ids, status="in_progress"):
    s = db_mod.SessionLocal()
    try:
        a = db_mod.CodingAttempt(user_id=user_id, question_ids=json.dumps(question_ids),
                                 total_questions=len(question_ids), status=status)
        s.add(a)
        s.commit()
        return a.id
    finally:
        s.close()


def count_rows(user_id, question_id, attempt_id=None):
    s = db_mod.SessionLocal()
    try:
        q = s.query(db_mod.CodingSubmission).filter(
            db_mod.CodingSubmission.user_id == user_id,
            db_mod.CodingSubmission.question_id == question_id)
        if attempt_id is not None:
            q = q.filter(db_mod.CodingSubmission.attempt_id == attempt_id)
        return q.count()
    finally:
        s.close()


def finish_job(client, resp, user=1, timeout=90):
    """Follow a 202 {job_id} to the end. A 200 is already the final answer.
    Returns the job body: {"status": "done"|"failed", "result"|"error": ...}."""
    import time
    if resp.status_code == 200:
        return {"status": "done", "result": resp.json()}
    assert resp.status_code == 202, resp.text
    job_id = resp.json()["job_id"]
    end = time.time() + timeout
    while time.time() < end:
        r = client.get(f"/api/coding/jobs/{job_id}?wait=5", headers={"X-Test-User": str(user)})
        assert r.status_code == 200, r.text
        body = r.json()
        if body["status"] in ("done", "failed"):
            return body
    raise AssertionError("job did not finish in time")