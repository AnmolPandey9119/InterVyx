# Intervyx Compiler Service

Compiles and runs **C, C++ and Java** for the coding round on a machine of its own, so a burst of candidates can't slow down the main backend. Python and JavaScript still run in the candidate's browser.

```
browser ──► intervyx-backend ──(HTTPS, X-Runner-Key)──► compiler service(s)
            grades answers,                              compile + run only,
            holds the answer key                         holds no secrets
```

The grading logic and the answer key never leave the backend; this service only receives source code + stdin and returns raw output.

## Two ways to run code (same app, one env var)

| | `local` (default) | `remote` |
|---|---|---|
| Where | inside the web backend | this service, on other machine(s) |
| Setup | none | deploy + 2 env vars |
| Capacity | `CODE_EXEC_MAX_CONCURRENT` (2) on the web server's CPU | per-runner slots × number of runners |
| When | development, few candidates | several candidates at the same time |

Switch by setting on **intervyx-backend**:

```
CODE_EXEC_URLS=https://runner-1.example.com,https://runner-2.example.com
CODE_EXEC_KEY=<same value as RUNNER_API_KEY>
CODE_EXEC_FALLBACK_LOCAL=false      # true: run locally if every runner is down
```

Remove `CODE_EXEC_URLS` (or set `CODE_EXEC_BACKEND=local`) to go back. No frontend change either way. Once remote works, build the backend image with `--build-arg INSTALL_COMPILERS=0` to drop ~400 MB of compilers.

## Deploy

```bash
# build context = repo root
docker build -f compiler-service/Dockerfile -t intervyx-runner .
docker run -p 8080:8080 -e RUNNER_API_KEY=$(python -c "import secrets;print(secrets.token_hex(32))") intervyx-runner
```

The service **refuses to start without `RUNNER_API_KEY`**. On Render, uncomment the `intervyx-runner` block in `render.yaml`.

| Variable | Default | Meaning |
|---|---|---|
| `RUNNER_API_KEY` | – (required) | shared secret, sent as `X-Runner-Key` |
| `CODE_EXEC_MAX_CONCURRENT` | 2 | programs compiled/run at once. Roughly = CPU cores |
| `CODE_EXEC_MAX_QUEUE` | 20 | requests allowed to wait for a slot; more are answered `503 busy` immediately |
| `CODE_EXEC_QUEUE_WAIT` | 25 | seconds a queued request waits before `503` |
| `CODE_EXEC_CACHE_SIZE` / `_TTL` | 32 / 600 | compiled-program cache (entries / seconds); `0` disables |

## Scaling

* **Vertical:** bigger instance + raise `CODE_EXEC_MAX_CONCURRENT` to about the core count.
* **Horizontal:** run more containers and list every URL in `CODE_EXEC_URLS`. The backend round-robins, skips a node for 15 s after a failure, and tries up to 3 nodes per request. Keep **one uvicorn worker per container** (slots, uid isolation and cache are per process).
* **Rough sizing:** a Java submission with a few cases costs ≈2 s of one core (C/C++ ≈1 s). One core therefore clears roughly 30 Java submissions a minute; a 4-core runner ≈ 100+. Measure on your own instance.
* The frontend retries "busy" automatically (5×, honouring `Retry-After`), so a short spike shows candidates a "queued" message rather than an error.

## API

```
POST /v1/execute   X-Runner-Key: …
  {"language":"c|cpp|java","source_code":"…","stdins":["…","…"]}
→ 200 {"compile_error":null|"…","results":[{"output","error","timed_out","time_ms"}]}
→ 503 + Retry-After   busy        → 401 bad key        → 422 invalid input
GET /v1/status     (key)  slots / queue / cache / toolchain      GET /health  liveness
```

## Security model (read this)

Each concurrency slot runs candidate code as its **own unprivileged uid** in a private `0700` scratch dir, with a scrubbed environment, CPU / memory / file-size / process / output limits, a wall-clock kill, and a sweep that kills leftover processes after each run. Compiled artifacts are cached; source code is not.

It is **not a full jail**: there is no network namespace or seccomp filter, so candidate code could open outbound connections. That is why the service should live on a host with **no secrets and no database access** (its image contains none). If you later need stronger isolation, put `nsjail`/`isolate`/gVisor around `sandbox._run_one` – nothing else has to change.

## Tests

```bash
pip install pytest "httpx<0.28" && pytest -v compiler-service/tests intervyx-backend/tests
```
Needs `gcc`, `g++`, a JDK. Isolation tests run only as root (as in Docker).