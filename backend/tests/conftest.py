import json, re
import pytest
from langchain_core.messages import AIMessage, ToolMessage
from app import llm as llm_mod, adzuna, config
from app.schemas import (BatchSkills, BriefNarrative, PostingSkills, RequestAssessment, SearchPlan)


class FakeStructured:
    def __init__(self, schema, parent): self.schema, self.p = schema, parent

    def invoke(self, messages):
        self.p.calls.append(self.schema.__name__)
        text = "\n".join(str(m.content) for m in messages)
        if self.p.fail_structured.get(self.schema.__name__):
            raise ValueError("malformed output")
        if self.schema is RequestAssessment:
            role = re.search(r"role: '([^']*)'", text).group(1)
            loc = re.search(r"location: '([^']*)'", text).group(1)
            answers = re.findall(r"A: (.*)", text)
            good = [a for a in answers if a.lower() not in ("(no answer)", "idk", "whatever")]
            norm = f"{good[-1]} {role}" if good and role.lower() in ("engineer", "analyst") else role
            amb = role.lower() in ("engineer", "analyst") and not good
            return RequestAssessment(normalized_role=norm, country_code=self.p.country_code, seniority='', is_ambiguous=amb,
                                     questions=["Which type of engineer?"] if amb else [])
        if self.schema is SearchPlan:
            role = re.search(r"role: (.*)", text)
            days = 30
            m = re.search(r'"max_days_old": (\d+)', text)
            if m: days = int(m.group(1)) * 2
            terms = self.p.match_terms
            return SearchPlan(title_variants=[terms[0].title()], title_match_terms=terms, exclude_title_terms=["intern"],
                              locations=["Bangalore"], max_days_old=days, target_postings=30)
        if self.schema is BatchSkills:
            ids = re.findall(r"^ID: (.*)$", text, re.M)
            return BatchSkills(postings=[PostingSkills(id=i, skills=["Postgres", "Python", "Python", "Cobol"]) for i in ids] + [PostingSkills(id="ghost", skills=["Cobol"])])
        if self.schema is BriefNarrative:
            return BriefNarrative(summary="Demand is solid. 999 jobs exist.", suggested_job_title="Not A Candidate")  # ungrounded on purpose
        raise AssertionError(self.schema)


class FakeBound:
    def __init__(self, p): self.p = p
    def invoke(self, messages):
        self.p.bound_calls += 1
        if (any(isinstance(m, ToolMessage) for m in messages) and not self.p.always_call) or self.p.no_tool_calls:
            return AIMessage(content="done")
        prompt = [m for m in messages if m.type == "human"][-1].content
        days = int(re.search(r'"max_days_old": (\d+)', prompt).group(1))
        n = sum(isinstance(m, ToolMessage) for m in messages)
        return AIMessage(content="", tool_calls=[{"name": "search_jobs", "id": f"c{n + 1}", "args": {"keywords": self.p.match_terms[0], "location": "Bangalore", "page": n + 1, "max_days_old": days}}])


class FakeLLM:
    def __init__(self):
        self.calls, self.fail_structured, self.no_tool_calls, self.match_terms = [], {}, False, ["data analyst"]
        self.country_code = ''
        self.bound_calls, self.always_call = 0, False
    def with_structured_output(self, schema): return FakeStructured(schema, self)
    def bind_tools(self, tools): return FakeBound(self)


def make_postings(n, title="Data Analyst", start=0, salary=True, company_mod=7):
    out = []
    for i in range(start, start + n):
        out.append({"id": str(i), "title": title, "description": f"Opening {i}: need Python, SQL and Postgres. <b>Tableau</b> a plus.",
                    "company": {"display_name": f"Co{i % company_mod}"}, "location": {"display_name": "Bangalore"},
                    "created": "2026-12-05T10:00:00Z", "redirect_url": f"https://x.test/job/{i}",
                    "salary_min": 800000 + i * 10000 if salary else None, "salary_max": 1200000 + i * 10000 if salary else None,
                    "salary_is_predicted": "0"})
    return out


@pytest.fixture
def fake(monkeypatch):
    f = FakeLLM()
    monkeypatch.setattr(llm_mod, "get_llm", lambda: f)
    import app.nodes as nodes
    monkeypatch.setattr(nodes, "get_llm", lambda: f)
    monkeypatch.setattr(adzuna.config, "ADZUNA_APP_ID", "x"); monkeypatch.setattr(adzuna.config, "ADZUNA_APP_KEY", "y")
    return f


@pytest.fixture
def jobs(monkeypatch):
    """Patch the Adzuna HTTP layer. Set jobs.pool(days_threshold -> list) to control results."""
    class J:
        calls = []
        provider = staticmethod(lambda days: make_postings(40))
    def fake_fetch(country, what, where, page, max_days_old, **kw):
        J.calls.append((country, what, where, page, max_days_old))
        data = J.provider(max_days_old)
        return {"count": len(data), "results": data[(page - 1) * 50: page * 50]}
    monkeypatch.setattr(adzuna, "fetch_page", fake_fetch)
    J.calls = []
    return J


@pytest.fixture(autouse=True)
def fresh_rate_limits(monkeypatch):
    """Every test starts with generous limits (TestClient always comes from one 'client'); rate-limit tests override them."""
    import app.main as main
    from app.ratelimit import RateLimits
    monkeypatch.setattr(main, "limits", RateLimits(per_ip=1000, global_=1000, max_runs=100, hops=1, hourly=100000))


@pytest.fixture(autouse=True)
def cache_off_by_default(monkeypatch):
    """Tests must not read or write the real disk cache; cache tests switch it on with a temporary directory."""
    from app import config
    monkeypatch.setattr(config, "CACHE_ENABLED", False)
