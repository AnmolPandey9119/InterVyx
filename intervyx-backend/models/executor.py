# ============================================================
# Server-side code executor (C, C++, Java)
# File: models/executor.py
#
# Python and JavaScript run in the candidate's browser (js/code-runner.js).
# C, C++ and Java have no practical in-browser runtime, so they are
# compiled and run HERE, on the backend, with the compilers installed in
# the Docker image (see /Dockerfile.backend). No paid API, no daily quota.
#
# Because the server runs the code itself, these languages are graded
# without trusting the browser at all (stronger than the client-side
# trust model used for Python/JS).
#
# Sandboxing (defence in depth -- see the README note on limits):
#   * per-run temp directory, deleted afterwards
#   * scrubbed environment (no SECRET_KEY / DATABASE_URL / API keys)
#   * drops to the unprivileged `nobody` user when the server runs as root
#   * rlimits: CPU time, address space (C/C++), file size, processes
#   * wall-clock timeout, whole process group killed
#   * stdout/stderr captured to size-capped files
#   * at most MAX_CONCURRENT executions at once (free instances are small)
#
# This is NOT a perfect jail (no network namespace / seccomp). For a
# public, high-traffic deployment put this behind nsjail/isolate, or
# move it to a separate service with no secrets. See README section.
# ============================================================

import os
import re
import resource
import shutil
import signal
import subprocess
import tempfile
import threading
from typing import Dict, List, Optional

MAX_CONCURRENT = int(os.getenv("CODE_EXEC_MAX_CONCURRENT", "2"))
QUEUE_WAIT_SECONDS = 25
COMPILE_TIMEOUT = 25            # seconds
RUN_TIMEOUT = {"c": 3, "cpp": 3, "java": 6}   # per test case; JVM start-up is slow
MAX_OUTPUT_BYTES = 64 * 1024
MEMORY_LIMIT_BYTES = 512 * 1024 * 1024        # C/C++ address-space cap
JAVA_HEAP = "-Xmx256m"
NOBODY_UID = 65534
NOBODY_GID = 65534

SERVER_LANGUAGES = {"c", "cpp", "java"}

_slots = threading.BoundedSemaphore(MAX_CONCURRENT)


class ExecutorBusy(Exception):
    """All execution slots are taken and none freed up in time."""


def _preexec(max_cpu: int, limit_memory: bool, limit_procs: bool):
    def apply():
        os.setsid()
        resource.setrlimit(resource.RLIMIT_CPU, (max_cpu, max_cpu + 1))
        resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_OUTPUT_BYTES * 4, MAX_OUTPUT_BYTES * 4))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
        if limit_memory:
            resource.setrlimit(resource.RLIMIT_AS, (MEMORY_LIMIT_BYTES, MEMORY_LIMIT_BYTES))
        if os.geteuid() == 0:
            # Only safe to cap NPROC once we're a *different* user, since the
            # limit counts every process owned by that uid.
            if limit_procs:
                resource.setrlimit(resource.RLIMIT_NPROC, (128, 128))
            os.setgroups([])
            os.setgid(NOBODY_GID)
            os.setuid(NOBODY_UID)
    return apply


def _clean_env(workdir: str) -> Dict[str, str]:
    return {
        "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "HOME": workdir,
        "TMPDIR": workdir,
        "LANG": "C.UTF-8",
    }


def _kill_group(proc: subprocess.Popen):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        try:
            proc.kill()
        except Exception:
            pass


def _read_capped(path: str) -> str:
    try:
        with open(path, "rb") as f:
            return f.read(MAX_OUTPUT_BYTES).decode("utf-8", errors="replace")
    except OSError:
        return ""


def _java_class_name(source: str) -> str:
    m = re.search(r"public\s+(?:final\s+|abstract\s+)*class\s+([A-Za-z_]\w*)", source)
    if m:
        return m.group(1)
    m = re.search(r"\bclass\s+([A-Za-z_]\w*)", source)
    return m.group(1) if m else "Main"


def _compile(language: str, source: str, workdir: str):
    """Returns (command_to_run | None, compile_error | None)."""
    if language == "c":
        src = os.path.join(workdir, "main.c")
        cmd = ["gcc", "-O2", "-std=gnu17", "-w", "-o", "prog", "main.c", "-lm"]
        run_cmd = [os.path.join(workdir, "prog")]
    elif language == "cpp":
        src = os.path.join(workdir, "main.cpp")
        cmd = ["g++", "-O2", "-std=gnu++17", "-w", "-o", "prog", "main.cpp"]
        run_cmd = [os.path.join(workdir, "prog")]
    else:  # java
        cls = _java_class_name(source)
        src = os.path.join(workdir, f"{cls}.java")
        cmd = ["javac", "-J-Xmx256m", "-J-XX:+UseSerialGC", "-nowarn", f"{cls}.java"]
        run_cmd = ["java", JAVA_HEAP, "-Xss64m", "-XX:+UseSerialGC",
                   "-XX:TieredStopAtLevel=1", "-Xshare:auto", "-cp", workdir, cls]

    with open(src, "w", encoding="utf-8") as f:
        f.write(source)
    # nobody must be able to read the sources and write build outputs
    os.chmod(workdir, 0o777)
    os.chmod(src, 0o644)

    try:
        p = subprocess.run(
            cmd, cwd=workdir, env=_clean_env(workdir),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            timeout=COMPILE_TIMEOUT,
            preexec_fn=_preexec(COMPILE_TIMEOUT, limit_memory=False, limit_procs=False),
        )
    except subprocess.TimeoutExpired:
        return None, "Compilation timed out."
    if p.returncode != 0:
        msg = p.stdout.decode("utf-8", errors="replace")
        # Don't leak server paths to the candidate
        msg = msg.replace(workdir + "/", "")
        return None, msg[:2000] or "Compilation failed."
    return run_cmd, None


def _run_one(language: str, run_cmd: List[str], stdin: str, workdir: str, idx: int) -> dict:
    timeout = RUN_TIMEOUT[language]
    in_path = os.path.join(workdir, f"in{idx}.txt")
    out_path = os.path.join(workdir, f"out{idx}.txt")
    err_path = os.path.join(workdir, f"err{idx}.txt")
    with open(in_path, "w", encoding="utf-8") as f:
        f.write(stdin or "")
    os.chmod(in_path, 0o644)
    # Output files must be writable by the (possibly unprivileged) child.
    for p in (out_path, err_path):
        open(p, "w").close()
        os.chmod(p, 0o666)

    with open(in_path, "rb") as fin, open(out_path, "wb") as fout, open(err_path, "wb") as ferr:
        proc = subprocess.Popen(
            run_cmd, cwd=workdir, env=_clean_env(workdir),
            stdin=fin, stdout=fout, stderr=ferr,
            preexec_fn=_preexec(timeout + 2, limit_memory=(language != "java"), limit_procs=True),
        )
        try:
            proc.wait(timeout=timeout)
            timed_out = False
        except subprocess.TimeoutExpired:
            timed_out = True
        finally:
            _kill_group(proc)   # also reaps any children the program spawned
            try:
                proc.wait(timeout=2)
            except Exception:
                pass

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
            hint = {
                "SIGSEGV": " (segmentation fault)",
                "SIGABRT": " (abort / uncaught exception / out of memory)",
                "SIGFPE": " (arithmetic error, e.g. division by zero)",
                "SIGXCPU": " (CPU time limit exceeded)",
                "SIGXFSZ": " (output too large)",
            }.get(reason, "")
            error = f"Runtime error: terminated by {reason}{hint}."
        else:
            error = f"Runtime error: exited with code {rc}."
        if stderr.strip():
            error += "\n" + stderr.strip().replace(workdir + "/", "")
        error = error[:2000]
    return {"output": output, "error": error, "timed_out": timed_out}


def run_cases(language: str, source: str, stdins: List[str]) -> dict:
    """Compile `source` once, run it against each stdin string.

    Returns {"compile_error": str|None, "results": [{output, error, timed_out}, ...]}
    (results are in the same order as `stdins`).
    Raises ExecutorBusy if no slot frees up, FileNotFoundError if the
    compiler isn't installed on this host.
    """
    if language not in SERVER_LANGUAGES:
        raise ValueError(f"{language} is not a server-side language")

    if not _slots.acquire(timeout=QUEUE_WAIT_SECONDS):
        raise ExecutorBusy()
    workdir = tempfile.mkdtemp(prefix="hvrun_")
    try:
        run_cmd, compile_error = _compile(language, source, workdir)
        if compile_error:
            return {"compile_error": compile_error, "results": []}
        results = [_run_one(language, run_cmd, s, workdir, i) for i, s in enumerate(stdins)]
        return {"compile_error": None, "results": results}
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
        _slots.release()