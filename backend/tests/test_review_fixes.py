"""Regression tests for the external code-review findings."""
import copy, json, sys
import pytest
from langgraph.checkpoint.memory import MemorySaver
from app import graph as G, processing as P
from evals.verify_brief import verify
from evals.check_samples import check
from tests.conftest import make_postings


def mk(): return G.build_graph(MemorySaver())


# ---- Issue 1: whole-word relevance
def test_relevance_uses_word_boundaries_not_substrings():
    assert not P.is_relevant("JavaScript Developer", ["java"], [])            # the reported false positive
    assert P.is_relevant("Java Developer", ["java"], [])
    assert P.is_relevant("Senior Java/Spring Engineer", ["java"], [])
    assert P.is_relevant("Data Analysts Wanted", ["data analyst"], [])        # plural still matches
    assert not P.is_relevant("Data Analytics Lead", ["data analyst"], [])
    assert P.is_relevant("C++ Developer", ["c++"], []) and not P.is_relevant("C++ Developer", ["c"], [])
    assert P.is_relevant("Back-End Engineer", ["back end"], [])
    assert not P.is_relevant("Data Analyst Intern", ["data analyst"], ["intern"])
    assert P.is_relevant("Internal Tools Data Analyst", ["data analyst"], ["intern"])   # 'internal' must not trip the 'intern' exclusion


# ---- Issue 2: top-employer evidence spans all three employers
def _brief(jobs, **req):
    posts = make_postings(20, title="Senior Data Analyst") + make_postings(25, title="Data Analyst", start=100)
    jobs.provider = staticmethod(lambda d: posts)
    return G.start(mk(), {"role": "Data Analyst", "location": "Bangalore", "seniority": "5+ years", "expected_salary": "9 LPA", **req})["brief"]


def test_top_employer_insight_has_evidence_from_all_three_employers(fake, jobs):
    b = _brief(jobs)
    ins = [i for i in b["insights"] if i["kind"] == "employers"][0]
    top3 = {n for n, _ in b["demand"]["top_employers"][:3]}
    assert {e["company"] for e in ins["evidence"]} == top3 and len(ins["evidence"]) <= 6
    assert verify(b) == []


# ---- Issue 4: stronger verifier + sample gate
@pytest.mark.parametrize("mutate,expect", [
    (lambda t: [i for i in t["insights"] if i["kind"] == "volume"][0].update(confidence="Low"), "confidence"),
    (lambda t: t["demand"]["top_employers"][0].__setitem__(0, "Ghost Corp"), "top employer"),
    (lambda t: t["hiring_outlook"].update(classification="Hard to fill" if t["hiring_outlook"]["classification"] != "Hard to fill" else "Favourable"), "hiring outlook"),
    (lambda t: t["recommendations"].update(top_skills=list(reversed(t["recommendations"]["top_skills"]))), "top_skills"),
    (lambda t: t["demand"].update(posted_last_14_days=t["demand"]["posted_last_14_days"] + 5), "posted_last_14_days"),
    (lambda t: [i for i in t["insights"] if i["kind"] == "employers"][0].update(evidence=[[i for i in t["insights"] if i["kind"] == "employers"][0]["evidence"][0]]), "employer evidence"),
    (lambda t: t["recommendations"].update(salary_min=1), "salary band"),
    (lambda t: t["recommendations"].update(suggested_job_title="Chief Wizard"), "job title"),
    (lambda t: t["demand"].update(median_age_days=t["demand"]["median_age_days"] + 3), "median_age_days"),
])
def test_verifier_detects_tampering(fake, jobs, mutate, expect):
    b = _brief(jobs)
    assert verify(b) == []
    t = copy.deepcopy(b); mutate(t)
    assert any(expect in p for p in verify(t)), verify(t)


def _write_sample(tmp, name, args, monkeypatch):
    import run
    monkeypatch.setattr(sys, "argv", ["run.py", *args, "--out", str(tmp / name)])
    run.main()


def test_sample_gate_fails_when_missing_and_passes_for_real_runs(fake, jobs, tmp_path, monkeypatch):
    assert any("missing" in p for p in check(tmp_path))                          # CI must fail with no samples committed
    jobs.provider = staticmethod(lambda d: make_postings(40))
    _write_sample(tmp_path, "clear_request", ["Data Analyst", "Bangalore"], monkeypatch)
    fake.match_terms = ["software engineer"]
    jobs.provider = staticmethod(lambda d: make_postings(40, title="Software Engineer"))
    _write_sample(tmp_path, "ambiguous_request", ["Engineer", "Texas", "--answer", "Software"], monkeypatch)
    assert check(tmp_path) == []
    # a clear request that secretly asked questions, or wrong content, must be rejected
    asked = json.loads((tmp_path / "clear_request" / "clarifications.json").read_text())
    (tmp_path / "clear_request" / "clarifications.json").write_text(json.dumps([{"question": "q", "answer": "a"}]))
    assert any("should go straight through" in p for p in check(tmp_path))
    (tmp_path / "clear_request" / "clarifications.json").write_text(json.dumps(asked))
    (tmp_path / "ambiguous_request" / "clarifications.json").write_text("[]")
    assert any("must trigger the pause" in p for p in check(tmp_path))


# ---- Issue 6: no silent fallback to the US
def test_unresolved_country_asks_then_stops_without_fetching(fake, jobs):
    g = mk()
    r = G.start(g, {"role": "Data Analyst", "location": "Atlantis"}, "c1")
    assert r["status"] == "needs_input" and "Supported markets" in r["interrupt"]["questions"][0]
    r = G.resume(g, "c1", ["not telling"])
    assert r["status"] == "needs_input"
    r = G.resume(g, "c1", ["still no"])
    assert r["status"] == "failed" and "Supported countries" in r["reason"] and "Atlantis" in r["reason"]
    assert jobs.calls == []                                                      # never researched a different market


def test_known_location_still_resolves_without_questions(fake, jobs):
    jobs.provider = staticmethod(lambda d: make_postings(35))
    assert G.start(mk(), {"role": "Data Analyst", "location": "Bangalore"})["status"] == "completed"


# ---- Issue 5: currency policy is explicit in the output
def test_currency_policy_is_stated_and_requests_are_not_silently_converted(fake, jobs):
    jobs.provider = staticmethod(lambda d: make_postings(40))
    b = G.start(mk(), {"role": "Data Analyst", "location": "Bangalore", "currency": "USD"})["brief"]
    assert b["compensation"]["currency"] == "INR"
    notes = b["run_notes"]
    assert any("no FX conversion" in a for a in notes["assumptions"]) and any("no currency conversion" in l for l in notes["limitations"])


def test_stream_reports_failed_status_for_unresolved_market(fake, jobs):
    from fastapi.testclient import TestClient
    from app.main import app
    c = TestClient(app)
    first = [json.loads(x) for x in c.post("/api/runs/stream", json={"role": "Data Analyst", "location": "Atlantis"}).text.splitlines()][-1]
    tid = first["thread_id"]
    c.post(f"/api/runs/{tid}/resume/stream", json={"value": ["x"]})
    last = [json.loads(x) for x in c.post(f"/api/runs/{tid}/resume/stream", json={"value": ["y"]}).text.splitlines()][-1]
    assert last["type"] == "result" and last["status"] == "failed" and "Supported countries" in last["reason"]


def test_generate_samples_preflight_explains_missing_keys():
    from generate_samples import missing_settings
    assert missing_settings({}, "google_genai:gemini-3.5-flash-lite", "", "") != []
    p = missing_settings({}, "google_genai:gemini-3.5-flash-lite", "id", "key")
    assert len(p) == 1 and "GOOGLE_API_KEY" in p[0]
    assert missing_settings({"GEMINI_API_KEY": "x"}, "google_genai:m", "id", "key") == []
    assert "ANTHROPIC_API_KEY" in missing_settings({}, "anthropic:claude-haiku-5-5", "id", "key")[0]
    assert missing_settings({"OPENAI_API_KEY": "x"}, "openai:m", "id", "key") == []
    assert missing_settings({}, "someotherprovider:m", "id", "key") == []        # unknown providers: don't block


def test_generate_samples_stops_cleanly_without_keys(monkeypatch, capsys):
    import generate_samples as gs
    monkeypatch.setattr(gs.config, "ADZUNA_APP_ID", ""); monkeypatch.setattr(gs.config, "ADZUNA_APP_KEY", "")
    assert gs.main() == 2 and "ADZUNA_APP_ID" in capsys.readouterr().out


def test_brief_lists_titles_the_relevance_filter_rejected(fake, jobs):
    jobs.provider = staticmethod(lambda d: make_postings(35) + make_postings(6, title="Marketing Manager", start=500) + make_postings(3, title="Data Analyst Intern", start=600))
    out = G.start(mk(), {"role": "Data Analyst", "location": "Bangalore"})
    ex = out["brief"]["run_notes"]["rejected_title_examples"]
    assert "Marketing Manager" in ex and "Data Analyst Intern" in ex and len(ex) <= 5
    assert "Titles the relevance filter rejected" in out["markdown"]
    from evals.verify_brief import verify
    assert verify(out["brief"]) == []
