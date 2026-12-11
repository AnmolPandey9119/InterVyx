"""Unit tests of the queue itself (fake work, no compilers needed)."""
import threading
import time

import pytest

from models import job_queue
from models.job_queue import JobQueue, JobError, UserBusy, DONE, FAILED, QUEUED, RunLimiter


def _wait(job, timeout=10):
    end = time.time() + timeout
    while not job.is_finished and time.time() < end:
        time.sleep(0.01)
    assert job.is_finished, "job did not finish"


@pytest.fixture
def q():
    queue = JobQueue(dispatchers=1, ttl=600, max_wait=120)
    yield queue
    queue.stop()


def _blocker(queue):
    """Occupy the single dispatcher until released."""
    gate, started = threading.Event(), threading.Event()

    def work():
        started.set()
        gate.wait(10)
        return "blocker"
    job, _ = queue.enqueue("run", 999, work)
    assert started.wait(5)
    return job, gate


def test_submit_is_served_before_run(q):
    order = []
    blocker, gate = _blocker(q)
    run_a, _ = q.enqueue("run", 1, lambda: order.append("run-1") or 1)
    run_b, _ = q.enqueue("run", 2, lambda: order.append("run-2") or 2)
    sub, _ = q.enqueue("submit", 3, lambda: order.append("submit-3") or 3)   # arrives LAST
    gate.set()
    for j in (blocker, run_a, run_b, sub):
        _wait(j)
    assert order == ["submit-3", "run-1", "run-2"]


def test_students_take_turns_round_robin(q):
    # White-box: several waiting jobs of ONE student must not push other students back.
    order = []
    blocker, gate = _blocker(q)
    from models.job_queue import Job
    with q._cv:
        for name, uid in [("a1", 1), ("a2", 1), ("a3", 1), ("b1", 2), ("c1", 3)]:
            j = Job("run", uid, (lambda n=name: order.append(n) or n))
            q._jobs[j.id] = j
            q._lanes["run"].setdefault(uid, __import__("collections").deque()).append(j)
    gate.set()
    deadline = time.time() + 10
    while len(order) < 5 and time.time() < deadline:
        time.sleep(0.02)
    assert order == ["a1", "b1", "c1", "a2", "a3"]


def test_one_run_and_one_submit_per_student(q):
    blocker, gate = _blocker(q)
    run1, _ = q.enqueue("run", 1, lambda: "r1")
    sub1, _ = q.enqueue("submit", 1, lambda: "s1")           # different lane: allowed
    with pytest.raises(UserBusy):
        q.enqueue("submit", 1, lambda: "s2")                 # second Submit while one is active
    gate.set()
    _wait(run1)
    _wait(sub1)
    sub2, created = q.enqueue("submit", 1, lambda: "s2")     # the first one is over: allowed again
    assert created
    _wait(sub2)


def test_new_run_replaces_older_waiting_run(q):
    blocker, gate = _blocker(q)
    old, _ = q.enqueue("run", 1, lambda: "old")
    new, created = q.enqueue("run", 1, lambda: "new")
    assert created and old.state == FAILED and old.error_code == "replaced"
    gate.set()
    _wait(new)
    assert new.state == DONE and new.result == "new"
    assert q.stats()["replaced"] == 1


def test_run_not_replaced_while_running(q):
    blocker, gate = _blocker(q)          # user 999's Run is RUNNING
    with pytest.raises(UserBusy):
        q.enqueue("run", 999, lambda: "again")
    gate.set()
    _wait(blocker)


def test_same_client_request_id_returns_same_job(q):
    blocker, gate = _blocker(q)
    a, c1 = q.enqueue("submit", 5, lambda: "x", client_request_id="abc")
    b, c2 = q.enqueue("submit", 5, lambda: "y", client_request_id="abc")      # double click
    assert c1 and not c2 and a is b
    gate.set()
    _wait(a)
    assert a.result == "x"


def test_waiting_too_long_becomes_failed_with_friendly_message():
    queue = JobQueue(dispatchers=1, ttl=600, max_wait=1)
    try:
        blocker, gate = _blocker(queue)
        waiting, _ = queue.enqueue("run", 1, lambda: "never")
        job_queue_time = time.monotonic()
        waiting.created = job_queue_time - 5          # it has waited 5 s > max_wait 1 s
        gate.set()
        _wait(waiting)
        assert waiting.state == FAILED and waiting.error_code == "expired"
        assert "waited too long" in waiting.error
        assert queue.stats()["expired"] >= 1
    finally:
        queue.stop()


def test_finished_results_are_forgotten_after_ttl():
    queue = JobQueue(dispatchers=1, ttl=1, max_wait=120)
    try:
        job, _ = queue.enqueue("run", 1, lambda: "x")
        _wait(job)
        assert queue.get(job.id) is job
        job.finished -= 10                             # pretend it ended 10 s ago
        queue._stop_evt.wait(0)                         # (janitor ticks every 5 s)
        deadline = time.time() + 8
        while queue.get(job.id) and time.time() < deadline:
            time.sleep(0.2)
        assert queue.get(job.id) is None
    finally:
        queue.stop()


def test_job_error_and_crash_become_failed_jobs_not_dead_threads(q):
    def friendly():
        raise JobError("please fix X", "custom")

    def crash():
        raise RuntimeError("boom")
    a, _ = q.enqueue("run", 1, friendly)
    _wait(a)
    b, _ = q.enqueue("run", 2, crash)
    _wait(b)
    c, _ = q.enqueue("run", 3, lambda: "still alive")
    _wait(c)
    assert (a.state, a.error) == (FAILED, "please fix X")
    assert b.state == FAILED and "try again" in b.error
    assert c.state == DONE


def test_busy_remote_runner_is_retried_not_surfaced(q, monkeypatch):
    from models import executor
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] == 1:
            raise executor.ExecutorBusy("busy", retry_after=1)
        return "ok"
    job, _ = q.enqueue("run", 1, flaky)
    _wait(job, 15)
    assert job.state == DONE and job.result == "ok" and calls["n"] == 2


def test_stats_numbers(q):
    blocker, gate = _blocker(q)
    q.enqueue("run", 1, lambda: 1)
    q.enqueue("submit", 2, lambda: 2)
    s = q.stats()
    assert s["running"] == 1 and s["waiting"] == 2 and s["waiting_submit"] == 1 and s["dispatchers"] == 1
    gate.set()


def test_queue_position(q):
    blocker, gate = _blocker(q)
    r1, _ = q.enqueue("run", 1, lambda: 1)
    r2, _ = q.enqueue("run", 2, lambda: 2)
    s1, _ = q.enqueue("submit", 3, lambda: 3)
    assert q.queue_position(s1) == 0 and q.queue_position(r1) == 1 and q.queue_position(r2) == 2
    gate.set()


def test_long_poll_wakes_up_when_job_finishes(q):
    import asyncio
    gate = threading.Event()
    job, _ = q.enqueue("run", 1, lambda: gate.wait(10) and "late")

    async def go():
        threading.Timer(0.3, gate.set).start()
        t0 = time.monotonic()
        await q.wait(job, 8)
        return time.monotonic() - t0
    waited = asyncio.run(go())
    assert job.is_finished and waited < 3          # woke up long before the 8 s timeout


def test_long_poll_times_out_with_current_state(q):
    import asyncio
    gate = threading.Event()
    job, _ = q.enqueue("run", 1, lambda: gate.wait(10))
    t0 = time.monotonic()
    asyncio.run(q.wait(job, 0.5))
    assert 0.4 < time.monotonic() - t0 < 3 and not job.is_finished
    gate.set()


def test_run_limiter_interval_and_daily():
    lim = RunLimiter(min_interval=5, daily_limit=3)
    assert lim.check(1, 10) is None
    lim.record(1, 10)
    reason, retry = lim.check(1, 10)
    assert reason == "interval" and 1 <= retry <= 5
    assert lim.check(1, 11) is None and lim.check(2, 10) is None          # other problem / other student
    lim2 = RunLimiter(min_interval=0, daily_limit=3)
    for _ in range(3):
        lim2.record(1, 10)
    reason, retry = lim2.check(1, 10)
    assert reason == "daily" and retry > 0