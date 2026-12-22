"""Missing configuration must fail immediately with a readable message: before any question is asked or any token is spent."""
import json
import sys
import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver
import app.main as main
from app import adzuna, config, graph as G, llm as L

BODY = {"role": "Data Analyst", "location": "Bangalore"}


@pytest.fixture
def no_llm_key(monkeypatch):
    for k in ("GOOGLE_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(L, "_llm", None)
    monkeypatch.setattr(config, "LLM_MODEL", "google_genai:gemini-3.5-flash-lite")
    monkeypatch.setattr(adzuna.config, "ADZUNA_APP_ID", "x"); monkeypatch.setattr(adzuna.config, "ADZUNA_APP_KEY", "y")


def test_missing_llm_configuration_is_a_clear_error_not_a_crash(no_llm_key):
    with pytest.raises(L.LLMNotConfigured) as e:
        G.start(G.build_graph(MemorySaver()), BODY)
    msg = str(e.value)
    assert "language model is not configured" in msg and "LLM_MODEL=google_genai:gemini-3.5-flash-lite" in msg and "API key" in msg
    assert "Traceback" not in msg and "[type=" not in msg and len(msg) < 700


def test_api_returns_a_readable_502_and_stream_error(no_llm_key, monkeypatch):
    monkeypatch.setattr(main, "_graph", G.build_graph())                       # isolate from threads left by other tests
    c = TestClient(main.app)
    r = c.post("/api/runs", json=BODY)
    assert r.status_code == 502 and "not configured" in r.json()["detail"]
    ev = [json.loads(x) for x in c.post("/api/runs/stream", json=BODY).text.splitlines()]
    assert ev[-1]["type"] == "error" and "not configured" in ev[-1]["detail"]
    assert set(main._graph.checkpointer.storage) == set()                       # nothing left behind


def test_missing_jobs_api_keys_fail_before_any_model_call(fake, monkeypatch):
    monkeypatch.setattr(adzuna.config, "ADZUNA_APP_ID", ""); monkeypatch.setattr(adzuna.config, "ADZUNA_APP_KEY", "")
    with pytest.raises(RuntimeError, match="Jobs API unavailable: ADZUNA_APP_ID"):
        G.start(G.build_graph(MemorySaver()), BODY)
    assert fake.calls == [] and fake.bound_calls == 0                           # no tokens were spent on a run that could not work
    r = TestClient(main.app).post("/api/runs", json=BODY)
    assert r.status_code == 502 and "ADZUNA_APP_ID" in r.json()["detail"]


def test_cli_prints_a_readable_message_instead_of_a_traceback(no_llm_key, monkeypatch, capsys):
    import run as cli
    monkeypatch.setattr(sys, "argv", ["run.py", "Data Analyst", "Bangalore"])
    assert cli.main() == 2
    out = capsys.readouterr().out
    assert "Cannot run:" in out and "not configured" in out and "Traceback" not in out


def test_configured_runs_are_unaffected(fake, jobs):
    from tests.conftest import make_postings
    jobs.provider = staticmethod(lambda d: make_postings(35))
    assert G.start(G.build_graph(MemorySaver()), BODY)["status"] == "completed"
