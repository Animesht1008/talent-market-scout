"""Application-level abuse protection (works on any host, including Render where NGINX is not in the path).
Per-client sliding window + a global window + a cap on simultaneous runs. In-memory, so per process (we run one worker)."""
import threading
import time
from collections import deque
from fastapi import HTTPException, Request

from . import config


class SlidingWindow:
    def __init__(self, limit: int, window_s: float = 60.0, clock=time.monotonic):
        self.limit, self.window, self.clock = limit, window_s, clock
        self.hits: dict[str, deque] = {}
        self.lock = threading.Lock()

    def allow(self, key: str) -> tuple[bool, int]:
        """(allowed, retry_after_seconds). limit <= 0 disables the check."""
        if self.limit <= 0:
            return True, 0
        now = self.clock()
        with self.lock:
            q = self.hits.setdefault(key, deque())
            while q and now - q[0] >= self.window:
                q.popleft()
            if len(q) >= self.limit:
                return False, max(1, int(self.window - (now - q[0])) + 1)
            q.append(now)
            if len(self.hits) > 5000:                       # bound memory: drop idle keys
                for k in [k for k, v in self.hits.items() if not v or now - v[-1] >= self.window]:
                    self.hits.pop(k, None)
            return True, 0


class RunGate:
    """Caps how many agent runs execute at the same time (protects LLM/Adzuna quota and CPU)."""
    def __init__(self, max_runs: int):
        self.max, self.active, self.lock = max_runs, 0, threading.Lock()

    def acquire(self) -> bool:
        with self.lock:
            if self.max > 0 and self.active >= self.max:
                return False
            self.active += 1
            return True

    def release(self):
        with self.lock:
            self.active = max(0, self.active - 1)


class RateLimits:
    def __init__(self, per_ip=None, global_=None, max_runs=None, hops=None, hourly=None, clock=time.monotonic):
        self.per_ip = SlidingWindow(config.RATE_LIMIT_PER_MIN if per_ip is None else per_ip, clock=clock)
        self.glob = SlidingWindow(config.GLOBAL_RATE_LIMIT_PER_MIN if global_ is None else global_, clock=clock)
        self.sample = SlidingWindow(config.SAMPLE_RATE_LIMIT_PER_MIN, clock=clock)   # sample reports are free (CPU only): generous, separate budget
        self.hourly = SlidingWindow(config.MAX_RUNS_PER_HOUR if hourly is None else hourly, 3600.0, clock=clock)   # spend cap: new runs per hour, any client
        self.gate = RunGate(config.MAX_CONCURRENT_RUNS if max_runs is None else max_runs)
        self.hops = config.TRUSTED_PROXY_HOPS if hops is None else hops


def client_ip(request: Request, hops: int) -> str:
    """Best-effort client identity. Behind `hops` trusted proxies the client is the hops-th entry from the RIGHT of
    X-Forwarded-For (entries to the left can be forged by the caller). Without the header, the socket peer is used."""
    parts = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",") if p.strip()]
    if hops > 0 and len(parts) >= hops:
        return parts[-hops]
    return request.client.host if request.client else "unknown"


def too_many(retry_after: int, msg: str) -> HTTPException:
    return HTTPException(429, f"{msg} Try again in about {retry_after} seconds.", headers={"Retry-After": str(retry_after)})
