# ============================================================
# Sandboxed compile-and-run core for C, C++ and Java
# File: models/sandbox.py
#
# Pure Python, no web-framework imports. It is used in two places:
#   * in-process by models/executor.py  ("local" backend), and
#   * by the standalone compiler-service/ (its Dockerfile copies this
#     exact file), so the sandbox exists in ONE place only.
#
# What it does
#   * Admission control: at most MAX_CONCURRENT programs are compiled /
#     run at once. Extra requests wait in a bounded queue; when the queue
#     is full (or the wait times out) they fail FAST with ExecutorBusy
#     instead of piling up hundreds of blocked threads.
#   * Compile cache: identical source (same language) is compiled once
#     and the artifacts reused -- "Run" followed by "Submit" with the
#     same code, or many candidates submitting the untouched starter,
#     skip the (slow) javac/g++ step. Only artifacts are cached, never
#     the source text.
#   * Isolation between candidates: every concurrency slot runs as its
#     own unprivileged uid (BASE_UID + slot), in a private 0700 scratch
#     directory. One program cannot read another's files or signal its
#     processes. Leftover processes of that uid are killed after each run.
#   * Limits: CPU time, address space (C/C++), file size, open files,
#     process count, wall-clock timeout, capped stdout/stderr, scrubbed
#     environment (no SECRET_KEY / DATABASE_URL / API keys).
#
# What it is NOT: a full jail (no seccomp / network namespace). Run it on
# a host with no secrets -- that is what compiler-service/ is for.
# ============================================================

import atexit
import hashlib
import os
import queue
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from collections import OrderedDict
from typing import Callable, Dict, List, Optional, Tuple

try:  # POSIX only. On Windows the module still imports; running code raises.
    import resource
except ImportError:  # pragma: no cover
    resource = None

SERVER_LANGUAGES = {"c", "cpp", "java"}


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


MAX_CONCURRENT = max(1, _env_int("CODE_EXEC_MAX_CONCURRENT", 1))   # Render Standard = 1 CPU
MAX_QUEUE = max(0, _env_int("CODE_EXEC_MAX_QUEUE", 20))          # waiting requests allowed
QUEUE_WAIT_SECONDS = max(1, _env_int("CODE_EXEC_QUEUE_WAIT", 25))
CACHE_SIZE = max(0, _env_int("CODE_EXEC_CACHE_SIZE", 32))         # 0 disables the cache
CACHE_TTL = max(1, _env_int("CODE_EXEC_CACHE_TTL", 600))          # seconds
BASE_UID = _env_int("CODE_EXEC_BASE_UID", 40000)                  # slot i runs as BASE_UID + i
# Candidate programs and compilers run at LOWER CPU priority than the web
# process (nice 10 by default; 0 disables), so pages stay fast while a
# compile is running on the same single CPU.
NICE_LEVEL = max(0, min(19, _env_int("CODE_EXEC_NICE", 10)))

COMPILE_TIMEOUT = 25                                              # seconds
RUN_TIMEOUT = {"c": 3, "cpp": 3, "java": 6}                       # per test case; JVM start-up is slow
MAX_OUTPUT_BYTES = 64 * 1024
MEMORY_LIMIT_BYTES = 512 * 1024 * 1024                            # C/C++ address-space cap
JAVA_HEAP = "-Xmx256m"

IS_POSIX = resource is not None and hasattr(os, "geteuid")
IS_ROOT = IS_POSIX and os.geteuid() == 0


class ExecutorBusy(Exception):
    """All slots are taken and the queue is full / the wait timed out."""

    def __init__(self, message: str = "The code runner is busy.", retry_after: int = 3):
        super().__init__(message)
        self.retry_after = retry_after


class ExecutorUnavailable(Exception):
    """Code execution can't be performed on this host at all."""


# ------------------------------------------------------------
# Admission control: a pool of slot ids + a bounded waiting line
# ------------------------------------------------------------
class SlotGate:
    def __init__(self, slots: int, max_queue: int):
        self.slots = slots
        self.max_queue = max_queue
        self._free: "queue.Queue[int]" = queue.Queue()
        for i in range(slots):
            self._free.put(i)
        self._lock = threading.Lock()
        self.waiting = 0

    @property
    def running(self) -> int:
        return self.slots - self._free.qsize()

    def _retry_hint(self) -> int:
        return max(2, min(10, 2 + (self.waiting // max(1, self.slots)) * 2))

    def acquire(self, timeout: float) -> int:
        try:
            return self._free.get_nowait()
        except queue.Empty:
            pass
        with self._lock:
            if self.waiting >= self.max_queue:
                raise ExecutorBusy("The code runner is busy right now.", self._retry_hint())
            self.waiting += 1
        try:
            return self._free.get(timeout=timeout)
        except queue.Empty:
            raise ExecutorBusy("The code runner is busy right now.", self._retry_hint())
        finally:
            with self._lock:
                self.waiting -= 1

    def release(self, slot: int) -> None:
        self._free.put(slot)


# ------------------------------------------------------------
# Scratch space. Root-owned and traversable-but-not-listable (0711)
# so one program can't enumerate other runs' directories.
# ------------------------------------------------------------
_ROOT_DIR = tempfile.mkdtemp(prefix="intervyx-sbx-")
if IS_ROOT:
    os.chmod(_ROOT_DIR, 0o711)
atexit.register(lambda: shutil.rmtree(_ROOT_DIR, ignore_errors=True))


def _give_to(path: str, uid: int) -> None:
    """Make `path` private to `uid` (no-op when we aren't root)."""
    if IS_ROOT:
        os.chown(path, uid, uid)
    os.chmod(path, 0o700)


# ------------------------------------------------------------
# Compile cache (artifacts only -- never the source)
# ------------------------------------------------------------
class _Entry:
    def __init__(self, directory: Optional[str], run_cmd: Optional[List[str]], error: Optional[str], ttl: int):
        self.dir = directory
        self.run_cmd = run_cmd
        self.error = error
        self.expires = time.monotonic() + ttl
        self.users = 0
        self.doomed = False

    def destroy(self) -> None:
        if self.dir:
            shutil.rmtree(self.dir, ignore_errors=True)
            self.dir = None


class CompileCache:
    def __init__(self, size: int, ttl: int):
        self.size = size
        self.ttl = ttl
        self._lock = threading.Lock()
        self._entries: "OrderedDict[str, _Entry]" = OrderedDict()
        self._build_locks: Dict[str, threading.Lock] = {}
        self.hits = 0
        self.misses = 0

    def __len__(self) -> int:
        return len(self._entries)

    def _drop_locked(self, key: str) -> None:
        e = self._entries.pop(key, None)
        if e is None:
            return
        if e.users == 0:
            e.destroy()
        else:
            e.doomed = True      # destroyed by release() when the last user finishes

    def _sweep_locked(self) -> None:
        now = time.monotonic()
        for key in [k for k, e in self._entries.items() if e.expires <= now]:
            self._drop_locked(key)
        while len(self._entries) > self.size:
            self._drop_locked(next(iter(self._entries)))

    def acquire(self, key: str, build: Callable[[], Tuple[Optional[_Entry], Optional[str]]]):
        """Returns (entry, compile_error). `entry` must be passed to release()."""
        if self.size == 0:
            entry, err = build()
            if entry is not None:
                entry.users = 1
            return entry, err

        with self._lock:
            self._sweep_locked()
            hit = self._entries.get(key)
            if hit:
                hit.users += 1
                self._entries.move_to_end(key)
                self.hits += 1
                return (hit, None) if hit.error is None else (hit, hit.error)
            klock = self._build_locks.setdefault(key, threading.Lock())

        with klock:                       # one compile per distinct source at a time
            with self._lock:
                hit = self._entries.get(key)
                if hit:
                    hit.users += 1
                    self._entries.move_to_end(key)
                    self.hits += 1
                    return (hit, None) if hit.error is None else (hit, hit.error)
                self.misses += 1
            entry, err = build()
            if entry is None:
                entry = _Entry(None, None, err, ttl=60)       # remember failures briefly
            else:
                entry.expires = time.monotonic() + self.ttl
            with self._lock:
                entry.users = 1
                self._entries[key] = entry
                self._build_locks.pop(key, None)
                self._sweep_locked()
            return entry, entry.error

    def release(self, entry: Optional[_Entry]) -> None:
        if entry is None:
            return
        with self._lock:
            entry.users -= 1
            if entry.users <= 0 and (entry.doomed or self.size == 0):
                entry.destroy()


_gate = SlotGate(MAX_CONCURRENT, MAX_QUEUE)
_cache = CompileCache(CACHE_SIZE, CACHE_TTL)
_counters = {"runs": 0, "compile_errors": 0, "timeouts": 0, "busy_rejections": 0}
_counter_lock = threading.Lock()


def _count(name: str) -> None:
    with _counter_lock:
        _counters[name] += 1


def status() -> dict:
    return {
        "slots": _gate.slots,
        "running": _gate.running,
        "waiting": _gate.waiting,
        "max_queue": _gate.max_queue,
        "cache_entries": len(_cache),
        "cache_hits": _cache.hits,
        "cache_misses": _cache.misses,
        "isolated_uids": IS_ROOT,
        "nice": NICE_LEVEL,
        **_counters,
    }


# ------------------------------------------------------------
# Process plumbing
# ------------------------------------------------------------
def _preexec(max_cpu: int, limit_memory: bool, nproc: Optional[int], uid: int):
    def apply():
        os.setsid()
        if NICE_LEVEL:
            try:
                os.nice(NICE_LEVEL)          # lower priority than the web server
            except OSError:
                pass
        resource.setrlimit(resource.RLIMIT_CPU, (max_cpu, max_cpu + 1))
        resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_OUTPUT_BYTES * 4, MAX_OUTPUT_BYTES * 4))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
        if limit_memory:
            resource.setrlimit(resource.RLIMIT_AS, (MEMORY_LIMIT_BYTES, MEMORY_LIMIT_BYTES))
        if os.geteuid() == 0:
            # NPROC counts every process of the uid, so it is only safe to cap
            # once we are a different (per-slot) user.
            if nproc:
                resource.setrlimit(resource.RLIMIT_NPROC, (nproc, nproc))
            os.setgroups([])
            os.setgid(uid)
            os.setuid(uid)
    return apply


def _clean_env(workdir: str) -> Dict[str, str]:
    return {
        "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "HOME": workdir,
        "TMPDIR": workdir,
        "LANG": "C.UTF-8",
    }


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        try:
            proc.kill()
        except Exception:
            pass


def _reap_uid(uid: int) -> None:
    """Kill every process still owned by this slot's uid (e.g. a child that
    called setsid() to escape the process-group kill)."""
    if not IS_ROOT:
        return
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/status", "r") as f:
                for line in f:
                    if line.startswith("Uid:"):
                        if int(line.split()[1]) == uid:
                            os.kill(int(name), signal.SIGKILL)
                        break
        except (OSError, ValueError):
            continue


def _read_capped(path: str) -> str:
    try:
        with open(path, "rb") as f:
            return f.read(MAX_OUTPUT_BYTES).decode("utf-8", errors="replace")
    except OSError:
        return ""


# ------------------------------------------------------------
# Compile
# ------------------------------------------------------------
_PUBLIC_CLASS = re.compile(r"public\s+(?:final\s+|abstract\s+|strictfp\s+)*class\s+([A-Za-z_]\w*)")
_ANY_CLASS = re.compile(r"\bclass\s+([A-Za-z_]\w*)")
_MAIN_METHOD = re.compile(r"static\s+void\s+main\s*\(")
_PACKAGE = re.compile(r"^\s*package\s+[\w.]+\s*;", re.M)


def java_class_name(source: str) -> str:
    m = _PUBLIC_CLASS.search(source)
    if m:
        return m.group(1)
    classes = list(_ANY_CLASS.finditer(source))
    main = _MAIN_METHOD.search(source)
    if classes and main:
        before = [c for c in classes if c.start() < main.start()]
        if before:
            return before[-1].group(1)
    return classes[0].group(1) if classes else "Main"


def _build(language: str, source: str, uid: int) -> Tuple[Optional[_Entry], Optional[str]]:
    """Compile once. Returns (entry, None) or (None, compile_error)."""
    build_dir = tempfile.mkdtemp(prefix="b_", dir=_ROOT_DIR)
    _give_to(build_dir, uid)
    try:
        if language == "c":
            src_name, cmd = "main.c", ["gcc", "-O2", "-pipe", "-std=gnu17", "-w", "-o", "prog", "main.c", "-lm"]
        elif language == "cpp":
            src_name, cmd = "main.cpp", ["g++", "-O2", "-pipe", "-std=gnu++17", "-w", "-o", "prog", "main.cpp"]
        else:
            source = _PACKAGE.sub("", source, count=1)      # a `package x;` line would hide the class
            cls = java_class_name(source)
            src_name = f"{cls}.java"
            cmd = ["javac", "-encoding", "UTF-8", "-J-Xmx256m", "-J-XX:+UseSerialGC",
                   "-J-XX:-UsePerfData", "-nowarn", "-d", ".", src_name]

        src_path = os.path.join(build_dir, src_name)
        with open(src_path, "w", encoding="utf-8") as f:
            f.write(source)
        if IS_ROOT:
            os.chown(src_path, uid, uid)

        try:
            p = subprocess.run(
                cmd, cwd=build_dir, env=_clean_env(build_dir),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=COMPILE_TIMEOUT,
                preexec_fn=_preexec(COMPILE_TIMEOUT, limit_memory=False, nproc=None, uid=uid),
            )
        except subprocess.TimeoutExpired:
            _reap_uid(uid)
            return None, "Compilation timed out."
        _reap_uid(uid)

        if p.returncode != 0:
            msg = p.stdout.decode("utf-8", errors="replace").replace(build_dir + "/", "")
            return None, (msg[:2000] or "Compilation failed.")

        # Keep ONLY the artifacts, root-owned and read-only, in a separate dir.
        out_dir = tempfile.mkdtemp(prefix="c_", dir=_ROOT_DIR)
        if language == "java":
            for name in os.listdir(build_dir):
                if name.endswith(".class"):
                    shutil.copy2(os.path.join(build_dir, name), os.path.join(out_dir, name))
            run_cmd = ["java", JAVA_HEAP, "-Xss64m", "-XX:+UseSerialGC", "-XX:TieredStopAtLevel=1",
                       "-XX:-UsePerfData", "-Xshare:auto", "-cp", out_dir, cls]
        else:
            shutil.copy2(os.path.join(build_dir, "prog"), os.path.join(out_dir, "prog"))
            run_cmd = [os.path.join(out_dir, "prog")]
        for name in os.listdir(out_dir):
            path = os.path.join(out_dir, name)
            if IS_ROOT:
                os.chown(path, 0, 0)
            os.chmod(path, 0o755 if name == "prog" else 0o644)
        os.chmod(out_dir, 0o755)
        return _Entry(out_dir, run_cmd, None, CACHE_TTL), None
    finally:
        shutil.rmtree(build_dir, ignore_errors=True)    # also removes the source


# ------------------------------------------------------------
# Run
# ------------------------------------------------------------
_SIGNAL_HINTS = {
    "SIGSEGV": " (segmentation fault)",
    "SIGABRT": " (abort / uncaught exception / out of memory)",
    "SIGFPE": " (arithmetic error, e.g. division by zero)",
    "SIGXCPU": " (CPU time limit exceeded)",
    "SIGXFSZ": " (output too large)",
}


def _run_one(language: str, run_cmd: List[str], stdin: str, run_dir: str, uid: int, idx: int) -> dict:
    timeout = RUN_TIMEOUT[language]
    in_path = os.path.join(run_dir, f"in{idx}.txt")
    out_path = os.path.join(run_dir, f"out{idx}.txt")
    err_path = os.path.join(run_dir, f"err{idx}.txt")
    with open(in_path, "w", encoding="utf-8") as f:
        f.write(stdin or "")

    # JVM threads all count toward CPU time, so give Java more headroom;
    # the wall-clock timeout is what actually decides "time limit exceeded".
    cpu = timeout * 2 + 2 if language == "java" else timeout + 2
    nproc = 256 if language == "java" else 128

    started = time.monotonic()
    timed_out = False
    # Files are opened by us (root) and handed to the child as fds, so the
    # unprivileged program never needs permission on them.
    with open(in_path, "rb") as fin, open(out_path, "wb") as fout, open(err_path, "wb") as ferr:
        proc = subprocess.Popen(
            run_cmd, cwd=run_dir, env=_clean_env(run_dir),
            stdin=fin, stdout=fout, stderr=ferr,
            preexec_fn=_preexec(cpu, limit_memory=(language != "java"), nproc=nproc, uid=uid),
        )
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
        finally:
            _kill_group(proc)
            try:
                proc.wait(timeout=2)
            except Exception:
                pass
    elapsed_ms = int((time.monotonic() - started) * 1000)
    _reap_uid(uid)

    output = _read_capped(out_path)
    stderr = _read_capped(err_path)
    error: Optional[str] = None
    if not timed_out and proc.returncode != 0:
        rc = proc.returncode
        if rc < 0:
            try:
                reason = signal.Signals(-rc).name
            except ValueError:
                reason = f"signal {-rc}"
            error = f"Runtime error: terminated by {reason}{_SIGNAL_HINTS.get(reason, '')}."
        else:
            error = f"Runtime error: exited with code {rc}."
        if stderr.strip():
            error += "\n" + stderr.strip().replace(run_dir + "/", "")
        error = error[:2000]
    return {"output": output, "error": error, "timed_out": timed_out, "time_ms": elapsed_ms}


def _cache_key(language: str, source: str) -> str:
    return hashlib.sha256(f"{language}\0{source}".encode("utf-8", errors="replace")).hexdigest()


def run_cases(language: str, source: str, stdins: List[str]) -> dict:
    """Compile `source` once (or reuse the cached build) and run it against
    each stdin string.

    Returns {"compile_error": str|None,
             "results": [{output, error, timed_out, time_ms}, ...]}
    in the same order as `stdins`.

    Raises ExecutorBusy (no slot freed up in time), ExecutorUnavailable
    (not a POSIX host), FileNotFoundError (compiler not installed).
    """
    if language not in SERVER_LANGUAGES:
        raise ValueError(f"{language} is not a server-side language")
    if not IS_POSIX:
        raise ExecutorUnavailable(
            "Server-side compilation needs Linux/macOS. Run the backend in Docker or "
            "point CODE_EXEC_URLS at a compiler service."
        )

    try:
        slot = _gate.acquire(QUEUE_WAIT_SECONDS)
    except ExecutorBusy:
        _count("busy_rejections")
        raise
    uid = BASE_UID + slot
    entry = None
    run_dir = None
    try:
        entry, compile_error = _cache.acquire(
            _cache_key(language, source), lambda: _build(language, source, uid)
        )
        if compile_error:
            _count("compile_errors")
            return {"compile_error": compile_error, "results": []}

        run_dir = tempfile.mkdtemp(prefix="r_", dir=_ROOT_DIR)
        _give_to(run_dir, uid)
        results = [_run_one(language, entry.run_cmd, s, run_dir, uid, i) for i, s in enumerate(stdins)]
        _count("runs")
        if any(r["timed_out"] for r in results):
            _count("timeouts")
        return {"compile_error": None, "results": results}
    finally:
        _cache.release(entry)
        if run_dir:
            shutil.rmtree(run_dir, ignore_errors=True)
        _reap_uid(uid)
        _gate.release(slot)