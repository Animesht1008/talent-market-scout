"""Role-specific sample reports: built by the REAL deterministic pipeline from synthetic postings (no Adzuna, no LLM, no tokens)."""
import json
import pytest
from fastapi.testclient import TestClient
import app.main as main
from app import config, sample as S
from app.ratelimit import RateLimits
from app.schemas import MarketBrief
from evals.verify_brief import verify


def test_sample_follows_the_typed_role_location_and_currency():
    se = S.build_sample("Software Engineer", "Texas")["brief"]
    assert se["role"] == "Software Engineer" and se["location"] == "Texas" and se["compensation"]["currency"] == "USD"
    assert "Data Analyst" not in json.dumps(se)
    da = S.build_sample("Data Analyst", "Bangalore")["brief"]
    assert da["compensation"]["currency"] == "INR" and [s["skill"] for s in da["skills"]][:3] == ["SQL", "Excel", "Python"]
    assert {s["skill"] for s in se["skills"]} != {s["skill"] for s in da["skills"]}


@pytest.mark.parametrize("role,loc", [("Data Analyst", "Bangalore"), ("Software Engineer", "Texas"), ("Frontend Developer", "Berlin"),
                                       ("Product Manager", "London"), ("DevOps Engineer", "Toronto"), ("Registered Nurse", "Sydney"),
                                       ("Pastry Chef", "Leeds"), ("Data Scientist", "Amsterdam"), ("Engineer", "")])
def test_every_sample_is_a_valid_brief_and_passes_the_real_verifier(role, loc):
    b = S.build_sample(role, loc)["brief"]
    MarketBrief.model_validate(b)
    assert verify(b) == []                                    # same pipeline as a live run, so every figure re-derives exactly
    assert b["data_source"].startswith("Sample data") and "SAMPLE REPORT" in b["run_notes"]["limitations"][0]
    assert all(p["url"].startswith("https://example.com/") for p in b["analysed_postings"])


def test_sample_is_deterministic_and_uses_no_llm_and_no_network(monkeypatch):
    import app.nodes as N, app.adzuna as A
    boom = lambda *a, **k: (_ for _ in ()).throw(AssertionError("sample must not call the LLM or Adzuna"))
    monkeypatch.setattr(N, "get_llm", boom); monkeypatch.setattr(N, "structured_call", boom); monkeypatch.setattr(A, "fetch_page", boom)
    a, b = S.build_sample("Software Engineer", "Texas"), S.build_sample("Software Engineer", "Texas")
    assert a["brief"]["demand"] == b["brief"]["demand"] and a["brief"]["skills"] == b["brief"]["skills"] and a["brief"]["compensation"] == b["brief"]["compensation"]


def test_unknown_location_unknown_role_and_blank_inputs_degrade_gracefully():
    u = S.build_sample("Warehouse Supervisor", "Tokyo")
    assert u["brief"]["compensation"]["currency"] == "INR" and len(u["notes"]) == 2 and verify(u["brief"]) == []
    d = S.build_sample("", "")["brief"]
    assert d["role"] == "Data Analyst" and d["location"] == "Bangalore"
    long = S.build_sample("x" * 500, "y" * 500)["brief"]
    assert len(long["role"]) <= 80 and len(long["location"]) <= 80


def test_senior_in_the_role_or_field_shifts_the_sample_to_senior_postings():
    plain = S.build_sample("Backend Engineer", "Bangalore")["brief"]
    senior = S.build_sample("Senior Backend Engineer", "Bangalore")["brief"]
    assert senior["seniority"]["requested_level"] == "Senior" and plain["seniority"]["requested_level"] is None
    assert senior["seniority"]["distribution"]["Senior"] > plain["seniority"]["distribution"].get("Senior", 0)
    assert senior["compensation"]["median"] > plain["compensation"]["median"]
    assert S.build_sample("Backend Engineer", "Bangalore", "senior")["brief"]["seniority"]["requested_level"] == "Senior"


def test_sample_endpoint_is_role_specific_guarded_free_and_has_its_own_limit(monkeypatch):
    c = TestClient(main.app)
    j = c.get("/api/sample", params={"role": "Software Engineer", "location": "Texas"}).json()
    assert j["sample"] is True and j["brief"]["role"] == "Software Engineer" and j["markdown"].startswith("#")
    monkeypatch.setattr(config, "ACCESS_CODE", "s3cret")
    assert c.get("/api/sample", params={"role": "x", "location": "y"}).status_code == 401
    assert c.get("/api/sample", params={"role": "x", "location": "y"}, headers={"X-Access-Code": "s3cret"}).status_code == 200
    monkeypatch.setattr(config, "ACCESS_CODE", "")
    lim = RateLimits(per_ip=1, global_=1, max_runs=1, hops=1, hourly=0); lim.sample.limit = 3
    monkeypatch.setattr(main, "limits", lim)
    codes = [c.get("/api/sample", params={"role": "a", "location": "b"}).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]                                          # throttled separately...
    assert c.post("/api/runs", json={"role": " ", "location": "x"}).status_code == 422   # ...and it never consumed the analysis budget


def test_frontend_keeps_live_result_separate_from_the_sample():
    from pathlib import Path
    html = (Path(__file__).resolve().parents[2] / "frontend" / "index.html").read_text(encoding="utf-8")
    assert "/api/sample" in html and "setView(" in html and 'id="smp"' in html and 'id="rep"' in html and 'id="fresh"' in html
    assert "localStorage" not in html                                              # only per-tab sessionStorage
