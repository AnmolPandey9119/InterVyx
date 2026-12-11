"""
Tests for the compiler stack: sandbox core, executor backends, HTTP service.

    cd compiler-service && pip install pytest httpx && pytest -v tests

Needs gcc, g++ and a JDK (javac) on PATH. The isolation tests only run as
root (as in the Docker image); everything else runs anywhere on Linux/macOS.
"""
import importlib
import os
import socket
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.abspath(os.path.join(HERE, "..", "..", "intervyx-backend"))
SERVICE = os.path.abspath(os.path.join(HERE, ".."))
for p in (BACKEND, SERVICE):
    if p not in sys.path:
        sys.path.insert(0, p)

os.environ.setdefault("CODE_EXEC_MAX_CONCURRENT", "2")
os.environ.setdefault("CODE_EXEC_MAX_QUEUE", "50")
os.environ["RUNNER_API_KEY"] = "test-key"

from models import sandbox  # noqa: E402

IS_ROOT = sandbox.IS_ROOT

C_ADD = r"""
#include <stdio.h>
int main(){ int a,b; scanf("%d %d",&a,&b); printf("%d\n",a+b); return 0; }
"""
CPP_ADD = r"""
#include <bits/stdc++.h>
using namespace std;
int main(){ long long a,b; cin>>a>>b; cout<<a+b<<endl; }
"""
JAVA_ADD = r"""
import java.util.*;
public class Main {
    public static void main(String[] args){
        Scanner sc = new Scanner(System.in);
        int a = sc.nextInt(), b = sc.nextInt();
        System.out.println(a + b);
    }
}
"""
SOURCES = {"c": C_ADD, "cpp": CPP_ADD, "java": JAVA_ADD}


def outputs(res):
    return [r["output"].strip() for r in res["results"]]


# ---------------------------------------------------------------- basics
@pytest.mark.parametrize("lang", ["c", "cpp", "java"])
def test_runs_all_cases_in_order(lang):
    res = sandbox.run_cases(lang, SOURCES[lang], ["1 2", "10 20", "-5 5"])
    assert res["compile_error"] is None
    assert outputs(res) == ["3", "30", "0"]
    assert all(r["error"] is None and not r["timed_out"] for r in res["results"])


@pytest.mark.parametrize("lang", ["c", "cpp", "java"])
def test_compile_error_is_reported_without_server_paths(lang):
    res = sandbox.run_cases(lang, "this is not valid code {{{", ["1 2"])
    assert res["compile_error"]
    assert res["results"] == []
    assert "intervyx-sbx" not in res["compile_error"]


def test_java_non_main_class_name_and_package_line():
    src = "package demo.x;\nimport java.util.*;\npublic class Solution { public static void main(String[] a){ System.out.println(\"ok\"); } }"
    assert outputs(sandbox.run_cases("java", src, [""])) == ["ok"]
    src2 = "class Helper { static int f(){return 7;} }\nclass Runner { public static void main(String[] a){ System.out.println(Helper.f()); } }"
    assert outputs(sandbox.run_cases("java", src2, [""])) == ["7"]


@pytest.mark.parametrize("lang,src", [
    ("c", "#include <stdio.h>\nint main(){ for(;;); }"),
    ("cpp", "int main(){ while(true){} }"),
    ("java", "public class Main { public static void main(String[] a){ while(true){} } }"),
])
def test_infinite_loop_times_out(lang, src):
    res = sandbox.run_cases(lang, src, [""])
    assert res["results"][0]["timed_out"] is True


def test_runtime_errors_have_useful_messages():
    c = sandbox.run_cases("c", "int main(){ int *p=0; *p=1; return 0; }", [""])
    assert "SIGSEGV" in c["results"][0]["error"]
    j = sandbox.run_cases("java", "public class Main { public static void main(String[] a){ throw new RuntimeException(\"boom\"); } }", [""])
    assert "boom" in j["results"][0]["error"]
    nz = sandbox.run_cases("cpp", "int main(){ return 3; }", [""])
    assert "code 3" in nz["results"][0]["error"]


def test_one_failing_case_does_not_poison_the_others():
    src = "#include <stdio.h>\nint main(){ volatile int n; scanf(\"%d\",(int*)&n); printf(\"%d\\n\", 10/n); return 0; }"
    res = sandbox.run_cases("c", src, ["5", "0", "2"])
    assert [r["error"] is None for r in res["results"]] == [True, False, True]


def test_huge_output_is_capped():
    src = "#include <stdio.h>\nint main(){ for(int i=0;i<5000000;i++) puts(\"xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx\"); }"
    res = sandbox.run_cases("c", src, [""])
    assert len(res["results"][0]["output"]) <= sandbox.MAX_OUTPUT_BYTES
    assert res["results"][0]["error"]          # killed by the file-size limit


def test_memory_hog_is_stopped():
    src = "#include <stdlib.h>\n#include <string.h>\nint main(){ for(;;){ char*p=malloc(1<<28); if(!p) return 1; memset(p,1,1<<28);} }"
    res = sandbox.run_cases("c", src, [""])
    r = res["results"][0]
    assert r["error"] or r["timed_out"]


def test_environment_is_scrubbed():
    os.environ["SECRET_KEY"] = "super-secret-value"
    try:
        src = "#include <stdio.h>\n#include <stdlib.h>\nint main(){ char*s=getenv(\"SECRET_KEY\"); printf(\"%s\", s?s:\"none\"); }"
        assert outputs(sandbox.run_cases("c", src, [""])) == ["none"]
    finally:
        del os.environ["SECRET_KEY"]


# ---------------------------------------------------------------- isolation
@pytest.mark.skipif(not IS_ROOT, reason="uid isolation needs root (as in Docker)")
def test_programs_run_as_unprivileged_per_slot_uid():
    src = "#include <stdio.h>\n#include <unistd.h>\nint main(){ printf(\"%d\", (int)getuid()); }"
    uid = int(outputs(sandbox.run_cases("c", src, [""]))[0])
    assert sandbox.BASE_UID <= uid < sandbox.BASE_UID + sandbox.MAX_CONCURRENT


@pytest.mark.skipif(not IS_ROOT, reason="uid isolation needs root (as in Docker)")
def test_program_cannot_read_app_files_or_other_runs():
    secret = "/tmp/intervyx_test_secret.txt"
    with open(secret, "w") as f:
        f.write("answers")
    os.chmod(secret, 0o600)           # root-only, like a locked-down /app
    try:
        src = ('#include <stdio.h>\nint main(){ FILE*f=fopen("%s","r"); puts(f?"READ":"DENIED"); '
               'FILE*g=fopen("/proc/1/environ","r"); puts(g?"READ":"DENIED"); }' % secret)
        assert outputs(sandbox.run_cases("c", src, [""]))[0].split() == ["DENIED", "DENIED"]
    finally:
        os.remove(secret)


@pytest.mark.skipif(not IS_ROOT, reason="uid isolation needs root (as in Docker)")
def test_escaped_background_process_is_killed():
    src = r"""
#include <unistd.h>
#include <stdio.h>
int main(){
    if (fork() == 0) { setsid(); sleep(300); return 0; }   /* escapes the process group */
    puts("parent done");
    return 0;
}"""
    sandbox.run_cases("c", src, [""])
    time.sleep(0.3)
    leftovers = []
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            fields = dict(line.split(":", 1) for line in open(f"/proc/{name}/status").read().splitlines() if ":" in line)
        except OSError:
            continue
        uid = int(fields["Uid"].split()[0])
        alive = not fields["State"].strip().startswith("Z")        # a killed-but-unreaped zombie is fine
        if alive and sandbox.BASE_UID <= uid < sandbox.BASE_UID + sandbox.MAX_CONCURRENT:
            leftovers.append(name)
    assert leftovers == []


@pytest.mark.skipif(not IS_ROOT, reason="uid isolation needs root (as in Docker)")
def test_fork_bomb_is_contained():
    src = "#include <unistd.h>\nint main(){ for(;;) fork(); }"
    res = sandbox.run_cases("c", src, [""])
    r = res["results"][0]
    assert r["timed_out"] or r["error"] is not None or r["output"] == ""
    # the host and the next candidate must be unaffected
    assert outputs(sandbox.run_cases("c", C_ADD, ["2 2"])) == ["4"]


# ---------------------------------------------------------------- scratch cleanup
def test_no_scratch_directories_leak():
    sandbox.run_cases("cpp", CPP_ADD.replace("a+b", "a+b+0"), ["1 1"])
    names = os.listdir(sandbox._ROOT_DIR)
    assert not [n for n in names if n.startswith(("b_", "r_"))]


# ---------------------------------------------------------------- cache
def test_identical_source_is_compiled_once():
    src = JAVA_ADD.replace("a + b", "a + b + 0")      # unique source for this test
    before = (sandbox._cache.hits, sandbox._cache.misses)
    sandbox.run_cases("java", src, ["1 1"])
    sandbox.run_cases("java", src, ["2 2"])
    sandbox.run_cases("java", src, ["3 3"])
    assert sandbox._cache.misses - before[1] == 1
    assert sandbox._cache.hits - before[0] == 2


def test_cache_key_includes_language_and_source():
    a = sandbox.run_cases("c", C_ADD, ["1 1"])
    b = sandbox.run_cases("c", C_ADD.replace("a+b", "a*b"), ["3 3"])
    assert outputs(a) == ["2"] and outputs(b) == ["9"]


def test_cached_compile_error_is_returned_again():
    bad = "int main( {"
    r1 = sandbox.run_cases("c", bad, [""])
    r2 = sandbox.run_cases("c", bad, [""])
    assert r1["compile_error"] and r1["compile_error"] == r2["compile_error"]


def test_concurrent_identical_submissions_compile_once():
    src = CPP_ADD.replace("a+b", "a+b+1000")
    misses = sandbox._cache.misses
    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(lambda i: sandbox.run_cases("cpp", src, ["1 1"]), range(6)))
    assert all(outputs(r) == ["1002"] for r in results)
    assert sandbox._cache.misses - misses == 1


def test_cache_eviction_removes_directories():
    cache = sandbox.CompileCache(size=2, ttl=600)
    made = []

    def make(i):
        def build():
            d = os.path.join(sandbox._ROOT_DIR, f"c_test{i}")
            os.makedirs(d, exist_ok=True)
            made.append(d)
            return sandbox._Entry(d, ["x"], None, 600), None
        return build

    held = []
    for i in range(4):
        e, _ = cache.acquire(f"k{i}", make(i))
        held.append(e)
        if i != 0:                      # keep k0 in use -> must survive eviction until released
            cache.release(e)
    assert os.path.isdir(made[0])        # in use
    assert not os.path.isdir(made[1])    # evicted and unused
    cache.release(held[0])
    assert not os.path.isdir(made[0])    # doomed entry cleaned on last release


# ---------------------------------------------------------------- admission control
def test_concurrency_never_exceeds_slots():
    src = "#include <unistd.h>\nint main(){ usleep(300000); return 0; }"
    peak = {"v": 0}
    stop = threading.Event()

    def watch():
        while not stop.is_set():
            peak["v"] = max(peak["v"], sandbox._gate.running)
            time.sleep(0.01)

    t = threading.Thread(target=watch)
    t.start()
    try:
        with ThreadPoolExecutor(8) as pool:
            results = list(pool.map(lambda i: sandbox.run_cases("c", src, [""]), range(8)))
    finally:
        stop.set()
        t.join()
    assert all(r["results"][0]["error"] is None for r in results)
    assert peak["v"] <= sandbox.MAX_CONCURRENT


def test_full_queue_fails_fast_with_busy():
    gate = sandbox.SlotGate(slots=1, max_queue=1)
    slot = gate.acquire(1)
    waiter_started = threading.Event()
    result = {}

    def waiter():
        waiter_started.set()
        try:
            result["slot"] = gate.acquire(5)
        except sandbox.ExecutorBusy:
            result["busy"] = True

    t = threading.Thread(target=waiter)
    t.start()
    waiter_started.wait()
    time.sleep(0.2)                                   # waiter is now queued
    started = time.monotonic()
    with pytest.raises(sandbox.ExecutorBusy) as exc:
        gate.acquire(5)                               # queue (size 1) is full -> immediate
    assert time.monotonic() - started < 0.5
    assert exc.value.retry_after >= 2
    gate.release(slot)
    t.join()
    assert "slot" in result


def test_wait_timeout_raises_busy():
    gate = sandbox.SlotGate(slots=1, max_queue=5)
    gate.acquire(1)
    started = time.monotonic()
    with pytest.raises(sandbox.ExecutorBusy):
        gate.acquire(0.3)
    assert 0.25 < time.monotonic() - started < 1.5


# ---------------------------------------------------------------- HTTP service + remote backend
def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def runner_url():
    import uvicorn
    import app as service_app
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(service_app.app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=5)


def test_service_rejects_missing_or_wrong_key(runner_url):
    import httpx
    body = {"language": "c", "source_code": C_ADD, "stdins": ["1 2"]}
    assert httpx.post(f"{runner_url}/v1/execute", json=body).status_code == 401
    assert httpx.post(f"{runner_url}/v1/execute", json=body, headers={"X-Runner-Key": "nope"}).status_code == 401
    assert httpx.get(f"{runner_url}/v1/status").status_code == 401
    assert httpx.get(f"{runner_url}/health").status_code == 200


def test_service_validates_input(runner_url):
    import httpx
    h = {"X-Runner-Key": "test-key"}
    assert httpx.post(f"{runner_url}/v1/execute", headers=h, json={"language": "ruby", "source_code": "x", "stdins": ["a"]}).status_code == 422
    assert httpx.post(f"{runner_url}/v1/execute", headers=h, json={"language": "c", "source_code": "", "stdins": ["a"]}).status_code == 422
    assert httpx.post(f"{runner_url}/v1/execute", headers=h, json={"language": "c", "source_code": "x", "stdins": []}).status_code == 422
    assert httpx.post(f"{runner_url}/v1/execute", headers=h, json={"language": "c", "source_code": "x", "stdins": ["a"] * 500}).status_code == 422


def test_service_status_reports_toolchain(runner_url):
    import httpx
    data = httpx.get(f"{runner_url}/v1/status", headers={"X-Runner-Key": "test-key"}).json()
    assert data["toolchain"] == {"gcc": True, "g++": True, "javac": True, "java": True}
    assert data["slots"] == sandbox.MAX_CONCURRENT


def _fresh_executor(monkeypatch, **env):
    for k in ("CODE_EXEC_BACKEND", "CODE_EXEC_URLS", "CODE_EXEC_KEY", "CODE_EXEC_FALLBACK_LOCAL"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    import models.executor as ex
    return importlib.reload(ex)


def test_executor_defaults_to_local(monkeypatch):
    ex = _fresh_executor(monkeypatch)
    assert ex.status()["mode"] == "local"
    assert outputs(ex.run_cases("c", C_ADD, ["4 5"])) == ["9"]


@pytest.mark.parametrize("lang", ["c", "cpp", "java"])
def test_remote_backend_end_to_end(monkeypatch, runner_url, lang):
    ex = _fresh_executor(monkeypatch, CODE_EXEC_URLS=runner_url, CODE_EXEC_KEY="test-key")
    assert ex.status()["mode"] == "remote"
    res = ex.run_cases(lang, SOURCES[lang], ["7 8", "1 1"])
    assert res["compile_error"] is None and outputs(res) == ["15", "2"]


def test_remote_backend_returns_compile_errors(monkeypatch, runner_url):
    ex = _fresh_executor(monkeypatch, CODE_EXEC_URLS=runner_url, CODE_EXEC_KEY="test-key")
    res = ex.run_cases("c", "int main( {", ["1"])
    assert res["compile_error"] and res["results"] == []


def test_remote_backend_fails_over_to_a_healthy_node(monkeypatch, runner_url):
    dead = f"http://127.0.0.1:{_free_port()}"
    ex = _fresh_executor(monkeypatch, CODE_EXEC_URLS=f"{dead},{runner_url}", CODE_EXEC_KEY="test-key")
    for _ in range(4):                                # round-robin hits the dead node first at least once
        assert outputs(ex.run_cases("c", C_ADD, ["1 2"])) == ["3"]
    assert ex.status()["nodes_healthy"] == 1


def test_remote_backend_all_down_is_unavailable_or_local_fallback(monkeypatch):
    dead = f"http://127.0.0.1:{_free_port()}"
    ex = _fresh_executor(monkeypatch, CODE_EXEC_URLS=dead, CODE_EXEC_KEY="k")
    with pytest.raises(ex.ExecutorUnavailable):
        ex.run_cases("c", C_ADD, ["1 2"])
    ex = _fresh_executor(monkeypatch, CODE_EXEC_URLS=dead, CODE_EXEC_KEY="k", CODE_EXEC_FALLBACK_LOCAL="true")
    assert outputs(ex.run_cases("c", C_ADD, ["1 2"])) == ["3"]


def test_remote_backend_wrong_key_is_unavailable(monkeypatch, runner_url):
    ex = _fresh_executor(monkeypatch, CODE_EXEC_URLS=runner_url, CODE_EXEC_KEY="wrong")
    with pytest.raises(ex.ExecutorUnavailable):
        ex.run_cases("c", C_ADD, ["1 2"])


def test_remote_busy_maps_to_executor_busy(monkeypatch):
    """A runner answering 503 + Retry-After must surface as ExecutorBusy."""
    import uvicorn
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse
    stub = FastAPI()

    @stub.post("/v1/execute")
    def busy():
        return JSONResponse(status_code=503, content={"detail": "busy"}, headers={"Retry-After": "7"})

    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(stub, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    while not server.started:
        time.sleep(0.05)
    try:
        ex = _fresh_executor(monkeypatch, CODE_EXEC_URLS=f"http://127.0.0.1:{port}", CODE_EXEC_KEY="k")
        with pytest.raises(ex.ExecutorBusy) as exc:
            ex.run_cases("c", C_ADD, ["1 2"])
        assert exc.value.retry_after == 7
    finally:
        server.should_exit = True
        t.join(timeout=5)


def test_backend_config_errors_are_loud(monkeypatch):
    with pytest.raises(RuntimeError):
        _fresh_executor(monkeypatch, CODE_EXEC_URLS="http://x")                  # key missing
    with pytest.raises(RuntimeError):
        _fresh_executor(monkeypatch, CODE_EXEC_BACKEND="remote")                 # urls missing
    _fresh_executor(monkeypatch)                                                  # leave module in default state