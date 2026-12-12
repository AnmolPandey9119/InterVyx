"""Task 3: Submit is final (one graded Submit per problem per round attempt),
enforced on the server. Also: double click, restart recovery, 40 at once."""
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from conftest import SOLUTIONS, BAD_C, finish_job, new_attempt, count_rows
from models import executor, job_queue
from routes import coding
import main


def submit(client, qid, user, attempt, lang="c", src=None, rid=None, **extra):
    body = {"language": lang, "source_code": src if src is not None else SOLUTIONS.get(lang, ""),
            "attempt_id": attempt, "time_taken_seconds": 3, **extra}
    if rid:
        body["client_request_id"] = rid
    return client.post(f"/api/coding/questions/{qid}/submit", json=body, headers={"X-Test-User": str(user)})


def test_second_submit_for_same_problem_is_409_and_code_is_not_run(client, qid, monkeypatch):
    att = new_attempt(101, [qid])
    r = submit(client, qid, 101, att, rid="first-1")
    assert finish_job(client, r, user=101)["status"] == "done"

    calls = {"n": 0}
    real = executor.run_cases
    monkeypatch.setattr(executor, "run_cases", lambda *a, **k: calls.__setitem__("n", calls["n"] + 1) or real(*a, **k))
    r2 = submit(client, qid, 101, att, rid="second-2")
    assert r2.status_code == 409
    assert "already submitted" in r2.json()["detail"].lower()
    time.sleep(0.3)
    assert calls["n"] == 0                      # the code was NOT run
    assert count_rows(101, qid, att) == 1


def test_second_submit_also_blocked_for_python(client, qid):
    att = new_attempt(102, [qid])
    r1 = submit(client, qid, 102, att, lang="python", src="print(1)", results=[], rid="p-1")
    assert r1.status_code == 200 and r1.json()["recorded"]
    r2 = submit(client, qid, 102, att, lang="python", src="print(2)", results=[], rid="p-2")
    assert r2.status_code == 409
    assert count_rows(102, qid, att) == 1


def test_refresh_cannot_reopen_a_submitted_problem(client, qid):
    """A refreshed page makes a brand-new request (new client_request_id) for the same
    attempt and problem. The server refuses it."""
    att = new_attempt(103, [qid])
    finish_job(client, submit(client, qid, 103, att, rid="before-refresh"), user=103)
    r = submit(client, qid, 103, att, src=SOLUTIONS["c"].replace("a+b", "a*b"), rid="after-refresh")
    assert r.status_code == 409
    assert count_rows(103, qid, att) == 1


def test_other_student_or_other_attempt_is_not_blocked(client, qid):
    att_a = new_attempt(104, [qid])
    att_b = new_attempt(104, [qid])               # a NEW round of the same student
    att_c = new_attempt(105, [qid])
    finish_job(client, submit(client, qid, 104, att_a, rid="a-1"), user=104)
    assert finish_job(client, submit(client, qid, 104, att_b, rid="b-1"), user=104)["status"] == "done"
    assert finish_job(client, submit(client, qid, 105, att_c, rid="c-1"), user=105)["status"] == "done"


def test_practice_without_attempt_id_has_no_guard(client, qid):
    for i in range(2):
        r = submit(client, qid, 106, None, rid=f"practice-{i}")
        assert finish_job(client, r, user=106)["status"] == "done"
    assert count_rows(106, qid) == 2


def test_failed_submit_does_not_use_up_the_one_submit(client, qid, monkeypatch):
    att = new_attempt(107, [qid])
    real = executor.run_cases

    def down(*a, **k):
        raise executor.ExecutorUnavailable("compiler down")
    monkeypatch.setattr(executor, "run_cases", down)
    job = finish_job(client, submit(client, qid, 107, att, rid="try-1"), user=107)
    assert job["status"] == "failed" and "NOT used up" in job["error"]
    assert count_rows(107, qid, att) == 0         # only a saved row counts

    monkeypatch.setattr(executor, "run_cases", real)
    ok = finish_job(client, submit(client, qid, 107, att, rid="try-2"), user=107)
    assert ok["status"] == "done" and ok["result"]["is_solved"]
    assert count_rows(107, qid, att) == 1


def test_invalid_request_does_not_use_up_the_submit(client, qid):
    att = new_attempt(108, [qid])
    assert submit(client, qid, 108, att, src="   ", rid="empty").status_code == 400
    assert count_rows(108, qid, att) == 0
    assert finish_job(client, submit(client, qid, 108, att, rid="real"), user=108)["status"] == "done"


def test_double_click_creates_one_row_and_same_job(client, qid):
    att = new_attempt(109, [qid])
    r1 = submit(client, qid, 109, att, rid="dbl-click")
    r2 = submit(client, qid, 109, att, rid="dbl-click")            # second click, same request id
    assert r1.status_code == 202 and r2.status_code in (200, 202)
    res = finish_job(client, r1, user=109)["result"]
    if r2.status_code == 202:
        # Usually the very same job. If the first job finished in the instant between the two
        # clicks, the second click gets its own job, which must return the SAME saved answer.
        again = finish_job(client, r2, user=109)["result"]
        assert again["submission_id"] == res["submission_id"]
    r3 = submit(client, qid, 109, att, rid="dbl-click")            # re-sent after it finished
    assert r3.status_code == 200
    assert r3.json()["submission_id"] == res["submission_id"]
    assert r3.json()["passed_count"] == res["passed_count"]
    assert count_rows(109, qid, att) == 1


def test_resend_with_same_id_works_even_after_the_round_was_finished(client, qid):
    att = new_attempt(110, [qid])
    res = finish_job(client, submit(client, qid, 110, att, rid="late-1"), user=110)["result"]
    client.post(f"/api/coding/{att}/finish", json={}, headers={"X-Test-User": "110"})
    again = submit(client, qid, 110, att, rid="late-1")
    assert again.status_code == 200 and again.json()["submission_id"] == res["submission_id"]


def test_round_score_uses_the_only_submission(client, qid):
    att = new_attempt(111, [qid])
    finish_job(client, submit(client, qid, 111, att, rid="score-1"), user=111)
    done = client.post(f"/api/coding/{att}/finish", json={"time_taken_seconds": 9}, headers={"X-Test-User": "111"})
    assert done.status_code == 200 and done.json()["score_percent"] == 100.0 and done.json()["solved_count"] == 1


def test_server_saves_result_even_if_the_tab_is_closed(client, qid):
    """The browser never polls: the job still finishes and the row is saved by the server."""
    att = new_attempt(112, [qid])
    r = submit(client, qid, 112, att, rid="closed-tab")
    assert r.status_code == 202
    deadline = time.time() + 30
    while count_rows(112, qid, att) == 0 and time.time() < deadline:
        time.sleep(0.2)
    assert count_rows(112, qid, att) == 1


# ---------------- compile errors: COMPILE_ERROR_USES_SUBMIT ----------------
def test_compile_error_uses_the_submit_by_default(client, qid, monkeypatch):
    monkeypatch.setattr(coding, "COMPILE_ERROR_USES_SUBMIT", True)
    att = new_attempt(113, [qid])
    res = finish_job(client, submit(client, qid, 113, att, src=BAD_C, rid="ce-1"), user=113)["result"]
    assert res["recorded"] and res["compile_error"] and res["passed_count"] == 0
    assert count_rows(113, qid, att) == 1                          # recorded, student moves on
    assert submit(client, qid, 113, att, rid="ce-2").status_code == 409


def test_compile_error_free_retry_when_flag_is_false(client, qid, monkeypatch):
    monkeypatch.setattr(coding, "COMPILE_ERROR_USES_SUBMIT", False)
    att = new_attempt(114, [qid])
    res = finish_job(client, submit(client, qid, 114, att, src=BAD_C, rid="ce-a"), user=114)["result"]
    assert res["recorded"] is False and res["compile_error"] and res["submission_id"] is None
    assert count_rows(114, qid, att) == 0                          # nothing saved, Submit not used up
    ok = finish_job(client, submit(client, qid, 114, att, rid="ce-b"), user=114)["result"]
    assert ok["recorded"] and ok["is_solved"]
    assert count_rows(114, qid, att) == 1
    assert submit(client, qid, 114, att, rid="ce-c").status_code == 409


# ---------------- restart recovery ----------------
def _simulate_restart():
    q = job_queue.queue
    with q._cv:
        q._jobs.clear()
        q._active.clear()
        for lane in q._lanes.values():
            lane.clear()


def test_restart_after_job_saved_resend_returns_saved_answer(client, qid):
    att = new_attempt(115, [qid])
    r = submit(client, qid, 115, att, rid="rs-1")
    res = finish_job(client, r, user=115)["result"]
    jid = r.json()["job_id"]
    _simulate_restart()
    assert client.get(f"/api/coding/jobs/{jid}", headers={"X-Test-User": "115"}).status_code == 404   # unknown job
    again = submit(client, qid, 115, att, rid="rs-1")              # the browser re-sends the SAME request
    assert again.status_code == 200 and again.json()["submission_id"] == res["submission_id"]
    assert count_rows(115, qid, att) == 1


def test_restart_before_job_ran_resend_creates_exactly_one_row(client, qid, monkeypatch):
    import threading
    att = new_attempt(116, [qid])
    gate = threading.Event()
    real = executor.run_cases
    monkeypatch.setattr(executor, "run_cases", lambda *a, **k: (gate.wait(10), real(*a, **k))[1])
    r = submit(client, qid, 116, att, rid="rs-2")
    assert r.status_code == 202
    time.sleep(0.2)
    _simulate_restart()                                            # the waiting job is lost
    gate.set()
    time.sleep(0.5)                                                # (an orphaned thread may still save it: that is fine)
    again = submit(client, qid, 116, att, rid="rs-2")
    assert again.status_code in (200, 202)
    if again.status_code == 202:
        finish_job(client, again, user=116)
    assert count_rows(116, qid, att) == 1


# ---------------- load: 40 students at once, nobody gets "busy" ----------------
def test_40_simultaneous_submits_all_succeed_no_503(client, qid):
    users = list(range(200, 240))
    attempts = {u: new_attempt(u, [qid]) for u in users}
    langs = ["c", "cpp", "java"]

    def one(u):
        lang = langs[u % 3]
        r = submit(client, qid, u, attempts[u], lang=lang, rid=f"load-{u}")
        assert r.status_code == 202, (u, r.status_code, r.text)
        job = finish_job(client, r, user=u, timeout=170)
        return job

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=40) as pool:
        jobs = list(pool.map(one, users))
    assert all(j["status"] == "done" for j in jobs), [j for j in jobs if j["status"] != "done"][:2]
    assert all(j["result"]["is_solved"] for j in jobs)
    for u in users:
        assert count_rows(u, qid, attempts[u]) == 1
    print(f"40 submits finished in {time.time() - t0:.1f}s")