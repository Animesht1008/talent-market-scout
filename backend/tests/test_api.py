from tests.conftest import make_postings


def test_http_api_pause_and_resume(fake, jobs):
    from fastapi.testclient import TestClient
    from app.main import app
    fake.match_terms = ["software engineer"]
    jobs.provider = staticmethod(lambda d: make_postings(35, title="Software Engineer"))
    c = TestClient(app)
    r = c.post("/api/runs", json={"role": "Engineer", "location": "Texas"}).json()
    assert r["status"] == "needs_input"
    r2 = c.post(f"/api/runs/{r['thread_id']}/resume", json={"value": ["Software"]}).json()
    assert r2["status"] == "completed" and r2["brief"]["role"] == "Software Engineer"
    assert c.post(f"/api/runs/{r['thread_id']}/resume", json={"value": ["x"]}).status_code == 404
    assert c.post("/api/runs", json={"role": " ", "location": "x"}).status_code == 422
    assert "Talent Market Scout" in c.get("/").text


def test_streaming_endpoint_emits_progress_then_pause_then_result(fake, jobs):
    import json
    from fastapi.testclient import TestClient
    from app.main import app
    fake.match_terms = ["software engineer"]
    jobs.provider = staticmethod(lambda d: make_postings(35, title="Software Engineer"))
    c = TestClient(app)
    ev = [json.loads(x) for x in c.post("/api/runs/stream", json={"role": "Engineer", "location": "Texas"}).text.splitlines()]
    assert ev[0]["type"] == "progress" and ev[-1]["status"] == "needs_input"
    tid = ev[-1]["thread_id"]
    ev2 = [json.loads(x) for x in c.post(f"/api/runs/{tid}/resume/stream", json={"value": ["Software"]}).text.splitlines()]
    assert {"search_round", "write_brief"} <= {e.get("node") for e in ev2} and ev2[-1]["status"] == "completed"


def test_health_and_no_temperature_by_default(monkeypatch):
    from fastapi.testclient import TestClient
    from app import llm as L
    from app.main import app
    assert TestClient(app).get("/health").json() == {"status": "ok"}
    monkeypatch.setattr(L.config, "LLM_TEMPERATURE", "")
    assert L._kwargs() == {}
    monkeypatch.setattr(L.config, "LLM_TEMPERATURE", "0")
    assert L._kwargs() == {"temperature": 0.0}


def test_access_code_protects_api_but_not_health_or_ui(fake, jobs, monkeypatch):
    from fastapi.testclient import TestClient
    from app import config as C
    from app.main import app
    c = TestClient(app)
    assert c.get("/api/auth/status").json() == {"required": False}
    assert c.post("/api/runs", json={"role": " ", "location": "x"}).status_code == 422      # open when no code set
    monkeypatch.setattr(C, "ACCESS_CODE", "s3cret")
    assert c.get("/api/auth/status").json() == {"required": True}
    body = {"role": "Data Analyst", "location": "Bangalore"}
    for path in ("/api/runs", "/api/runs/stream"):
        assert c.post(path, json=body).status_code == 401
        assert c.post(path, json=body, headers={"X-Access-Code": "wrong"}).status_code == 401
    assert c.post("/api/auth/check").status_code == 401
    assert c.post("/api/auth/check", headers={"X-Access-Code": "s3cret"}).status_code == 200
    jobs.provider = staticmethod(lambda d: make_postings(35))
    assert c.post("/api/runs", json=body, headers={"X-Access-Code": "s3cret"}).json()["status"] == "completed"
    assert c.get("/health").status_code == 200 and c.get("/").status_code == 200


def test_cli_saves_utf8_files_and_verify_reads_them(fake, jobs, tmp_path, monkeypatch):
    """Regression: on Windows the default codepage cannot encode the rupee sign; files must be written as UTF-8."""
    import sys, run
    from evals.verify_brief import verify
    import json
    jobs.provider = staticmethod(lambda d: make_postings(40))
    monkeypatch.setattr(sys, "argv", ["run.py", "Data Analyst", "Bangalore", "--out", str(tmp_path)])
    run.main()
    md = (tmp_path / "market_brief.md").read_bytes().decode("utf-8")
    assert "₹" in md and "LPA" in md
    assert verify(json.loads((tmp_path / "market_brief.json").read_bytes().decode("utf-8"))) == []
