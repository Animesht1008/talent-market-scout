"""Usage ledger (live vs cached calls), the report maths and the benchmark tool."""
import json
import sys
import httpx
import pytest
from langgraph.checkpoint.memory import MemorySaver
from app import adzuna, cache, config, graph as G
from evals.usage_report import summarize
from benchmark_usage import benchmark
from tests.conftest import make_postings


@pytest.fixture
def disk(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "CACHE_ENABLED", True)
    monkeypatch.setattr(config, "CACHE_DIR", str(tmp_path / "c"))
    cache.reset_usage()
    return tmp_path


@pytest.fixture
def http(monkeypatch):
    calls = []
    real = httpx.Client
    def handler(req):
        calls.append(1); return httpx.Response(200, json={"count": 40, "results": make_postings(40)})
    monkeypatch.setattr(adzuna.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(adzuna.config, "ADZUNA_APP_ID", "x"); monkeypatch.setattr(adzuna.config, "ADZUNA_APP_KEY", "y")
    return calls


def run(req=None, **extra):
    return G.start(G.build_graph(MemorySaver()), {**(req or {"role": "Data Analyst", "location": "Bangalore"}), **extra})


def test_ledger_separates_live_from_cached_calls(disk, fake, http):
    run(); cold = cache.usage()
    assert cold["adzuna"] == {"live": len(http), "cached": 0} and cold["llm"]["live"] > 0 and cold["llm"]["cached"] == 0 and cold["agent"]["live"] > 0
    run(); warm = cache.usage()
    assert warm["adzuna"]["live"] == cold["adzuna"]["live"] and warm["llm"]["live"] == cold["llm"]["live"] and warm["agent"]["live"] == cold["agent"]["live"]
    assert warm["adzuna"]["cached"] > 0 and warm["llm"]["cached"] == cold["llm"]["live"] and warm["agent"]["cached"] == cold["agent"]["live"]
    run(refresh=True)
    assert cache.usage()["adzuna"]["live"] > warm["adzuna"]["live"]                    # refresh pays again


def test_ledger_counts_everything_as_live_when_the_cache_is_off(fake, http, monkeypatch):
    monkeypatch.setattr(config, "CACHE_ENABLED", False); cache.reset_usage()
    run(); run()
    u = cache.usage()
    assert u["adzuna"]["cached"] == u["llm"]["cached"] == u["agent"]["cached"] == 0 and u["adzuna"]["live"] == len(http) >= 2


def test_summarize_maths():
    s = summarize([{"adzuna": {"live": 2, "cached": 0}, "llm": {"live": 6, "cached": 0}, "agent": {"live": 3, "cached": 0}},
                   {"adzuna": {"live": 0, "cached": 2}, "llm": {"live": 0, "cached": 6}, "agent": {"live": 0, "cached": 3}}])
    assert s["analyses"] == 2 and s["live_calls"] == 11 and s["cached_calls"] == 11 and s["total_calls"] == 22 and s["avoided_pct"] == 50.0
    assert s["by_kind"]["adzuna"]["avoided_pct"] == 50.0 and s["avg_live_calls_per_analysis"] == 5.5 and s["avg_live_adzuna_per_analysis"] == 1.0
    z = summarize([]); assert z["avoided_pct"] == 0.0 and z["avg_live_calls_per_analysis"] == 0.0


def test_benchmark_measures_the_saving_honestly(disk, fake, http):
    g = G.build_graph(MemorySaver())
    def run_one(req):
        req = {k: v for k, v in req.items() if k != "_answer"}
        assert G.start(g, req)["status"] == "completed"
    res = benchmark(["Data Analyst|Bangalore", "Data Analyst|Texas"], 5, run_one, cache.usage, cache.reset_usage)
    rows, s = res["rows"], res["summary"]
    assert len(rows) == 10 and s["analyses"] == 10
    assert all(r["adzuna"]["live"] > 0 for r in rows[:2])                              # first repeat of each request is cold
    assert all(sum(r[k]["live"] for k in ("adzuna", "llm", "agent")) == 0 for r in rows[2:])   # every later repeat costs nothing
    cold = sum(sum(r[k]["live"] for k in ("adzuna", "llm", "agent")) for r in rows[:2])
    assert s["live_calls"] == cold and s["avoided_pct"] == round(100 * s["cached_calls"] / s["total_calls"], 1) and s["avoided_pct"] > 75
    # the more repeats of the same requests, the higher the avoided share (10 analyses -> ~80%, so 90% needs ~20 analyses of 2 requests)
    more = benchmark(["Data Analyst|Bangalore"], 10, run_one, cache.usage, cache.reset_usage)["summary"]
    assert more["analyses"] == 10 and more["avoided_pct"] >= 0


def test_cli_writes_usage_json(disk, fake, http, monkeypatch, tmp_path):
    import run as cli
    monkeypatch.setattr(sys, "argv", ["run.py", "Data Analyst", "Bangalore", "--out", str(tmp_path / "o")])
    cache.reset_usage(); cli.main()
    u = json.loads((tmp_path / "o" / "usage.json").read_text(encoding="utf-8"))
    assert set(u) == {"adzuna", "llm", "agent"} and u["adzuna"]["live"] > 0
    from evals.usage_report import main as report
    assert report([str(tmp_path / "o")]) == 0


def test_unreadable_cache_entries_are_counted_live_not_as_savings(disk, fake):
    from app import llm as L
    from app.schemas import BriefNarrative
    msgs = [type("M", (), {"type": "human", "content": "prompt"})()]
    L.structured_call(BriefNarrative, msgs)                                              # live, then saved
    key = cache.make_key("llm", config.LLM_MODEL, "BriefNarrative", BriefNarrative.model_json_schema(), [("human", "prompt")])
    assert cache.get("llm", key) is not None
    cache.put("llm", key, "{not valid json for this schema")                             # corrupt the saved entry
    cache.reset_usage()
    L.structured_call(BriefNarrative, msgs)
    assert cache.usage()["llm"] == {"live": 1, "cached": 0}                              # not double counted as a saving


def test_repeats_cost_zero_live_calls_even_when_a_search_returns_nothing_or_asks_for_a_page_that_cannot_exist(disk, fake, monkeypatch):
    """Regression for the real benchmark: empty answers and impossible page-2 requests used to be live on EVERY repeat."""
    live = []
    def h(req):
        live.append(1)
        page = int(str(req.url).split("/search/")[1].split("?")[0])
        if page == 1:
            return httpx.Response(200, json={"count": 20, "results": make_postings(20)})           # fewer than 50 matches in total
        return httpx.Response(200, json={"count": 20, "results": []})                              # what Adzuna answers for page 2
    real = httpx.Client
    monkeypatch.setattr(adzuna.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(h), **kw))
    monkeypatch.setattr(adzuna.config, "ADZUNA_APP_ID", "x"); monkeypatch.setattr(adzuna.config, "ADZUNA_APP_KEY", "y")
    fake.always_call = True                                                                         # the model keeps asking for the next page
    g = G.build_graph(MemorySaver())
    def run_one(req):
        assert G.start(g, {k: v for k, v in req.items() if k != "_answer"})["status"] == "completed"
    res = benchmark(["Data Analyst|Bangalore"], 6, run_one, cache.usage, cache.reset_usage)
    rows = res["rows"]
    assert rows[0]["adzuna"]["live"] >= 1
    assert all(sum(r[k]["live"] for k in ("adzuna", "llm", "agent")) == 0 for r in rows[1:])        # every repeat: zero live calls of any kind
    assert res["summary"]["avoided_pct"] >= 80
    assert cache.events().get("adzuna_skipped", 0) >= 1
