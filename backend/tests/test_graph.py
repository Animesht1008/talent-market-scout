import pytest
from langgraph.checkpoint.memory import MemorySaver
from app import config, graph as G
from app.schemas import MarketBrief
from tests.conftest import make_postings


def mk(): return G.build_graph(MemorySaver())


def test_clear_request_skips_pause_and_produces_valid_brief(fake, jobs):
    jobs.provider = staticmethod(lambda d: make_postings(40))
    out = G.start(mk(), {"role": "Data Analyst", "location": "Bangalore, India"})
    assert out["status"] == "completed"
    b = MarketBrief.model_validate(out["brief"])
    assert b.demand.relevant_postings == 40 and b.run_notes.questions_asked == []
    assert b.compensation.postings_with_valid_salary == 40
    assert {s.skill for s in b.skills} >= {"Python", "PostgreSQL"}
    assert [s for s in b.skills if s.skill == "Python"][0].pct == 100.0      # once per posting, not 3x
    assert "Cobol" not in {s.skill for s in b.skills}                         # LLM skill absent from the text is dropped
    assert b.hiring_outlook.classification in ("Favourable", "Competitive", "Hard to fill")
    assert all(i.confidence in ("High", "Medium", "Low") for i in b.insights)
    assert "999" not in b.summary                                             # ungrounded LLM summary rejected
    assert b.recommendations.suggested_job_title in ("Data Analyst",)         # invalid title rejected
    assert "# Talent Market Brief" in out["markdown"]
    assert jobs.calls[0][0] == "in"                                           # country routed correctly
    assert b.run_notes.search_rounds == 1


def test_ambiguous_request_pauses_then_resumes_on_same_thread(fake, jobs):
    fake.match_terms = ["software engineer"]
    jobs.provider = staticmethod(lambda d: make_postings(35, title="Software Engineer"))
    g = mk()
    r1 = G.start(g, {"role": "Engineer", "location": "Texas"}, "t1")
    assert r1["status"] == "needs_input" and r1["interrupt"]["type"] == "clarification"
    assert 1 <= len(r1["interrupt"]["questions"]) <= 3
    assert jobs.calls == []                                                   # nothing fetched before the answer
    r2 = G.resume(g, "t1", ["Software"])
    assert r2["status"] == "completed"
    b = MarketBrief.model_validate(r2["brief"])
    assert b.role == "Software Engineer" and b.run_notes.answers_given == ["Software"]
    assert jobs.calls[0][0] == "us"


def test_vague_answer_is_reasked_then_bounded(fake, jobs):
    fake.match_terms = ["engineer"]
    jobs.provider = staticmethod(lambda d: make_postings(35, title="Engineer"))
    g = mk()
    assert G.start(g, {"role": "Engineer", "location": "Texas"}, "t2")["status"] == "needs_input"
    r = G.resume(g, "t2", ["idk"])
    assert r["status"] == "needs_input"                                       # asked again
    r = G.resume(g, "t2", ["whatever"])
    assert r["status"] == "completed"                                         # budget exhausted -> proceeds
    assert any("Clarification limit" in a for a in r["brief"]["run_notes"]["assumptions"])


def test_broadening_at_most_twice_then_continue_with_small_sample(fake, jobs):
    jobs.provider = staticmethod(lambda d: make_postings(5))                  # never reaches target 30
    out = G.start(mk(), {"role": "Data Analyst", "location": "Bangalore"})
    b = out["brief"]
    assert b["run_notes"]["search_rounds"] == 3 and len(jobs.calls) == 3      # 1 initial + 2 broadened
    assert b["run_notes"]["postings_relevant"] == 5
    assert all(i["confidence"] == "Low" for i in b["insights"] if "relevant postings" in i["finding"])
    assert any("Only 5 relevant" in x for x in b["run_notes"]["limitations"])


def test_broadening_stops_as_soon_as_enough(fake, jobs):
    jobs.provider = staticmethod(lambda d: make_postings(5) if d <= 30 else make_postings(45))
    out = G.start(mk(), {"role": "Data Analyst", "location": "Bangalore"})
    assert out["brief"]["run_notes"]["search_rounds"] == 2


def test_more_than_200_postings_are_batched_without_double_counting(fake, jobs, monkeypatch):
    monkeypatch.setattr(config, "BATCH_SIZE", 40)
    pool = make_postings(130) + make_postings(130, start=100)                 # ids 100-129 duplicated across pages
    jobs.provider = staticmethod(lambda d: pool)
    monkeypatch.setattr(config, "TARGET_POSTINGS", 1000)                      # force all rounds
    out = G.start(mk(), {"role": "Data Analyst", "location": "Bangalore"})
    b = out["brief"]
    # fake_fetch returns max 50/page and the tool asks page 1 only -> 50 unique; test batching directly below
    assert b["run_notes"]["postings_relevant"] == 50 and b["run_notes"]["batches"] == 2


def test_batching_250_direct(fake, monkeypatch):
    from app import nodes
    monkeypatch.setattr(config, "BATCH_SIZE", 50)
    posts = [nodes.P.normalize_posting(p) for p in make_postings(250, company_mod=25)]
    st = {"relevant_postings": posts}
    st.update(nodes.prepare_batches(st))
    assert [len(b) for b in st["batches"]] == [50] * 5
    sends = nodes.fan_out(st)
    assert len(sends) == 5
    st["batch_results"] = [nodes.analyse_batch(s.arg)["batch_results"][0] for s in sends]
    st.update(nodes.aggregate(st))
    py = [s for s in st["skills"] if s["skill"] == "Python"][0]
    assert py["postings"] == 250 and py["pct"] == 100.0 and st["demand"]["unique_employers"] == 25


def test_empty_api_response_does_not_crash(fake, jobs):
    jobs.provider = staticmethod(lambda d: [])
    out = G.start(mk(), {"role": "Data Analyst", "location": "Bangalore"})
    b = MarketBrief.model_validate(out["brief"])
    assert b.demand.relevant_postings == 0 and b.insights[0].confidence == "Low"
    assert b.compensation.median is None and b.recommendations.salary_min is None


def test_no_salary_data(fake, jobs):
    jobs.provider = staticmethod(lambda d: make_postings(40, salary=False))
    b = G.start(mk(), {"role": "Data Analyst", "location": "Bangalore"})["brief"]
    assert b["compensation"]["disclosure_rate_pct"] == 0.0 and b["recommendations"]["salary_min"] is None
    assert any("insufficient" in i["finding"] for i in b["insights"])


def test_llm_failures_fall_back_gracefully(fake, jobs):
    for s in ("RequestAssessment", "SearchPlan", "BatchSkills", "BriefNarrative"):
        fake.fail_structured[s] = True
    fake.match_terms = ["data analyst"]
    jobs.provider = staticmethod(lambda d: make_postings(40))
    out = G.start(mk(), {"role": "Data Analyst", "location": "Bangalore"})
    assert out["status"] == "completed"
    assert {s["skill"] for s in out["brief"]["skills"]} >= {"Python", "SQL"}   # dictionary fallback


def test_llm_makes_no_tool_calls_falls_back_to_direct_fetch(fake, jobs):
    fake.no_tool_calls = True
    out = G.start(mk(), {"role": "Data Analyst", "location": "Bangalore"})
    assert out["status"] == "completed" and len(jobs.calls) >= 1


def test_api_rate_limit_error_is_reported_not_raised(fake, monkeypatch):
    from app import adzuna
    def boom(*a, **k): raise RuntimeError("Adzuna failed after 3 attempts (HTTP 429)")
    monkeypatch.setattr(adzuna, "fetch_page", boom)
    out = G.start(mk(), {"role": "Data Analyst", "location": "Bangalore"})
    assert out["status"] == "completed" and out["brief"]["run_notes"]["errors"]


def test_missing_credentials_fail_loudly(fake, monkeypatch):
    from app import adzuna
    monkeypatch.setattr(adzuna.config, "ADZUNA_APP_ID", "")
    with pytest.raises(RuntimeError, match="Jobs API unavailable"):
        G.start(mk(), {"role": "Data Analyst", "location": "Bangalore"})


def test_plan_approval_second_pause_with_edit(fake, jobs):
    jobs.provider = staticmethod(lambda d: make_postings(40))
    g = mk()
    r = G.start(g, {"role": "Data Analyst", "location": "Bangalore", "review_plan": True}, "t3")
    assert r["status"] == "needs_input" and r["interrupt"]["type"] == "plan_approval" and jobs.calls == []
    r = G.resume(g, "t3", {"plan": {"max_days_old": 14}})
    assert r["status"] == "completed" and r["brief"]["run_notes"]["search_plan"]["max_days_old"] == 14


def test_resume_survives_new_graph_object_with_same_checkpointer(fake, jobs):
    cp = MemorySaver()
    G.start(G.build_graph(cp), {"role": "Engineer", "location": "Texas"}, "t4")
    fake.match_terms = ["software engineer"]
    jobs.provider = staticmethod(lambda d: make_postings(35, title="Software Engineer"))
    assert G.resume(G.build_graph(cp), "t4", ["Software"])["status"] == "completed"


def test_routing_functions():
    from app import nodes
    assert nodes.route_request({"needs_clarification": True}) == "clarify"
    assert nodes.route_request({"needs_clarification": False}) == "plan_search"
    plan = {"target_postings": 30}
    assert nodes.route_postings({"relevant_postings": [1] * 30, "search_plan": plan, "search_attempt": 1}) == "analyse"
    assert nodes.route_postings({"relevant_postings": [], "search_plan": plan, "search_attempt": 1}) == "broaden"
    assert nodes.route_postings({"relevant_postings": [], "search_plan": plan, "search_attempt": 2}) == "broaden"
    assert nodes.route_postings({"relevant_postings": [], "search_plan": plan, "search_attempt": 3}) == "analyse"


def test_brief_is_fully_traceable_and_seniority_aware(fake, jobs):
    posts = make_postings(20, title="Senior Data Analyst") + make_postings(20, title="Data Analyst", start=100)
    jobs.provider = staticmethod(lambda d: posts)
    out = G.start(mk(), {"role": "Data Analyst", "location": "Bangalore", "seniority": "5+ years"})
    b = MarketBrief.model_validate(out["brief"])
    assert len(b.analysed_postings) == b.demand.relevant_postings == b.run_notes.postings_analysed   # appendix == sample
    py = [s for s in b.skills if s.skill == "Python"][0]
    assert len(py.posting_ids) == py.postings and set(py.posting_ids) <= {p.id for p in b.analysed_postings}
    assert b.seniority.requested_level == "Senior" and b.seniority.requested_level_postings == b.seniority.distribution["Senior"]
    assert any("Senior-level" in i.finding for i in b.insights)
    assert "Senior-level postings" in b.recommendations.salary_note or "Senior-level" in b.recommendations.salary_note
    assert b.generated_at and "analysed_postings" in out["markdown"]
    assert any("top 3 account for" in i.finding for i in b.insights)


def test_fallback_model_used_when_primary_keeps_failing(fake, monkeypatch):
    from app import llm as L, config as C
    from app.schemas import BriefNarrative
    class Good:
        def with_structured_output(self, s):
            class R:
                def invoke(_, m): return BriefNarrative(summary="ok", suggested_job_title="x")
            return R()
    fake.fail_structured["BriefNarrative"] = True
    monkeypatch.setattr(C, "LLM_FALLBACK_MODEL", "fake:model")
    monkeypatch.setattr(L, "get_fallback_llm", lambda: Good())
    out = L.structured_call(BriefNarrative, [], retries=1)
    assert out.summary == "ok" and fake.calls.count("BriefNarrative") == 2        # primary retried, then fallback


def test_expected_salary_is_benchmarked_and_feeds_outlook(fake, jobs):
    jobs.provider = staticmethod(lambda d: make_postings(40))        # salary midpoints ~1.0M-1.4M INR
    low = G.start(mk(), {"role": "Data Analyst", "location": "Bangalore", "expected_salary": "6 LPA"})["brief"]
    assert low["expected_salary"] == 600000
    f = [i for i in low["insights"] if i["finding"].startswith("Expected salary")][0]
    assert "below market" in f["finding"] and any("expected salary" in s for s in low["hiring_outlook"]["signals"])
    mid = G.start(mk(), {"role": "Data Analyst", "location": "Bangalore", "expected_salary": "12 LPA"})["brief"]
    assert "within the middle 50%" in [i for i in mid["insights"] if i["finding"].startswith("Expected salary")][0]["finding"]
    junk = G.start(mk(), {"role": "Data Analyst", "location": "Bangalore", "expected_salary": "negotiable"})["brief"]
    assert junk["expected_salary"] is None and any("Could not interpret" in a for a in junk["run_notes"]["assumptions"])
    bare = G.start(mk(), {"role": "Data Analyst", "location": "Bangalore", "expected_salary": "12"})["brief"]
    assert bare["expected_salary"] == 1_200_000                       # bare number < 1000 in INR read as LPA
