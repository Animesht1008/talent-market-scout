"""Small on-disk cache (SQLite, standard library only) so repeated runs don't repeat paid calls.
Caches: Adzuna responses and validated LLM outputs (structured calls and the search agent's tool-call decisions).
Only SUCCESSFUL results are stored; entries expire after CACHE_TTL_HOURS; the table is capped at CACHE_MAX_ENTRIES.
Any cache error is swallowed: the cache can only ever save work, never break a run."""
import hashlib
import json
import logging
import sqlite3
import threading
import time
from pathlib import Path
from typing import Optional

from . import config

log = logging.getLogger("scout.cache")
_stats = {"hits": 0, "misses": 0, "writes": 0}
_lock = threading.Lock()


def _conn() -> sqlite3.Connection:
    path = Path(config.CACHE_DIR) / "cache.sqlite3"
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path, timeout=10)
    c.execute("CREATE TABLE IF NOT EXISTS kv (ns TEXT NOT NULL, k TEXT NOT NULL, v TEXT NOT NULL, ts REAL NOT NULL, ttl REAL, PRIMARY KEY (ns, k))")
    if "ttl" not in [r[1] for r in c.execute("PRAGMA table_info(kv)")]:        # cache file created by an older version: add the column
        c.execute("ALTER TABLE kv ADD COLUMN ttl REAL")
    return c


def make_key(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str, ensure_ascii=False).encode("utf-8")).hexdigest()


def get(ns: str, key: str) -> Optional[str]:
    if not config.CACHE_ENABLED:
        return None
    try:
        with _lock, _conn() as c:
            row = c.execute("SELECT v, ts, ttl FROM kv WHERE ns=? AND k=?", (ns, key)).fetchone()
            if row and time.time() - row[1] <= (row[2] if row[2] is not None else config.CACHE_TTL_HOURS) * 3600:
                _stats["hits"] += 1
                return row[0]
            if row:
                c.execute("DELETE FROM kv WHERE ns=? AND k=?", (ns, key))          # expired
            _stats["misses"] += 1
    except Exception as e:
        log.warning("cache read failed (ignored): %s", e)
    return None


def put(ns: str, key: str, value: str, ttl_hours: Optional[float] = None) -> None:
    if not config.CACHE_ENABLED:
        return
    try:
        with _lock, _conn() as c:
            c.execute("INSERT OR REPLACE INTO kv (ns, k, v, ts, ttl) VALUES (?, ?, ?, ?, ?)", (ns, key, value, time.time(), ttl_hours))
            _stats["writes"] += 1
            if c.execute("SELECT COUNT(*) FROM kv").fetchone()[0] > config.CACHE_MAX_ENTRIES:
                c.execute("DELETE FROM kv WHERE rowid IN (SELECT rowid FROM kv ORDER BY ts ASC LIMIT ?)", (max(1, config.CACHE_MAX_ENTRIES // 10),))
    except Exception as e:
        log.warning("cache write failed (ignored): %s", e)


def clear() -> None:
    try:
        with _lock, _conn() as c:
            c.execute("DELETE FROM kv")
    except Exception as e:
        log.warning("cache clear failed (ignored): %s", e)


def stats() -> dict:
    return dict(_stats)


# ---- usage ledger: how many paid calls were really made, and how many were served from the cache instead.
# kinds: "adzuna" (job-API requests), "llm" (structured model calls, retries included), "agent" (the search agent's tool-call decisions)
_usage = {k: {"live": 0, "cached": 0} for k in ("adzuna", "llm", "agent")}


def note_call(kind: str, cached: bool) -> None:
    with _lock:
        _usage[kind]["cached" if cached else "live"] += 1


def usage() -> dict:
    with _lock:
        return {k: dict(v) for k, v in _usage.items()}


def reset_usage() -> None:
    with _lock:
        for v in _usage.values():
            v["live"] = v["cached"] = 0
        _events.clear()


# diagnostic counters that explain WHY calls were live: adzuna_empty (a live call returned no postings), adzuna_failed, adzuna_skipped
_events: dict[str, int] = {}


def note_event(name: str) -> None:
    with _lock:
        _events[name] = _events.get(name, 0) + 1


def events() -> dict:
    with _lock:
        return dict(_events)


if __name__ == "__main__":                                   # python -m app.cache clear   |   python -m app.cache
    import sys
    if sys.argv[1:] == ["clear"]:
        n = 0
        try:
            with _conn() as c:
                n = c.execute("SELECT COUNT(*) FROM kv").fetchone()[0]
            clear()
        except Exception:
            pass
        print(f"removed {n} saved result(s) from {config.CACHE_DIR}")
    else:
        try:
            with _conn() as c:
                rows = c.execute("SELECT ns, COUNT(*) FROM kv GROUP BY ns").fetchall()
        except Exception:
            rows = []
        print(f"{sum(n for _, n in rows)} saved result(s) in {config.CACHE_DIR} (ttl {config.CACHE_TTL_HOURS:g} h): " + (", ".join(f"{k}={n}" for k, n in rows) or "empty") + ". Use: python -m app.cache clear")
