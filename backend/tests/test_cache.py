"""Disk cache (Adzuna + LLM + search-agent decisions), the fresh-data bypass, and the lowered call caps."""
import json
import httpx
import pytest
from langgraph.checkpoint.memory import MemorySaver
from app import adzuna, cache, config, graph as G, llm as L
from app.schemas import BriefNarrative
from tests.conftest import make_postings


@pytest.fixture
def disk(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "CACHE_ENABLED", True)
    monkeypatch.setattr(config, "CACHE_DIR", str(tmp_path / "c"))
    monkeypatch.setattr(config, "CACHE_TTL_HOURS", 6.0)
    monkeypatch.setattr(config, "CACHE_MAX_ENTRIES", 3000)
    return tmp_path / "c"


def mk(): return G.build_graph(MemorySaver())


# ---------------- the cache itself
def test_put_get_roundtrip_ttl_and_disabled(disk, monkeypatch):
    k = cache.make_key("a", 1, {"b": 2})
    assert cache.get("ns", k) is None
    cache.put("ns", k, "value")
    assert cache.get("ns", k) == "value" and cache.get("other-ns", k) is None
    assert cache.make_key("a", 1, {"b": 2}) == k and cache.make_key("a", 2, {"b": 2}) != k
    import time as _t
    real = _t.time
    monkeypatch.setattr("app.cache.time.time", lambda: real() + 7 * 3600)       # 7 h later: expired (TTL 6 h)
    assert cache.get("ns", k) is None
    monkeypatch.undo()
    monkeypatch.setattr(config, "CACHE_ENABLED", False)
    cache.put("ns", "k2", "v"); assert cache.get("ns", "k2") is None


def test_cache_is_bounded_and_never_breaks_a_run(disk, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "CACHE_MAX_ENTRIES", 20)
    for i in range(60):
        cache.put("ns", f"k{i}", "v")
    import sqlite3
    n = sqlite3.connect(disk / "cache.sqlite3").execute("SELECT COUNT(*) FROM kv").fetchone()[0]
    assert n <= 21
    blocker = tmp_path / "afile"; blocker.write_text("x")                        # an unusable cache location must be ignored, not crash
    monkeypatch.setattr(config, "CACHE_DIR", str(blocker / "sub"))
    cache.put("ns", "x", "y"); assert cache.get("ns", "x") is None


# ---------------- Adzuna
def _http(monkeypatch, handler):
    real = httpx.Client
    monkeypatch.setattr(adzuna.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(adzuna.config, "ADZUNA_APP_ID", "x"); monkeypatch.setattr(adzuna.config, "ADZUNA_APP_KEY", "y")


def test_adzuna_responses_are_saved_and_refresh_bypasses(disk, monkeypatch):
    calls = []
    def h(req):
        calls.append(1); return httpx.Response(200, json={"count": 120, "results": make_postings(3)})
    _http(monkeypatch, h)
    a = adzuna.fetch_page("in", "Data Analyst", "Bangalore", 1, 30)
    b = adzuna.fetch_page("in", "  data analyst ", "bangalore", 1, 30)           # same query, different spelling/case: served from disk
    assert len(calls) == 1 and "_from_cache" not in a and b["_from_cache"] is True and b["results"] == a["results"]
    adzuna.fetch_page("in", "Data Analyst", "Bangalore", 2, 30); assert len(calls) == 2          # other page: new call
    adzuna.fetch_page("in", "Data Analyst", "Bangalore", 1, 30, refresh=True); assert len(calls) == 3   # fresh data on request


def test_genuinely_empty_adzuna_answers_are_remembered_briefly_and_failures_never(disk, monkeypatch):
    calls, status = [], [200]
    def h(req):
        calls.append(1)
        return httpx.Response(status[0], json={"count": 0, "results": []})
    _http(monkeypatch, h)
    adzuna.fetch_page("in", "x", "y", 1, 30)
    again = adzuna.fetch_page("in", "x", "y", 1, 30)
    assert len(calls) == 1 and again["_from_cache"] is True and again["results"] == []          # the empty answer was reused
    import time as _t
    real = _t.time
    monkeypatch.setattr("app.cache.time.time", lambda: real() + (config.CACHE_EMPTY_TTL_HOURS + 0.1) * 3600)
    adzuna.fetch_page("in", "x", "y", 1, 30); assert len(calls) == 2                            # ...but only for the short empty-TTL
    monkeypatch.undo(); _http(monkeypatch, h)
    status[0] = 500
    monkeypatch.setattr(adzuna.time, "sleep", lambda s: None)
    for _ in range(2):
        with pytest.raises(RuntimeError):
            adzuna.fetch_page("in", "fail", "z", 1, 30, sleep=lambda s: None)
    assert len(calls) == 2 + 2 * config.API_MAX_RETRIES                                         # failures are retried every time, never cached


def test_a_page_beyond_the_last_match_is_skipped_without_an_api_call(disk, monkeypatch):
    calls = []
    def h(req):
        calls.append(req.url.params.get("page") or str(req.url).split("/")[-1].split("?")[0])
        return httpx.Response(200, json={"count": 30, "results": make_postings(30)})
    _http(monkeypatch, h)
    cache.reset_usage()
    adzuna.fetch_page("in", "q", "w", 1, 30)                                                    # 30 matches in total
    r = adzuna.fetch_page("in", "q", "w", 2, 30)                                                # page 2 cannot exist
    assert len(calls) == 1 and r["results"] == [] and r["_skipped"] is True
    assert cache.events().get("adzuna_skipped") == 1 and cache.usage()["adzuna"] == {"live": 1, "cached": 1}
    adzuna.fetch_page("in", "q", "w", 2, 30, refresh=True); assert len(calls) == 2              # 'fresh data' really asks Adzuna


def test_a_page_that_can_exist_is_still_fetched(disk, monkeypatch):
    calls = []
    def h(req):
        calls.append(1); return httpx.Response(200, json={"count": 120, "results": make_postings(50)})
    _http(monkeypatch, h)
    adzuna.fetch_page("in", "q2", "w", 1, 30); adzuna.fetch_page("in", "q2", "w", 2, 30); adzuna.fetch_page("in", "q2", "w", 3, 30)
    assert len(calls) == 3


def test_old_cache_files_without_the_ttl_column_are_upgraded(disk):
    import sqlite3
    disk.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(disk / "cache.sqlite3")
    c.execute("CREATE TABLE kv (ns TEXT NOT NULL, k TEXT NOT NULL, v TEXT NOT NULL, ts REAL NOT NULL, PRIMARY KEY (ns, k))")
    import time
    c.execute("INSERT INTO kv VALUES ('ns','old','value',?)", (time.time(),)); c.commit(); c.close()
    assert cache.get("ns", "old") == "value"                                                    # still readable after the upgrade
    cache.put("ns", "new", "v2", ttl_hours=0.5); assert cache.get("ns", "new") == "v2"


# ---------------- LLM
def test_structured_llm_answers_are_saved_and_fallbacks_are_not(disk, fake):
    msgs = [type("M", (), {"type": "human", "content": "same prompt"})()]
    a = L.structured_call(BriefNarrative, msgs); b = L.structured_call(BriefNarrative, msgs)
    assert fake.calls.count("BriefNarrative") == 1 and a == b                   # second call cost zero tokens
    L.structured_call(BriefNarrative, msgs, fresh=True); assert fake.calls.count("BriefNarrative") == 2
    L.structured_call(BriefNarrative, [type("M", (), {"type": "human", "content": "different"})()]); assert fake.calls.count("BriefNarrative") == 3
    fake.fail_structured["BriefNarrative"] = True
    fb = BriefNarrative(summary="fallback", suggested_job_title="t")
    other = [type("M", (), {"type": "human", "content": "third prompt"})()]
    assert L.structured_call(BriefNarrative, other, fallback=lambda: fb) == fb
    fake.fail_structured["BriefNarrative"] = False
    assert L.structured_call(BriefNarrative, other).summary != "fallback"        # the fallback was not pinned in the cache


# ---------------- whole run
def test_repeating_a_run_makes_zero_llm_and_zero_http_calls_and_refresh_bypasses(disk, fake, monkeypatch):
    http = []
    def h(req):
        http.append(1); return httpx.Response(200, json={"count": 40, "results": make_postings(40)})
    _http(monkeypatch, h)
    req = {"role": "Data Analyst", "location": "Bangalore"}
    r1 = G.start(mk(), req)
    llm1, bound1, http1 = len(fake.calls), fake.bound_calls, len(http)
    assert r1["status"] == "completed" and llm1 > 0 and bound1 > 0 and http1 > 0
    r2 = G.start(mk(), req)
    assert (len(fake.calls), fake.bound_calls, len(http)) == (llm1, bound1, http1)      # nothing paid for the second time
    assert r2["brief"]["demand"] == r1["brief"]["demand"] and r2["brief"]["compensation"] == r1["brief"]["compensation"]
    assert any("served from the local cache" in n for n in r2["run_notes"]) and not any(", 0 served from" not in n and "served from the local cache" in n and " 0 served" not in n for n in r1["run_notes"])
    assert any("local cache" in x for x in r2["brief"]["run_notes"]["assumptions"])           # the BRIEF itself discloses cached data
    assert not any("local cache" in x for x in r1["brief"]["run_notes"]["assumptions"])
    from evals.verify_brief import verify
    assert verify(r2["brief"]) == []
    r3 = G.start(mk(), {**req, "refresh": True})
    assert len(fake.calls) > llm1 and fake.bound_calls > bound1 and len(http) > http1   # fresh data really re-fetches


def test_a_clarified_request_still_pauses_even_when_everything_is_cached(disk, fake, monkeypatch):
    fake.match_terms = ["software engineer"]
    def h(req): return httpx.Response(200, json={"count": 40, "results": make_postings(40, title="Software Engineer")})
    _http(monkeypatch, h)
    for tid in ("c1", "c2"):                                                       # the demo question must be asked every time
        g = mk()
        assert G.start(g, {"role": "Engineer", "location": "Texas"}, tid)["status"] == "needs_input"
        assert G.resume(g, tid, ["Software"])["status"] == "completed"


# ---------------- lowered call caps
@pytest.mark.parametrize("cap", [1, 2])
def test_tool_call_cap_per_search_round_is_enforced(fake, jobs, monkeypatch, cap):
    monkeypatch.setattr(config, "MAX_TOOL_CALLS_PER_ROUND", cap)
    fake.always_call = True                                                         # a model that never stops asking for more pages
    jobs.provider = staticmethod(lambda d: make_postings(5))                       # never enough -> 3 rounds
    G.start(mk(), {"role": "Data Analyst", "location": "Bangalore"})
    assert len(jobs.calls) == cap * 3


def test_default_caps_are_low():
    import importlib, os
    for k in ("MAX_TOOL_CALLS_PER_ROUND", "LLM_MAX_RETRIES", "RATE_LIMIT_PER_MIN", "MAX_RUNS_PER_HOUR", "MAX_CONCURRENT_RUNS", "GLOBAL_RATE_LIMIT_PER_MIN"):
        os.environ.pop(k, None)
    c = importlib.reload(config)
    assert (c.MAX_TOOL_CALLS_PER_ROUND, c.LLM_MAX_RETRIES, c.RATE_LIMIT_PER_MIN, c.MAX_RUNS_PER_HOUR, c.MAX_CONCURRENT_RUNS, c.GLOBAL_RATE_LIMIT_PER_MIN) == (2, 1, 6, 30, 3, 30)


def test_cache_cli_reports_and_clears(disk, monkeypatch):
    import subprocess, sys, os
    cache.put("llm", "k1", "v"); cache.put("adzuna", "k2", "v")
    env = {**os.environ, "CACHE_DIR": str(disk), "CACHE_ENABLED": "true"}
    cwd = os.path.dirname(os.path.dirname(__file__))
    out = subprocess.run([sys.executable, "-m", "app.cache"], cwd=cwd, env=env, capture_output=True, text=True).stdout
    assert "2 saved result(s)" in out and "adzuna=1" in out
    out = subprocess.run([sys.executable, "-m", "app.cache", "clear"], cwd=cwd, env=env, capture_output=True, text=True).stdout
    assert "removed 2 saved result(s)" in out and cache.get("llm", "k1") is None
