"""Server lifecycle: finished runs are dropped from memory, abandoned paused runs expire, inputs are bounded."""
import json
import pytest
from fastapi.testclient import TestClient
import app.main as main
from app import config, graph as G, sample as S
from app.nodes import coerce_answers
from tests.conftest import make_postings


@pytest.fixture
def srv(monkeypatch, fake, jobs):
    """A fresh in-memory graph for each test so we can count stored threads."""
    monkeypatch.setattr(main, "_graph", G.build_graph())
    main._paused.clear()
    jobs.provider = staticmethod(lambda d: make_postings(35))
    c = TestClient(main.app)
    c.threads = lambda: set(main._graph.checkpointer.storage)
    return c


BODY = {"role": "Data Analyst", "location": "Bangalore"}


def test_completed_runs_leave_nothing_in_memory(srv):
    assert srv.post("/api/runs", json=BODY).json()["status"] == "completed" and srv.threads() == set()
    ev = [json.loads(x) for x in srv.post("/api/runs/stream", json=BODY).text.splitlines()]
    assert ev[-1]["status"] == "completed" and srv.threads() == set()


def test_paused_run_is_kept_until_resumed_then_dropped(srv, fake):
    fake.match_terms = ["software engineer"]
    r = srv.post("/api/runs", json={"role": "Engineer", "location": "Texas"}).json()
    assert r["status"] == "needs_input" and srv.threads() == {r["thread_id"]}
    assert srv.post(f"/api/runs/{r['thread_id']}/resume", json={"value": ["Software"]}).json()["status"] == "completed"
    assert srv.threads() == set() and srv.post(f"/api/runs/{r['thread_id']}/resume", json={"value": ["x"]}).status_code == 404


def test_abandoned_paused_runs_expire(srv, monkeypatch):
    r = srv.post("/api/runs", json={"role": "Engineer", "location": "Texas"}).json()
    assert r["status"] == "needs_input" and r["thread_id"] in srv.threads()
    real = main.time.monotonic()
    monkeypatch.setattr(main.time, "monotonic", lambda: real + config.PAUSED_RUN_TTL_MINUTES * 60 + 5)
    srv.post("/api/runs", json=BODY)                                           # the next run triggers the purge
    assert r["thread_id"] not in srv.threads()
    assert srv.post(f"/api/runs/{r['thread_id']}/resume", json={"value": ["x"]}).status_code == 404


def test_failed_and_errored_runs_are_dropped_too(srv, monkeypatch):
    srv.post("/api/runs", json={"role": "Data Analyst", "location": "Atlantis"})                 # asks which country
    tid = next(iter(srv.threads()))
    srv.post(f"/api/runs/{tid}/resume", json={"value": ["x"]}); srv.post(f"/api/runs/{tid}/resume", json={"value": ["y"]})
    assert srv.threads() == set()                                                               # 'failed' (unsupported market) cleaned up
    from app import adzuna
    def bad(*a, **k): raise adzuna.AdzunaAuthError("bad credentials")
    monkeypatch.setattr(adzuna, "fetch_page", bad)                                              # fatal credentials error mid-run
    assert srv.post("/api/runs", json=BODY).status_code == 502 and srv.threads() == set()
    ev = [json.loads(x) for x in srv.post("/api/runs/stream", json=BODY).text.splitlines()]
    assert ev[-1]["type"] == "error" and srv.threads() == set()


@pytest.mark.parametrize("field,value", [("role", "a" * 101), ("location", "b" * 101), ("seniority", "c" * 61), ("work_mode", "d" * 21),
                                          ("currency", "e" * 11), ("expected_salary", "f" * 41)])
def test_oversized_inputs_are_rejected_before_any_work(srv, field, value):
    for path in ("/api/runs", "/api/runs/stream"):
        assert srv.post(path, json={**BODY, field: value}).status_code == 422
    assert srv.threads() == set()


def test_inputs_at_the_limit_are_accepted(srv):
    assert srv.post("/api/runs", json={**BODY, "role": "Data Analyst " + "x" * 87, "seniority": "s" * 60}).status_code == 200


def test_answers_are_capped_at_300_characters():
    big = "x" * 1000
    assert all(len(a) <= 300 for _, a in coerce_answers(["q1", "q2"], [big, big]))
    assert len(coerce_answers(["q"], big)[0][1]) <= 300 and len(coerce_answers(["q"], {"q": big})[0][1]) <= 300


def test_sample_says_so_when_nothing_was_typed():
    n = S.build_sample("", "")["notes"]
    assert any("not typed a role and location" in x and "Data Analyst in Bangalore" in x for x in n)
    assert any("not typed a location" in x for x in S.build_sample("Software Engineer", "")["notes"])
    assert not any("not typed" in x for x in S.build_sample("Software Engineer", "Texas")["notes"])
