"""Second external review: country hints for all markets, role-merge bug, application-level rate limiting."""
import json
import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver
import app.main as main
from app import config, graph as G
from app.markets import COUNTRY_HINTS, guess_country
from app.nodes import merge_role
from app.ratelimit import RateLimits, SlidingWindow, client_ip
from tests.conftest import make_postings


def mk(): return G.build_graph(MemorySaver())


# ================= A. country detection =================
def test_every_supported_market_has_deterministic_hints():
    assert set(COUNTRY_HINTS) == set(config.COUNTRY_CURRENCY)                 # all 17, no more, no fewer
    for code, hints in COUNTRY_HINTS.items():
        assert len(hints) >= (1 if code == "sg" else 3), code                    # Singapore is a city-state
        assert all(guess_country(h) == code for h in hints[:3]), code


@pytest.mark.parametrize("loc,code", [
    ("Bangalore", "in"), ("Bengaluru, Karnataka", "in"), ("Austin, Texas", "us"), ("Texas", "us"), ("New Mexico", "us"), ("Mexico City", "mx"),
    ("Paris, France", "fr"), ("Paris, Texas", "us"), ("Lyon", "fr"), ("Amsterdam", "nl"), ("Vienna, Austria", "at"), ("Madrid", "es"),
    ("Milan, Italy", "it"), ("Warsaw", "pl"), ("São Paulo", "br"), ("Sao Paulo, Brazil", "br"), ("Auckland", "nz"), ("Cape Town", "za"),
    ("Birmingham, Alabama", "us"), ("Birmingham", None), ("Cambridge", None), ("Newcastle", None), ("Tokyo", None), ("Remote", None), ("London, Ontario", "ca"), ("Perth, Scotland", "gb"), ("Perth", "au"),
    ("Berlin", "de"), ("Singapore", "sg"), ("Sydney, Australia", "au"), ("Atlantis", None), ("", None), (None, None),
])
def test_guess_country(loc, code):
    assert guess_country(loc) == code


def test_fallback_path_resolves_non_big_six_markets_without_the_llm(fake, jobs):
    fake.fail_structured["RequestAssessment"] = True                          # LLM validation down: heuristic assessment runs
    jobs.provider = staticmethod(lambda d: make_postings(35))
    out = G.start(mk(), {"role": "Data Analyst", "location": "Amsterdam"})
    assert out["status"] == "completed" and jobs.calls[0][0] == "nl" and out["brief"]["compensation"]["currency"] == "EUR"


def test_location_evidence_outranks_a_conflicting_llm_country_guess(fake, jobs):
    fake.country_code = "us"                                                  # the model wrongly says US for Bangalore
    jobs.provider = staticmethod(lambda d: make_postings(35))
    b = G.start(mk(), {"role": "Data Analyst", "location": "Bangalore"})["brief"]
    assert jobs.calls[0][0] == "in" and any("instead of the model's guess" in a for a in b["run_notes"]["assumptions"])


def test_llm_country_is_still_used_when_location_text_gives_no_evidence(fake, jobs):
    fake.country_code = "fr"
    jobs.provider = staticmethod(lambda d: make_postings(35))
    assert G.start(mk(), {"role": "Data Analyst", "location": "Atlantis"})["status"] == "completed" and jobs.calls[0][0] == "fr"


# ================= B. role merging =================
@pytest.mark.parametrize("role,answer,expected", [
    ("Engineer", "Software Engineer", "Software Engineer"), ("Engineer", "software", "Software Engineer"), ("Engineer", "Civil", "Civil Engineer"),
    ("Senior Engineer", "Civil", "Senior Civil Engineer"), ("Senior Engineer", "Senior Civil Engineer", "Senior Civil Engineer"),
    ("Analyst", "data analyst", "Data Analyst"), ("Engineer", "(no answer)", "Engineer"), ("Engineer", "", "Engineer"),
])
def test_merge_role_never_duplicates_words(role, answer, expected):
    assert merge_role(role, answer) == expected


def test_heuristic_fallback_does_not_produce_software_engineer_engineer(fake, jobs):
    fake.fail_structured["RequestAssessment"] = True
    fake.match_terms = ["software engineer"]
    jobs.provider = staticmethod(lambda d: make_postings(35, title="Software Engineer"))
    g = mk()
    r = G.start(g, {"role": "Engineer", "location": "Texas"}, "h1")
    assert r["status"] == "needs_input"
    r = G.resume(g, "h1", ["Software Engineer"])
    assert r["status"] == "completed" and r["brief"]["role"] == "Software Engineer"


def test_heuristic_fallback_applies_only_the_role_answer_to_the_role(fake, jobs):
    fake.fail_structured["RequestAssessment"] = True
    fake.match_terms = ["civil engineer"]
    jobs.provider = staticmethod(lambda d: make_postings(35, title="Civil Engineer"))
    g = mk()
    G.start(g, {"role": "Senior Engineer", "location": "Texas"}, "h2")
    r = G.resume(g, "h2", ["Civil"])
    assert r["brief"]["role"] == "Senior Civil Engineer"


# ================= C. rate limiting =================
class Clock:
    t = 0.0
    def __call__(self): return self.t


def test_sliding_window_blocks_then_recovers_and_can_be_disabled():
    clk = Clock(); w = SlidingWindow(3, 60, clock=clk)
    assert [w.allow("a")[0] for _ in range(3)] == [True] * 3
    ok, retry = w.allow("a"); assert not ok and 1 <= retry <= 61
    assert w.allow("b")[0]                                                    # other clients unaffected
    clk.t = 61; assert w.allow("a")[0]                                        # window slid
    assert all(SlidingWindow(0).allow("x")[0] for _ in range(100))           # 0 disables


class _Req:
    def __init__(self, xff=None, host="1.2.3.4"):
        self.headers = {"x-forwarded-for": xff} if xff else {}
        self.client = type("C", (), {"host": host})()


def test_client_ip_ignores_forgeable_left_side_of_forwarded_for():
    assert client_ip(_Req("6.6.6.6, 8.8.8.8"), 1) == "8.8.8.8"               # attacker-supplied 6.6.6.6 is ignored
    assert client_ip(_Req("6.6.6.6, 8.8.8.8, 9.9.9.9"), 2) == "8.8.8.8"
    assert client_ip(_Req(None), 1) == "1.2.3.4" and client_ip(_Req("8.8.8.8"), 0) == "1.2.3.4"


def test_http_per_client_limit_returns_429_with_retry_after(monkeypatch):
    monkeypatch.setattr(main, "limits", RateLimits(per_ip=3, global_=1000, max_runs=100, hops=1))
    c = TestClient(main.app); bad = {"role": " ", "location": "x"}
    assert [c.post("/api/runs", json=bad).status_code for _ in range(3)] == [422] * 3
    r = c.post("/api/runs", json=bad)
    assert r.status_code == 429 and int(r.headers["Retry-After"]) >= 1 and "Too many requests" in r.json()["detail"]
    assert c.post("/api/runs", json=bad, headers={"X-Forwarded-For": "9.9.9.9"}).status_code == 422   # another client has its own budget
    assert c.get("/health").status_code == 200 and c.get("/").status_code == 200 and c.get("/api/auth/status").status_code == 200


def test_http_global_limit_applies_across_clients(monkeypatch):
    monkeypatch.setattr(main, "limits", RateLimits(per_ip=1000, global_=2, max_runs=100, hops=1))
    c = TestClient(main.app); bad = {"role": " ", "location": "x"}
    codes = [c.post("/api/runs", json=bad, headers={"X-Forwarded-For": f"7.7.7.{i}"}).status_code for i in range(3)]
    assert codes == [422, 422, 429]


def test_rate_limit_runs_before_the_access_code_so_guessing_is_throttled(monkeypatch):
    monkeypatch.setattr(config, "ACCESS_CODE", "s3cret")
    monkeypatch.setattr(main, "limits", RateLimits(per_ip=2, global_=1000, max_runs=100, hops=1))
    c = TestClient(main.app)
    codes = [c.post("/api/auth/check", headers={"X-Access-Code": f"guess{i}"}).status_code for i in range(3)]
    assert codes == [401, 401, 429]


def test_concurrency_gate_rejects_when_full_and_always_releases(fake, jobs, monkeypatch):
    jobs.provider = staticmethod(lambda d: make_postings(35))
    lim = RateLimits(per_ip=1000, global_=1000, max_runs=1, hops=1)
    monkeypatch.setattr(main, "limits", lim)
    c = TestClient(main.app); body = {"role": "Data Analyst", "location": "Bangalore"}
    assert lim.gate.acquire()                                                 # another run is in progress
    assert c.post("/api/runs", json=body).status_code == 429
    assert c.post("/api/runs/stream", json=body).status_code == 429
    lim.gate.release()
    assert c.post("/api/runs", json=body).json()["status"] == "completed" and lim.gate.active == 0
    ev = [json.loads(x) for x in c.post("/api/runs/stream", json=body).text.splitlines()]
    assert ev[-1]["status"] == "completed" and lim.gate.active == 0           # streaming also releases its slot


def test_gate_released_even_when_the_run_fails(fake, monkeypatch):
    from app import adzuna
    monkeypatch.setattr(adzuna.config, "ADZUNA_APP_ID", "")                  # forces the fatal credentials error
    lim = RateLimits(per_ip=1000, global_=1000, max_runs=1, hops=1); monkeypatch.setattr(main, "limits", lim)
    c = TestClient(main.app)
    assert c.post("/api/runs", json={"role": "Data Analyst", "location": "Bangalore"}).status_code == 502
    assert lim.gate.active == 0
    ev = [json.loads(x) for x in c.post("/api/runs/stream", json={"role": "Data Analyst", "location": "Bangalore"}).text.splitlines()]
    assert ev[-1]["type"] == "error" and lim.gate.active == 0


# ================= ported from the independent second implementation =================
@pytest.mark.parametrize("loc,code", [
    ("München", "de"), ("Wien, Österreich", "at"), ("Kraków", "pl"), ("São Paulo", "br"), ("Zürich", None),
    ("Austin, TX", "us"), ("Manchester, England", "gb"), ("The Hague", "nl"), ("Albuquerque, New Mexico", "us"),
    ("Austria", "at"), ("Australia", "au"), ("Johannesburg, South Africa", "za"), ("Marina Bay", None), ("Springfield", None),
])
def test_guess_country_is_accent_insensitive_and_asks_instead_of_guessing(loc, code):
    assert guess_country(loc) == code


def test_collapse_repeats_and_extra_role_merges():
    from app.nodes import _collapse_repeats
    assert _collapse_repeats("Software Engineer engineer") == "Software Engineer" and _collapse_repeats("Data Data Analyst") == "Data Analyst"
    assert merge_role("Engineer", "Software Engineering") == "Software Engineering"
    assert merge_role("Analyst", "Data Analysts") == "Data Analysts"
    assert merge_role("Developer", "Backend") == "Backend Developer"
    assert merge_role("Senior Engineer", "Software") == "Senior Software Engineer"


def test_llm_returned_duplicate_role_is_collapsed(fake, jobs):
    fake.match_terms = ["software engineer"]
    jobs.provider = staticmethod(lambda d: make_postings(35, title="Software Engineer"))
    out = G.start(mk(), {"role": "Software Engineer Engineer", "location": "Texas"})
    assert out["status"] == "completed" and out["brief"]["role"] == "Software Engineer"


def test_fallback_keeps_role_and_country_answers_apart(fake, jobs):
    fake.fail_structured["RequestAssessment"] = True
    fake.match_terms = ["software engineer"]
    jobs.provider = staticmethod(lambda d: make_postings(35, title="Software Engineer"))
    g = mk()
    r = G.start(g, {"role": "Engineer", "location": "Springfield"}, "ra")          # unhinted place: asks the role type AND the country
    qs = r["interrupt"]["questions"]
    assert len(qs) == 2 and "country" in qs[1].lower()
    out = G.resume(g, "ra", ["Software Engineer", "USA"])
    assert out["status"] == "completed" and out["brief"]["role"] == "Software Engineer"      # 'USA' did not leak into the title
    assert jobs.calls[0][0] == "us"                                                           # ...and it was used as the market


def test_users_country_answer_resolves_the_market_even_when_the_llm_works(fake, jobs):
    jobs.provider = staticmethod(lambda d: make_postings(35))
    g = mk()
    r = G.start(g, {"role": "Data Analyst", "location": "Springfield"}, "rb")
    assert r["status"] == "needs_input" and "country" in r["interrupt"]["questions"][0].lower()
    assert G.resume(g, "rb", ["United States"])["status"] == "completed" and jobs.calls[0][0] == "us"


# ================= hourly spend cap =================
def test_hourly_budget_caps_new_runs_only(fake, jobs, monkeypatch):
    jobs.provider = staticmethod(lambda d: make_postings(35))
    monkeypatch.setattr(main, "limits", RateLimits(per_ip=1000, global_=1000, max_runs=100, hops=1, hourly=2))
    c = TestClient(main.app); ok = {"role": "Data Analyst", "location": "Bangalore"}
    assert c.post("/api/runs", json={"role": " ", "location": "x"}).status_code == 422         # invalid input costs nothing
    assert c.post("/api/runs", json=ok).status_code == 200
    first = c.post("/api/runs", json={"role": "Engineer", "location": "Texas"}).json()          # 2nd new run: pauses for a question
    assert first["status"] == "needs_input"
    r = c.post("/api/runs", json=ok)                                                            # 3rd new run: over budget
    assert r.status_code == 429 and "hourly limit" in r.json()["detail"] and "Retry-After" in r.headers
    assert c.post("/api/runs/stream", json=ok).status_code == 429
    resumed = c.post(f"/api/runs/{first['thread_id']}/resume", json={"value": ["Software"]})     # resuming an existing run is not a new run
    assert resumed.status_code == 200


def test_hourly_budget_can_be_disabled_and_is_not_defeated_by_a_faked_ip(fake, jobs, monkeypatch):
    jobs.provider = staticmethod(lambda d: make_postings(35))
    monkeypatch.setattr(main, "limits", RateLimits(per_ip=1000, global_=1000, max_runs=100, hops=1, hourly=2))
    c = TestClient(main.app); ok = {"role": "Data Analyst", "location": "Bangalore"}
    codes = [c.post("/api/runs", json=ok, headers={"X-Forwarded-For": f"5.5.5.{i}"}).status_code for i in range(3)]
    assert codes == [200, 200, 429]                                                              # new "client" each time, same budget
    monkeypatch.setattr(main, "limits", RateLimits(per_ip=1000, global_=1000, max_runs=100, hops=1, hourly=0))
    assert all(c.post("/api/runs", json=ok).status_code == 200 for _ in range(3))


def test_faked_forwarded_for_does_not_give_a_fresh_per_client_bucket(monkeypatch):
    monkeypatch.setattr(main, "limits", RateLimits(per_ip=2, global_=1000, max_runs=100, hops=1, hourly=100000))
    c = TestClient(main.app); bad = {"role": " ", "location": "x"}
    # the platform proxy appends the REAL client on the right; the caller rotates the forgeable left-hand entry
    codes = [c.post("/api/runs", json=bad, headers={"X-Forwarded-For": f"10.0.0.{i}, 8.8.8.8"}).status_code for i in range(3)]
    assert codes == [422, 422, 429]
