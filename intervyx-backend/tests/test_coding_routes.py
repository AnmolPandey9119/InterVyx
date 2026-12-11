"""End-to-end checks of the coding-round routes with the real C/C++/Java executor
and the job queue (Run / Submit for C, C++, Java return 202 + job id)."""
import pytest

from conftest import SOLUTIONS, BAD_C, finish_job
from models import executor, job_queue
import main


def test_health_reports_code_runner_and_queue(client):
    body = client.get("/api/health").json()
    assert body["status"] == "ok"
    assert body["code_runner"]["mode"] == "local"
    q = body["code_queue"]
    assert {"running", "waiting", "slots"} <= set(q)
    assert q["slots"] == 1          # Render Standard = 1 CPU


@pytest.mark.parametrize("lang", ["c", "cpp", "java"])
def test_run_samples_through_queue(client, qid, lang):
    r = client.post(f"/api/coding/questions/{qid}/run", json={"language": lang, "source_code": SOLUTIONS[lang]})
    assert r.status_code == 202, r.text
    assert "job_id" in r.json()
    job = finish_job(client, r)
    assert job["status"] == "done"
    res = job["result"]
    assert res["compile_error"] is None
    assert (res["passed_count"], res["total_count"]) == (2, 2)


@pytest.mark.parametrize("lang", ["c", "cpp", "java"])
def test_submit_grades_hidden_cases_and_hides_their_answers(client, qid, lang):
    r = client.post(f"/api/coding/questions/{qid}/submit",
                    json={"language": lang, "source_code": SOLUTIONS[lang], "time_taken_seconds": 5})
    assert r.status_code == 202, r.text
    res = finish_job(client, r)["result"]
    assert res["is_solved"] and res["passed_count"] == 4 and res["recorded"] and res["submission_id"]
    hidden = [c for c in res["results"] if not c["is_sample"]]
    assert hidden and all(c["expected_output"] is None and c["input"] is None for c in hidden)


def test_wrong_answer_is_not_solved(client, qid):
    wrong = SOLUTIONS["c"].replace("a+b", "a-b")
    r = client.post(f"/api/coding/questions/{qid}/submit", json={"language": "c", "source_code": wrong})
    res = finish_job(client, r)["result"]
    assert not res["is_solved"] and res["passed_count"] < res["total_count"]


def test_compile_error_surfaces_to_candidate(client, qid):
    r = client.post(f"/api/coding/questions/{qid}/run",
                    json={"language": "java", "source_code": "public class Main { oops }"})
    res = finish_job(client, r)["result"]
    assert res["compile_error"] and res["passed_count"] == 0


def test_python_and_javascript_still_graded_in_the_request_no_queue(client, qid):
    """Browser-run languages never enter the queue: the browser sends its results, answer is a plain 200."""
    cases = client.get(f"/api/coding/questions/{qid}/cases?mode=run").json()["cases"]
    results = [{"case_id": c["case_id"], "actual_output": str(sum(int(x) for x in c["input"].split())),
                "error": None, "timed_out": False} for c in cases]
    for lang in ("python", "javascript"):
        r = client.post(f"/api/coding/questions/{qid}/run", json={"language": lang, "results": results})
        assert r.status_code == 200
        assert r.json()["passed_count"] == 2


def test_empty_source_is_a_clear_400(client, qid):
    r = client.post(f"/api/coding/questions/{qid}/run", json={"language": "c", "source_code": "   "})
    assert r.status_code == 400


def test_source_longer_than_50000_characters_is_rejected(client, qid):
    r = client.post(f"/api/coding/questions/{qid}/run", json={"language": "c", "source_code": "x" * 50001})
    assert r.status_code == 422


def test_runner_down_is_a_failed_job_with_friendly_message_not_a_500(client, qid, monkeypatch):
    def down(*a, **k):
        raise executor.ExecutorUnavailable("down")
    monkeypatch.setattr(executor, "run_cases", down)
    r = client.post(f"/api/coding/questions/{qid}/run", json={"language": "c", "source_code": SOLUTIONS["c"]})
    assert r.status_code == 202
    job = finish_job(client, r)
    assert job["status"] == "failed" and "not available" in job["error"]


def test_never_503_when_runner_reports_busy(client, qid, monkeypatch):
    real = executor.run_cases
    calls = {"n": 0}

    def busy_once(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise executor.ExecutorBusy("busy", retry_after=1)
        return real(*a, **k)
    monkeypatch.setattr(executor, "run_cases", busy_once)
    r = client.post(f"/api/coding/questions/{qid}/run", json={"language": "c", "source_code": SOLUTIONS["c"]})
    assert r.status_code == 202
    job = finish_job(client, r)
    assert job["status"] == "done" and job["result"]["passed_count"] == 2


def test_job_is_private_to_its_student_and_unknown_is_404(client, qid):
    r = client.post(f"/api/coding/questions/{qid}/run", json={"language": "c", "source_code": SOLUTIONS["c"]},
                    headers={"X-Test-User": "7"})
    jid = r.json()["job_id"]
    assert client.get(f"/api/coding/jobs/{jid}", headers={"X-Test-User": "8"}).status_code == 404
    assert client.get("/api/coding/jobs/does-not-exist", headers={"X-Test-User": "7"}).status_code == 404
    finish_job(client, r, user=7)


def test_long_poll_wait_is_capped_at_20(client):
    assert client.get("/api/coding/jobs/x?wait=21").status_code == 422


def test_cors_exposes_retry_after(client):
    r = client.get("/api/health", headers={"Origin": "https://intervyx.vercel.app"})
    assert "retry-after" in r.headers.get("access-control-expose-headers", "").lower()


# ---------------- Task 4: soft limits on Run ----------------
def test_run_needs_5_seconds_between_runs_429_with_retry_after(client, qid):
    job_queue.run_limiter.min_interval = 5
    body = {"language": "c", "source_code": SOLUTIONS["c"]}
    r1 = client.post(f"/api/coding/questions/{qid}/run", json=body, headers={"X-Test-User": "21"})
    assert r1.status_code == 202
    finish_job(client, r1, user=21)
    r2 = client.post(f"/api/coding/questions/{qid}/run", json=body, headers={"X-Test-User": "21"})
    assert r2.status_code == 429
    assert 1 <= int(r2.headers["Retry-After"]) <= 5
    assert "wait" in r2.json()["detail"].lower()
    # another student is not affected
    r3 = client.post(f"/api/coding/questions/{qid}/run", json=body, headers={"X-Test-User": "22"})
    assert r3.status_code == 202
    finish_job(client, r3, user=22)


def test_run_daily_fair_use_limit_per_problem(client, qid):
    job_queue.run_limiter.daily_limit = 3
    body = {"language": "c", "source_code": SOLUTIONS["c"]}
    for _ in range(3):
        r = client.post(f"/api/coding/questions/{qid}/run", json=body, headers={"X-Test-User": "31"})
        assert r.status_code == 202
        finish_job(client, r, user=31)
    r = client.post(f"/api/coding/questions/{qid}/run", json=body, headers={"X-Test-User": "31"})
    assert r.status_code == 429 and "today" in r.json()["detail"].lower()


def test_second_run_while_first_is_active_is_refused_friendly(client, qid, monkeypatch):
    import threading
    gate = threading.Event()
    real = executor.run_cases
    monkeypatch.setattr(executor, "run_cases", lambda *a, **k: (gate.wait(10), real(*a, **k))[1])
    body = {"language": "c", "source_code": SOLUTIONS["c"]}
    r1 = client.post(f"/api/coding/questions/{qid}/run", json=body, headers={"X-Test-User": "41"})
    assert r1.status_code == 202
    import time
    time.sleep(0.3)   # the job is now running (not just waiting)
    r2 = client.post(f"/api/coding/questions/{qid}/run", json=body, headers={"X-Test-User": "41"})
    assert r2.status_code == 429 and "still in progress" in r2.json()["detail"]
    gate.set()
    finish_job(client, r1, user=41)


def test_run_limit_does_not_apply_to_python_or_submit(client, qid):
    job_queue.run_limiter.min_interval = 60
    for _ in range(3):
        r = client.post(f"/api/coding/questions/{qid}/run", json={"language": "python", "results": []},
                        headers={"X-Test-User": "51"})
        assert r.status_code == 200


# ---------------- Run in the browser for C / C++ / Java (Submit stays on the server) ----------------
def _sample_results(client, qid, answers):
    cases = client.get(f"/api/coding/questions/{qid}/cases?mode=run").json()["cases"]
    return [{"case_id": c["case_id"], "actual_output": answers(c["input"]), "error": None, "timed_out": False} for c in cases]


@pytest.mark.parametrize("lang", ["c", "cpp", "java"])
def test_run_with_browser_results_is_graded_right_away_no_queue(client, qid, lang):
    """The browser compiled and ran the program itself and sends the outputs: plain 200, no job, no server compile."""
    results = _sample_results(client, qid, lambda inp: str(sum(int(x) for x in inp.split())))
    r = client.post(f"/api/coding/questions/{qid}/run", json={"language": lang, "source_code": "// compiled in the browser", "results": results})
    assert r.status_code == 200, r.text
    assert (r.json()["passed_count"], r.json()["total_count"]) == (2, 2)


def test_browser_run_with_wrong_output_fails_the_case(client, qid):
    results = _sample_results(client, qid, lambda inp: "999")
    r = client.post(f"/api/coding/questions/{qid}/run", json={"language": "cpp", "source_code": "x", "results": results})
    assert r.status_code == 200 and r.json()["passed_count"] == 0


def test_browser_run_does_not_touch_the_server_compiler_or_the_run_limits(client, qid, monkeypatch):
    calls = {"n": 0}
    monkeypatch.setattr(executor, "run_cases", lambda *a, **k: calls.__setitem__("n", calls["n"] + 1))
    job_queue.run_limiter.min_interval = 60
    results = _sample_results(client, qid, lambda inp: "3")
    for _ in range(3):
        r = client.post(f"/api/coding/questions/{qid}/run", headers={"X-Test-User": "61"},
                        json={"language": "c", "source_code": "x", "results": results})
        assert r.status_code == 200
    assert calls["n"] == 0


def test_run_without_browser_results_still_falls_back_to_the_server_queue(client, qid):
    r = client.post(f"/api/coding/questions/{qid}/run", json={"language": "c", "source_code": SOLUTIONS["c"], "results": []})
    assert r.status_code == 202
    assert finish_job(client, r)["result"]["passed_count"] == 2


def test_submit_ignores_browser_results_and_always_grades_on_the_server(client, qid):
    """A student cannot fake a Submit by sending made-up outputs: C/C++/Java are re-run on the server."""
    fake = [{"case_id": 1, "actual_output": "3", "error": None, "timed_out": False}] * 4
    wrong = SOLUTIONS["c"].replace("a+b", "a-b")
    r = client.post(f"/api/coding/questions/{qid}/submit", json={"language": "c", "source_code": wrong, "results": fake})
    assert r.status_code == 202
    res = finish_job(client, r)["result"]
    assert not res["is_solved"]