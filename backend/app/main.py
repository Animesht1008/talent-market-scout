"""FastAPI layer. A single process-wide MemorySaver means paused runs live in memory:
they are lost on restart (documented limitation)."""
from pathlib import Path
import json
import threading
import time
import uuid
from typing import Any, Optional

import secrets

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from . import config, graph as G
from .ratelimit import RateLimits, client_ip, too_many

from .observability import setup_logging

setup_logging()
app = FastAPI(title="Talent Market Scout")
_graph = G.build_graph()
FRONTEND = Path(__file__).resolve().parents[2] / "frontend" / "index.html"


def require_access(x_access_code: str = Header(default="")):
    """If ACCESS_CODE is set, every /api call must send it in the X-Access-Code header."""
    if config.ACCESS_CODE and not secrets.compare_digest(x_access_code.encode(), config.ACCESS_CODE.encode()):
        raise HTTPException(401, "Access code required or incorrect")


limits = RateLimits()


def rate_limit(request: Request):
    """Runs BEFORE the access-code check, so guessing the code is throttled too."""
    ok, retry = limits.per_ip.allow(client_ip(request, limits.hops))
    if not ok:
        raise too_many(retry, "Too many requests from your address.")
    ok, retry = limits.glob.allow("*")
    if not ok:
        raise too_many(retry, "The service is receiving too many requests right now.")


GUARD = [Depends(rate_limit), Depends(require_access)]


def spend_budget():
    """Hard cap on NEW analyses per hour across all clients. It does not look at the caller, so it still holds if an IP is faked.
    Called after input validation (invalid requests are free) and not for resumes of an already-started run."""
    ok, retry = limits.hourly.allow("*")
    if not ok:
        raise too_many(retry, "This demo has reached its hourly limit of new analyses.")


def _busy():
    return HTTPException(429, "The server is already running the maximum number of analyses. Please retry in a minute.", headers={"Retry-After": "30"})


class RunRequest(BaseModel):
    role: str = Field(max_length=100)
    location: str = Field(max_length=100)
    seniority: Optional[str] = Field(None, max_length=60)
    work_mode: Optional[str] = Field(None, max_length=20)
    currency: Optional[str] = Field(None, max_length=10)
    expected_salary: Optional[str] = Field(None, max_length=40)     # e.g. "12 LPA", "120k", "1200000"
    review_plan: bool = False
    refresh: bool = False                      # bypass the disk cache for this run (costs more tokens)


class ResumeRequest(BaseModel):
    value: Any          # list of answers | {"plan": {...}} | {"approved": true}


def _safe(fn):
    try:
        return fn()
    except RuntimeError as e:      # e.g. jobs API credentials
        raise HTTPException(502, str(e))


@app.post("/api/runs", dependencies=GUARD)
def create_run(req: RunRequest):
    if not req.role.strip() or not req.location.strip():
        raise HTTPException(422, "role and location are required")
    spend_budget()
    tid = str(uuid.uuid4())
    return _tracked(tid, lambda: G.start(_graph, req.model_dump(), tid))


@app.post("/api/runs/{thread_id}/resume", dependencies=GUARD)
def resume_run(thread_id: str, req: ResumeRequest):
    cfg = {"configurable": {"thread_id": thread_id}}
    if not _graph.get_state(cfg).next:
        raise HTTPException(404, "No paused run for this thread_id (it may have finished or the server restarted)")
    return _tracked(thread_id, lambda: G.resume(_graph, thread_id, req.value))


# ---- thread lifecycle: finished runs are dropped from memory at once; abandoned paused runs after PAUSED_RUN_TTL_MINUTES
_paused: dict[str, float] = {}
_paused_lock = threading.Lock()


def _purge_stale():
    cutoff = time.monotonic() - config.PAUSED_RUN_TTL_MINUTES * 60
    with _paused_lock:
        stale = [t for t, ts in _paused.items() if ts < cutoff]
        for t in stale:
            _paused.pop(t, None)
    for t in stale:
        G.forget(_graph, t)


def _after(status, thread_id):
    if status == "needs_input":
        with _paused_lock:
            _paused[thread_id] = time.monotonic()
    else:                                                    # completed / failed / error: nothing left to resume
        with _paused_lock:
            _paused.pop(thread_id, None)
        G.forget(_graph, thread_id)


def _tracked(thread_id, fn):
    _purge_stale()
    try:
        result = _run_slot(lambda: _safe(fn))
    except BaseException:
        _after("error", thread_id)
        raise
    _after(result.get("status"), thread_id)
    return result


def _run_slot(fn):
    if not limits.gate.acquire():
        raise _busy()
    try:
        return fn()
    finally:
        limits.gate.release()


def _ndjson(gen, thread_id):
    """Stream NDJSON; the run slot is taken BEFORE streaming starts (so we can still answer 429) and always released."""
    _purge_stale()
    if not limits.gate.acquire():
        raise _busy()

    def body():
        last = "error"
        try:
            for x in gen:
                last = x.get("status") if x.get("type") == "result" else ("error" if x.get("type") == "error" else last)
                yield json.dumps(x, default=str) + "\n"
        finally:
            limits.gate.release()
            _after(last if last in ("needs_input", "completed", "failed") else "error", thread_id)
    return StreamingResponse(body(), media_type="application/x-ndjson")


@app.post("/api/runs/stream", dependencies=GUARD)
def create_run_stream(req: RunRequest):
    if not req.role.strip() or not req.location.strip():
        raise HTTPException(422, "role and location are required")
    spend_budget()
    tid = str(uuid.uuid4())
    return _ndjson(G.stream_step(_graph, tid, req.model_dump()), tid)


@app.post("/api/runs/{thread_id}/resume/stream", dependencies=GUARD)
def resume_run_stream(thread_id: str, req: ResumeRequest):
    if not _graph.get_state({"configurable": {"thread_id": thread_id}}).next:
        raise HTTPException(404, "No paused run for this thread_id (it may have finished or the server restarted)")
    return _ndjson(G.stream_step(_graph, thread_id, G.Command(resume=req.value)), thread_id)


@app.get("/api/auth/status")
def auth_status():
    return {"required": bool(config.ACCESS_CODE)}


@app.post("/api/auth/check", dependencies=GUARD)
def auth_check():
    return {"ok": True}


def sample_limit(request: Request):
    ok, retry = limits.sample.allow(client_ip(request, limits.hops))
    if not ok:
        raise too_many(retry, "Too many sample requests.")


@app.get("/api/sample", dependencies=[Depends(sample_limit), Depends(require_access)])
def sample_report(role: str = "", location: str = "", seniority: str = ""):
    """Role-specific SAMPLE report: synthetic postings run through the real deterministic pipeline.
    Costs no Adzuna calls and no LLM tokens, so it has its own generous limit and does not spend the analysis budget."""
    from .sample import build_sample
    return build_sample(role, location, seniority.strip() or None)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/")
def index():
    return FileResponse(FRONTEND)
