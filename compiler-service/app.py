# ============================================================
# Intervyx Compiler Service  (standalone runner for C, C++, Java)
# File: compiler-service/app.py
#
# A tiny FastAPI wrapper around models/sandbox.py. Deploy it on its own
# host (no database, no API keys, nothing worth stealing) and point the
# main backend at it with CODE_EXEC_URLS / CODE_EXEC_KEY. To scale, run
# more copies and list all their URLs -- the backend load-balances and
# fails over between them.
#
#   POST /v1/execute   (X-Runner-Key header required)
#        {"language": "c|cpp|java", "source_code": "...", "stdins": ["...", ...]}
#     -> 200 {"compile_error": str|null, "results": [{output,error,timed_out,time_ms}]}
#     -> 503 + Retry-After   busy (queue full / wait timed out)
#   GET  /v1/status    (key required)  slots, queue, cache, toolchain
#   GET  /health       public liveness probe
#
# Run ONE uvicorn worker per container: the concurrency gate, the per-slot
# uid isolation and the compile cache live in process memory. Scale by
# adding containers, not --workers.
# ============================================================

import hmac
import os
import shutil
import sys
from typing import List, Literal

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StringConstraints
from typing_extensions import Annotated

try:
    import sandbox                      # Docker image: copied next to this file
except ImportError:                     # local dev from the repo checkout
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "intervyx-backend", "models"))
    import sandbox

API_KEY = os.getenv("RUNNER_API_KEY", "")
if not API_KEY:
    raise RuntimeError(
        "RUNNER_API_KEY is not set. Refusing to start an unauthenticated code-execution service. "
        "Generate one with:  python -c \"import secrets; print(secrets.token_hex(32))\""
    )

MAX_SOURCE_CHARS = int(os.getenv("RUNNER_MAX_SOURCE_CHARS", "50000"))
MAX_CASES = int(os.getenv("RUNNER_MAX_CASES", "50"))
MAX_STDIN_CHARS = int(os.getenv("RUNNER_MAX_STDIN_CHARS", "100000"))

app = FastAPI(title="Intervyx Compiler Service", docs_url=None, redoc_url=None, openapi_url=None)


class ExecuteRequest(BaseModel):
    language: Literal["c", "cpp", "java"]
    source_code: str = Field(..., min_length=1, max_length=MAX_SOURCE_CHARS)
    stdins: List[Annotated[str, StringConstraints(max_length=MAX_STDIN_CHARS)]] = Field(
        ..., min_length=1, max_length=MAX_CASES
    )


def require_key(x_runner_key: str = Header(default="")):
    if not hmac.compare_digest(x_runner_key.encode("utf-8"), API_KEY.encode("utf-8")):
        raise HTTPException(status_code=401, detail="Invalid runner key")


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/v1/status", dependencies=[Depends(require_key)])
def status():
    return {
        **sandbox.status(),
        "toolchain": {tool: bool(shutil.which(tool)) for tool in ("gcc", "g++", "javac", "java")},
    }


# A plain `def` runs in FastAPI's threadpool, so a slow compile never
# blocks the event loop; sandbox.run_cases enforces the real concurrency cap.
@app.post("/v1/execute", dependencies=[Depends(require_key)])
def execute(req: ExecuteRequest):
    try:
        return sandbox.run_cases(req.language, req.source_code, req.stdins)
    except sandbox.ExecutorBusy as busy:
        return JSONResponse(
            status_code=503,
            content={"detail": "busy", "retry_after": busy.retry_after},
            headers={"Retry-After": str(busy.retry_after)},
        )
    except FileNotFoundError:
        raise HTTPException(status_code=500, detail="Compiler toolchain missing on this runner")
    except sandbox.ExecutorUnavailable as exc:
        raise HTTPException(status_code=500, detail=str(exc))