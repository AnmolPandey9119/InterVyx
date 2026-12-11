# ============================================================
# Code executor for C, C++ and Java  (public API used by routes/coding.py)
# File: models/executor.py
#
# Python and JavaScript run in the candidate's browser (js/code-runner.js).
# C, C++ and Java are compiled and run on the SERVER side, by one of two
# interchangeable backends behind the same run_cases() call:
#
#   local   compile + run inside this process (models/sandbox.py).
#           Zero setup, but it shares the web server's CPU and RAM, so it
#           only handles a couple of candidates at a time.
#
#   remote  POST the job to one or more standalone compiler services
#           (compiler-service/ in this repo). Run it on its own host,
#           add more hosts to scale, keep the web backend small.
#
# Choosing (environment variables):
#   CODE_EXEC_BACKEND         auto (default) | local | remote
#                             auto = remote when CODE_EXEC_URLS is set, else local
#   CODE_EXEC_URLS            comma-separated runner base URLs, e.g.
#                             https://runner-1.example.com,https://runner-2.example.com
#   CODE_EXEC_KEY             shared secret; must equal the runner's RUNNER_API_KEY
#   CODE_EXEC_FALLBACK_LOCAL  true -> if every runner is down/busy, run locally
#   CODE_EXEC_MAX_CONCURRENT, CODE_EXEC_MAX_QUEUE, ...  see models/sandbox.py
#
# Switching from local to remote needs NO code change and no frontend change.
# ============================================================

import itertools
import logging
import os
import threading
import time
from typing import List, Optional

from models import sandbox
from models.sandbox import ExecutorBusy, ExecutorUnavailable, SERVER_LANGUAGES  # noqa: F401  (re-exported)

logger = logging.getLogger("executor")


def _truthy(value: Optional[str]) -> bool:
    return (value or "").strip().lower() in ("1", "true", "yes", "on")


# ------------------------------------------------------------
# Local backend
# ------------------------------------------------------------
class LocalBackend:
    name = "local"

    def run_cases(self, language: str, source: str, stdins: List[str]) -> dict:
        return sandbox.run_cases(language, source, stdins)

    def status(self) -> dict:
        return {"mode": "local", **sandbox.status()}

    def parallelism(self) -> int:
        return sandbox.MAX_CONCURRENT


# ------------------------------------------------------------
# Remote backend (one or more compiler services)
# ------------------------------------------------------------
class _Node:
    def __init__(self, url: str):
        self.url = url
        self.down_until = 0.0


class RemoteBackend:
    name = "remote"
    CONNECT_TIMEOUT = 5.0
    MAX_ATTEMPTS = 3            # nodes tried per request

    def __init__(self, urls: List[str], api_key: str, fallback_local: bool = False):
        import httpx   # already a backend dependency

        if not urls:
            raise ValueError("RemoteBackend needs at least one URL")
        self._httpx = httpx
        self._client = httpx.Client()
        self._nodes = [_Node(u.strip().rstrip("/")) for u in urls if u.strip()]
        self._key = api_key
        self._fallback_local = fallback_local
        self._rr = itertools.count()
        self._lock = threading.Lock()

    def _order(self) -> List[_Node]:
        n = len(self._nodes)
        with self._lock:
            start = next(self._rr) % n
        ordered = [self._nodes[(start + i) % n] for i in range(n)]
        now = time.monotonic()
        healthy = [x for x in ordered if x.down_until <= now]
        return (healthy or ordered)[: self.MAX_ATTEMPTS]

    def _timeout(self, language: str, n_cases: int):
        per_case = sandbox.RUN_TIMEOUT.get(language, 6) + 1
        read = sandbox.QUEUE_WAIT_SECONDS + sandbox.COMPILE_TIMEOUT + n_cases * per_case + 10
        return self._httpx.Timeout(connect=self.CONNECT_TIMEOUT, read=read, write=15.0, pool=5.0)

    def run_cases(self, language: str, source: str, stdins: List[str]) -> dict:
        if language not in SERVER_LANGUAGES:
            raise ValueError(f"{language} is not a server-side language")

        payload = {"language": language, "source_code": source, "stdins": list(stdins)}
        headers = {"X-Runner-Key": self._key}
        timeout = self._timeout(language, len(stdins))
        busy_retry: Optional[int] = None
        last_error = "no runner reachable"

        for node in self._order():
            try:
                resp = self._client.post(f"{node.url}/v1/execute", json=payload, headers=headers, timeout=timeout)
            except self._httpx.HTTPError as exc:       # connect error, timeout, reset...
                node.down_until = time.monotonic() + 15
                last_error = f"{type(exc).__name__}"
                logger.warning("runner %s unreachable: %s", node.url, exc)
                continue

            code = resp.status_code
            if code == 200:
                data = resp.json()
                if not isinstance(data, dict) or "results" not in data or "compile_error" not in data:
                    node.down_until = time.monotonic() + 15
                    last_error = "malformed response"
                    continue
                return {"compile_error": data["compile_error"], "results": data["results"]}
            if code == 503:                                  # busy, not broken
                try:
                    busy_retry = int(resp.headers.get("Retry-After", "3"))
                except ValueError:
                    busy_retry = 3
                continue
            if code in (401, 403):
                node.down_until = time.monotonic() + 60
                last_error = "runner rejected CODE_EXEC_KEY"
                logger.error("runner %s rejected our key -- check CODE_EXEC_KEY / RUNNER_API_KEY", node.url)
                continue
            if code >= 500:
                node.down_until = time.monotonic() + 10
                last_error = f"runner error {code}"
                continue
            # other 4xx means *we* sent a bad request -- retrying elsewhere won't help
            raise ExecutorUnavailable(f"Compiler service rejected the request ({code}).")

        if self._fallback_local:
            logger.warning("all runners failed (%s); falling back to local execution", last_error)
            return sandbox.run_cases(language, source, stdins)
        if busy_retry is not None:
            raise ExecutorBusy("The code runner is busy right now.", busy_retry)
        raise ExecutorUnavailable(f"The code runner is unavailable ({last_error}).")

    def parallelism(self) -> int:
        return max(1, 2 * len(self._nodes))     # a runner defaults to 2 compile slots

    def status(self) -> dict:
        now = time.monotonic()
        return {
            "mode": "remote",
            "nodes": len(self._nodes),
            "nodes_healthy": sum(1 for n in self._nodes if n.down_until <= now),
        }


# ------------------------------------------------------------
# Backend selection
# ------------------------------------------------------------
def _build_backend():
    mode = os.getenv("CODE_EXEC_BACKEND", "auto").strip().lower()
    urls = [u for u in os.getenv("CODE_EXEC_URLS", "").split(",") if u.strip()]
    if mode == "local" or (mode == "auto" and not urls):
        return LocalBackend()
    if not urls:
        raise RuntimeError("CODE_EXEC_BACKEND=remote requires CODE_EXEC_URLS")
    key = os.getenv("CODE_EXEC_KEY", "")
    if not key:
        raise RuntimeError("CODE_EXEC_URLS is set but CODE_EXEC_KEY is empty")
    return RemoteBackend(urls, key, _truthy(os.getenv("CODE_EXEC_FALLBACK_LOCAL")))


_backend = _build_backend()
logger.info("Code executor backend: %s", _backend.name)


def run_cases(language: str, source: str, stdins: List[str]) -> dict:
    """Compile `source` once, run it against each stdin string.

    Returns {"compile_error": str|None,
             "results": [{output, error, timed_out, time_ms}, ...]}
    Raises ExecutorBusy / ExecutorUnavailable / FileNotFoundError.
    """
    return _backend.run_cases(language, source, stdins)


def status() -> dict:
    """Cheap, network-free snapshot for /api/health."""
    return _backend.status()


def parallelism() -> int:
    """How many programs can be compiled/run at once (= compile slots)."""
    return _backend.parallelism()