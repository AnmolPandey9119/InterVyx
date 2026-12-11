# ============================================================
# Job queue for C / C++ / Java  (Run and Submit)
# File: models/job_queue.py
#
# Why this exists
#   Compiling is slow and the server has ONE CPU. Instead of answering
#   "busy" (HTTP 503) when many students press Run/Submit together, every
#   request becomes a JOB that waits its turn. The browser gets a job id
#   straight away and then long-polls GET /api/coding/jobs/{id}.
#
# Design (kept deliberately small -- no Redis, no new service)
#   * In memory, inside the single backend process. Do NOT run more than
#     one uvicorn worker: the queue, the compile slots and the Run limits
#     all live in this process's memory.
#   * Two lanes: SUBMIT is always served before RUN (a graded answer must
#     never wait behind practice runs).
#   * Fair: inside a lane, students take turns (round-robin per student).
#   * Per-student caps: at most 1 waiting-or-running Run job and 1 Submit
#     job per student. A new Run replaces the same student's older WAITING
#     Run. (So a heavy user can never fill the line.)
#   * N dispatcher threads (default = number of compile slots) take jobs
#     from the lanes and call job.work().
#   * Finished results are kept for CODE_EXEC_JOB_TTL seconds (600).
#   * A job that waited longer than CODE_EXEC_JOB_MAX_WAIT seconds (120)
#     becomes `failed` with a friendly message (never silently lost).
#   * The server restarting loses waiting jobs. The browser notices
#     (job id unknown -> 404) and re-sends the same request with the same
#     client_request_id, which is safe (see routes/coding.py).
# ============================================================

import asyncio
import logging
import secrets
import threading
import time
from collections import OrderedDict, deque
from typing import Any, Callable, Dict, List, Optional, Tuple

import config
from models import executor

logger = logging.getLogger("job_queue")

QUEUED = "queued"
RUNNING = "running"
DONE = "done"
FAILED = "failed"

LANES = ("submit", "run")        # order = priority


class UserBusy(Exception):
    """The student already has an active job of this kind."""

    def __init__(self, kind: str, retry_after: int = 3):
        super().__init__(kind)
        self.kind = kind
        self.retry_after = retry_after


class JobError(Exception):
    """Raised by job.work() for a failure the student should read."""

    def __init__(self, message: str, code: str = "failed"):
        super().__init__(message)
        self.message = message
        self.code = code


class Job:
    def __init__(self, kind: str, user_id: int, work: Callable[[], Any], client_request_id: Optional[str] = None):
        self.id = secrets.token_urlsafe(18)
        self.kind = kind
        self.user_id = user_id
        self.work = work
        self.client_request_id = client_request_id
        self.state = QUEUED
        self.result: Any = None
        self.error: Optional[str] = None
        self.error_code: Optional[str] = None
        self.created = time.monotonic()
        self.started: Optional[float] = None
        self.finished: Optional[float] = None
        self.waiters: List[Tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []

    @property
    def is_finished(self) -> bool:
        return self.state in (DONE, FAILED)


class JobQueue:
    def __init__(self, dispatchers: Optional[int] = None, ttl: Optional[int] = None, max_wait: Optional[int] = None):
        self.dispatchers = max(1, dispatchers if dispatchers is not None else self._default_dispatchers())
        self.ttl = ttl if ttl is not None else config.CODE_EXEC_JOB_TTL
        self.max_wait = max_wait if max_wait is not None else config.CODE_EXEC_JOB_MAX_WAIT

        self._cv = threading.Condition()
        self._lanes: Dict[str, "OrderedDict[int, deque]"] = {k: OrderedDict() for k in LANES}
        self._jobs: Dict[str, Job] = {}
        self._active: Dict[Tuple[str, int], Job] = {}     # (kind, user_id) -> waiting/running job
        self._threads: List[threading.Thread] = []
        self._started = False
        self._stop = False
        self._stop_evt = threading.Event()
        self.counters = {"enqueued": 0, "done": 0, "failed": 0, "expired": 0, "replaced": 0}
        self.longest_wait_seconds = 0.0

    @staticmethod
    def _default_dispatchers() -> int:
        if config.CODE_EXEC_DISPATCHERS > 0:
            return config.CODE_EXEC_DISPATCHERS
        try:
            return executor.parallelism()
        except Exception:
            return 1

    # ---------------------------------------------------------
    # lifecycle
    # ---------------------------------------------------------
    def start(self) -> None:
        with self._cv:
            if self._started:
                return
            self._started = True
            self._stop = False
            self._stop_evt.clear()
            for i in range(self.dispatchers):
                t = threading.Thread(target=self._dispatch_loop, name=f"code-dispatch-{i}", daemon=True)
                t.start()
                self._threads.append(t)
            j = threading.Thread(target=self._janitor_loop, name="code-janitor", daemon=True)
            j.start()
            self._threads.append(j)

    def stop(self) -> None:
        with self._cv:
            self._stop = True
            self._cv.notify_all()
        self._stop_evt.set()
        for t in self._threads:
            t.join(timeout=3)
        self._threads = []
        self._started = False

    # ---------------------------------------------------------
    # public API
    # ---------------------------------------------------------
    def enqueue(self, kind: str, user_id: int, work: Callable[[], Any],
                client_request_id: Optional[str] = None) -> Tuple[Job, bool]:
        """Returns (job, created). created=False means an identical request
        (same student, same client_request_id) is already in the system and
        its job is returned instead (double click / re-sent request)."""
        if kind not in LANES:
            raise ValueError(kind)
        self.start()
        with self._cv:
            existing = self._active.get((kind, user_id))
            if existing is not None:
                if client_request_id and existing.client_request_id == client_request_id:
                    return existing, False
                if kind == "run" and existing.state == QUEUED:
                    self._remove_from_lane(existing)
                    self.counters["replaced"] += 1
                    self._finish_locked(existing, FAILED, error="Replaced by your newer Run.", code="replaced")
                else:
                    raise UserBusy(kind, retry_after=3)
            job = Job(kind, user_id, work, client_request_id)
            self._jobs[job.id] = job
            self._active[(kind, user_id)] = job
            self._lanes[kind].setdefault(user_id, deque()).append(job)
            self.counters["enqueued"] += 1
            self._cv.notify()
            return job, True

    def get(self, job_id: str) -> Optional[Job]:
        with self._cv:
            return self._jobs.get(job_id)

    def queue_position(self, job: Job) -> int:
        """How many jobs are ahead of this one (0 = next / running)."""
        with self._cv:
            if job.state != QUEUED:
                return 0
            ahead = 0
            for lane in LANES:
                users = list(self._lanes[lane].keys())
                if lane == job.kind:
                    for u in users:
                        q = self._lanes[lane][u]
                        if u == job.user_id:
                            break
                        ahead += len(q)
                    break
                ahead += sum(len(q) for q in self._lanes[lane].values())
            return ahead

    async def wait(self, job: Job, timeout: float) -> None:
        """Async long-poll: returns when the job finishes or after `timeout`
        seconds. Uses an asyncio.Event, so no worker thread is blocked."""
        if job.is_finished or timeout <= 0:
            return
        loop = asyncio.get_running_loop()
        ev = asyncio.Event()
        entry = (loop, ev)
        with self._cv:
            if job.is_finished:
                return
            job.waiters.append(entry)
        try:
            await asyncio.wait_for(ev.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            pass
        finally:
            with self._cv:
                try:
                    job.waiters.remove(entry)
                except ValueError:
                    pass

    def stats(self) -> dict:
        with self._cv:
            waiting = {k: sum(len(q) for q in self._lanes[k].values()) for k in LANES}
            running = sum(1 for j in self._active.values() if j.state == RUNNING)
            now = time.monotonic()
            oldest = 0.0
            for lane in LANES:
                for q in self._lanes[lane].values():
                    for j in q:
                        oldest = max(oldest, now - j.created)
            return {
                "dispatchers": self.dispatchers,
                "running": running,
                "waiting": waiting["submit"] + waiting["run"],
                "waiting_submit": waiting["submit"],
                "waiting_run": waiting["run"],
                "oldest_wait_seconds": round(oldest, 1),
                "longest_wait_seconds": round(self.longest_wait_seconds, 1),
                "kept_results": len(self._jobs),
                **self.counters,
            }

    # ---------------------------------------------------------
    # internals (all *_locked helpers expect self._cv to be held)
    # ---------------------------------------------------------
    def _remove_from_lane(self, job: Job) -> None:
        lane = self._lanes[job.kind]
        q = lane.get(job.user_id)
        if q is not None:
            try:
                q.remove(job)
            except ValueError:
                pass
            if not q:
                lane.pop(job.user_id, None)

    def _pop_locked(self) -> Optional[Job]:
        for kind in LANES:
            lane = self._lanes[kind]
            while lane:
                user_id, q = next(iter(lane.items()))
                job = q.popleft()
                if q:
                    lane.move_to_end(user_id)       # round-robin: this student goes to the back
                else:
                    lane.pop(user_id, None)
                if job.state != QUEUED:             # already failed/replaced
                    continue
                if time.monotonic() - job.created > self.max_wait:
                    self.counters["expired"] += 1
                    self._finish_locked(job, FAILED, error=_EXPIRED_MSG, code="expired")
                    continue
                return job
        return None

    def _finish_locked(self, job: Job, state: str, result: Any = None,
                       error: Optional[str] = None, code: Optional[str] = None) -> None:
        job.state = state
        job.result = result
        job.error = error
        job.error_code = code
        job.finished = time.monotonic()
        if self._active.get((job.kind, job.user_id)) is job:
            del self._active[(job.kind, job.user_id)]
        self.counters["done" if state == DONE else "failed"] += 1
        for loop, ev in list(job.waiters):
            try:
                loop.call_soon_threadsafe(ev.set)
            except RuntimeError:                      # event loop already closed
                pass
        job.waiters.clear()

    def _dispatch_loop(self) -> None:
        while True:
            with self._cv:
                job = self._pop_locked()
                while job is None:
                    if self._stop:
                        return
                    self._cv.wait(timeout=1.0)
                    job = self._pop_locked()
                job.state = RUNNING
                job.started = time.monotonic()
                self.longest_wait_seconds = max(self.longest_wait_seconds, job.started - job.created)
            self._execute(job)

    def _execute(self, job: Job) -> None:
        state, result, error, code = DONE, None, None, None
        try:
            while True:
                try:
                    result = job.work()
                    break
                except executor.ExecutorBusy as busy:
                    # Only reachable with a remote runner. Wait and retry while
                    # the job is still inside its allowed waiting time.
                    delay = max(1, int(getattr(busy, "retry_after", 3)))
                    if time.monotonic() + delay - job.created > self.max_wait:
                        raise JobError("The code runner is very busy right now. Please try again in a minute.", "busy")
                    time.sleep(delay)
        except JobError as exc:
            state, error, code = FAILED, exc.message, exc.code
        except (executor.ExecutorUnavailable, FileNotFoundError):
            state, error, code = FAILED, _UNAVAILABLE_MSG, "unavailable"
        except Exception:   # never let a bug kill a dispatcher thread
            logger.exception("job %s (%s) crashed", job.id, job.kind)
            state, error, code = FAILED, "Something went wrong while running your code. Please try again.", "error"
        with self._cv:
            self._finish_locked(job, state, result=result, error=error, code=code)

    def _janitor_loop(self) -> None:
        # Its own timer (not the dispatchers' condition) so a notify() meant
        # for a dispatcher can never be swallowed by the janitor.
        while not self._stop_evt.wait(5.0):
            with self._cv:
                now = time.monotonic()
                # 1. waiting jobs that waited too long
                for kind in LANES:
                    for user_id in list(self._lanes[kind].keys()):
                        q = self._lanes[kind][user_id]
                        for job in list(q):
                            if job.state == QUEUED and now - job.created > self.max_wait:
                                q.remove(job)
                                self.counters["expired"] += 1
                                self._finish_locked(job, FAILED, error=_EXPIRED_MSG, code="expired")
                        if not q:
                            self._lanes[kind].pop(user_id, None)
                # 2. forget finished results after the TTL
                for jid in [j.id for j in self._jobs.values()
                            if j.is_finished and j.finished is not None and now - j.finished > self.ttl]:
                    self._jobs.pop(jid, None)


_EXPIRED_MSG = "Your code waited too long in the line and was not run. Please press the button again."
_UNAVAILABLE_MSG = "The code compiler is not available right now. Your answer was NOT used up - please try again in a minute."


# ============================================================
# Soft limits on "Run" (server-run languages only)
#   * at least MIN_INTERVAL seconds between Runs, per student + problem
#   * at most DAILY_LIMIT Runs per student + problem in 24 hours
# In memory (single process). A server restart resets the counters,
# which is fine for a fair-use limit.
# ============================================================
class RunLimiter:
    MAX_KEYS = 50_000

    def __init__(self, min_interval: Optional[int] = None, daily_limit: Optional[int] = None):
        self.min_interval = config.CODE_RUN_MIN_INTERVAL_SECONDS if min_interval is None else min_interval
        self.daily_limit = config.CODE_RUN_DAILY_LIMIT if daily_limit is None else daily_limit
        self._lock = threading.Lock()
        self._runs: Dict[Tuple[int, int], deque] = {}

    def check(self, user_id: int, question_id: int) -> Optional[Tuple[str, int]]:
        """None if allowed, else (reason, retry_after_seconds). Records nothing."""
        now = time.time()
        with self._lock:
            q = self._runs.get((user_id, question_id))
            if not q:
                return None
            while q and now - q[0] > 86400:
                q.popleft()
            if not q:
                self._runs.pop((user_id, question_id), None)
                return None
            since_last = now - q[-1]
            if since_last < self.min_interval:
                return "interval", max(1, int(self.min_interval - since_last + 0.999))
            if len(q) >= self.daily_limit:
                return "daily", max(1, int(86400 - (now - q[0])))
            return None

    def record(self, user_id: int, question_id: int) -> None:
        with self._lock:
            if len(self._runs) > self.MAX_KEYS:
                self._runs.clear()
            self._runs.setdefault((user_id, question_id), deque()).append(time.time())

    def reset(self) -> None:
        with self._lock:
            self._runs.clear()


queue = JobQueue()
run_limiter = RunLimiter()