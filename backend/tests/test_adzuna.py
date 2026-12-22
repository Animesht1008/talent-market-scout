import httpx, pytest
from app import adzuna, config


@pytest.fixture(autouse=True)
def creds(monkeypatch):
    monkeypatch.setattr(config, "ADZUNA_APP_ID", "x"); monkeypatch.setattr(config, "ADZUNA_APP_KEY", "y")


def client(handler): return httpx.Client(transport=httpx.MockTransport(handler))


def test_retries_on_429_then_succeeds():
    seq = iter([429, 503, 200])
    def h(req):
        s = next(seq)
        return httpx.Response(s, json={"results": [{"id": "1"}], "count": 1})
    sleeps = []
    out = adzuna.fetch_page("in", "x", "y", 1, 30, client=client(h), sleep=sleeps.append)
    assert out["count"] == 1 and sleeps == [1, 2]                      # exponential backoff


def test_gives_up_after_bounded_retries_on_timeout():
    def h(req): raise httpx.ReadTimeout("slow")
    with pytest.raises(RuntimeError, match="failed after 3 attempts"):
        adzuna.fetch_page("in", "x", "y", 1, 30, client=client(h), sleep=lambda s: None)


def test_auth_error_not_retried():
    calls = []
    def h(req): calls.append(1); return httpx.Response(401)
    with pytest.raises(adzuna.AdzunaAuthError):
        adzuna.fetch_page("in", "x", "y", 1, 30, client=client(h), sleep=lambda s: None)
    assert len(calls) == 1


def test_tool_is_a_langchain_tool_with_artifact(monkeypatch):
    monkeypatch.setattr(adzuna, "fetch_page", lambda *a, **k: {"count": 1, "results": [{"id": "9"}]})
    t = adzuna.make_search_tool("in")
    msg = t.invoke({"name": "search_jobs", "args": {"keywords": "a", "location": "b"}, "id": "1", "type": "tool_call"})
    assert msg.artifact["results"] == [{"id": "9"}] and "1 postings" in msg.content
