"""Robustness: provider-friendly schemas, realistic Adzuna payloads, and garbage-in fuzzing."""
import json, random
from langgraph.checkpoint.memory import MemorySaver
from app import graph as G, processing as P
from app.schemas import BatchSkills, MarketBrief, RequestAssessment, SearchPlan
from evals.verify_brief import verify
from tests.conftest import make_postings


def _keys(node):
    out = set()
    if isinstance(node, dict):
        for k, v in node.items():
            out.add(k)
            if k != "properties":                       # property *names* are not schema keywords
                out |= _keys(v)
            else:
                for pv in v.values():
                    out |= _keys(pv)
    elif isinstance(node, list):
        for v in node:
            out |= _keys(v)
    return out


def test_llm_facing_schemas_are_provider_friendly_and_clamp_instead_of_failing():
    for m in (RequestAssessment, SearchPlan, BatchSkills):
        keys = _keys(m.model_json_schema())
        assert not ({"anyOf", "maxItems", "maximum", "maxLength"} & keys), m.__name__    # Gemini-unfriendly keywords
    p = SearchPlan(title_variants=list("abcdefgh"), title_match_terms=["x"], locations=list("abcde"), max_days_old=9999, target_postings=1)
    assert len(p.title_variants) == 6 and len(p.locations) == 3 and p.max_days_old == 365 and p.target_postings == 5
    a = RequestAssessment(normalized_role="x", is_ambiguous=False, questions=list("abcde"))
    assert len(a.questions) == 3 and a.country_code == "" and a.seniority == ""


def test_realistic_adzuna_record_normalises():
    raw = {"__CLASS__": "Adzuna::API::Response::Job", "id": "5012345678", "title": "<strong>Senior</strong> Data Analyst",
           "description": "We need <b>SQL</b> &amp; Python experience&hellip;", "created": "2026-12-01T09:00:00Z",
           "redirect_url": "https://www.adzuna.in/land/ad/5012345678?se=abc&v=123", "salary_min": 1200000.0, "salary_max": 1800000.0,
           "salary_is_predicted": 0, "company": {"display_name": "Acme  Corp"}, "location": {"display_name": "Bengaluru, Karnataka", "area": ["India"]},
           "category": {"label": "IT Jobs", "tag": "it-jobs"}, "contract_type": "permanent", "latitude": 12.9, "longitude": 77.6}
    p = P.normalize_posting(raw)
    assert p["salary_is_predicted"] is False and p["company"] == "Acme Corp" and p["id"] == "5012345678"
    assert P.posting_salary(p) == (1500000.0, "valid") and "<" not in p["description"] and p["age_days"] is not None
    assert P.normalize_posting({**raw, "salary_is_predicted": "1"})["salary_is_predicted"] is True
    assert P.normalize_posting({**raw, "salary_is_predicted": 1})["salary_is_predicted"] is True


def _garbage(i, rnd):
    pick = lambda *o: rnd.choice(o)
    return {"id": pick(None, "", str(i), i), "title": pick("Data Analyst", "  data   analyst ", "", None, "Data Analyst Intern", "Sr. Data-Analyst"),
            "description": pick(None, "", "Python " * 500, "<script>alert(1)</script> SQL", 12345),
            "created": pick(None, "", "not-a-date", "2026-12-01T00:00:00Z", "2026-12-01"),
            "redirect_url": pick(None, "", "notaurl", f"https://x.test/{i}"), "salary_min": pick(None, "abc", 0, -5, 5e5, "7e5", float("nan")),
            "salary_max": pick(None, 1e6, 10, "x", 1e12), "salary_is_predicted": pick(None, 0, 1, "0", "1", "maybe"),
            "company": pick(None, {}, {"display_name": None}, {"display_name": f"Co{i % 5}"}, "str"),
            "location": pick(None, {}, {"display_name": "Bangalore"}, 5)}


def test_pipeline_survives_garbage_postings(fake, jobs):
    rnd = random.Random(7)
    pool = []
    for i in range(120):
        g = _garbage(i, rnd)
        for k in ("company", "location"):        # Adzuna always sends dicts or omits; keep one hostile shape too
            if isinstance(g[k], (str, int)): g[k] = None
        pool.append(g)
    jobs.provider = staticmethod(lambda d: pool)
    out = G.start(G.build_graph(MemorySaver()), {"role": "Data Analyst", "location": "Bangalore", "expected_salary": "9 LPA"})
    assert out["status"] == "completed"
    b = MarketBrief.model_validate(out["brief"])
    assert verify(out["brief"]) == []                     # even garbage in => a self-consistent, traceable brief out
    assert b.demand.relevant_postings == len(b.analysed_postings)
    assert not any(p.title.lower().endswith("intern") for p in b.analysed_postings)
