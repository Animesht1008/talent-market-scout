"""Run the REAL app with a FAKE LLM and FAKE (invented) job postings: no keys, no network, no cost.
Use it to rehearse the UI or to run frontend/tests/e2e_fake.test.js.

    python tests/fake_backend.py 8010        ->  http://127.0.0.1:8010

EVERYTHING IT SHOWS IS INVENTED. Never use it for real research; the disk cache and the abuse limits are switched off here."""
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.conftest import FakeLLM, make_postings               # noqa: E402
from langchain_core.messages import AIMessage, ToolMessage      # noqa: E402
from app import adzuna, config, llm as llm_mod, nodes, ratelimit  # noqa: E402
from app.schemas import SearchPlan                               # noqa: E402

config.CACHE_ENABLED = False                                    # never write invented results into a real cache
config.CACHE_DIR = tempfile.mkdtemp(prefix="fake-backend-cache-")
config.ADZUNA_APP_ID = config.ADZUNA_APP_KEY = "fake"


class DynamicFake(FakeLLM):
    """Like the test fake, but follows whatever role/location the request contains (titles are generated from the query)."""
    def with_structured_output(self, schema):
        parent = super().with_structured_output(schema)

        class Wrapper:
            def invoke(_, messages):
                text = "\n".join(str(m.content) for m in messages)
                if schema is SearchPlan:
                    role = re.search(r"role: (.*)", text).group(1).strip().lower()
                    loc = re.search(r"location: (.*)", text).group(1).strip()
                    return SearchPlan(title_variants=[role.title()], title_match_terms=[role], exclude_title_terms=["intern"], locations=[loc],
                                      max_days_old=30, target_postings=30)
                return parent.invoke(messages)
        return Wrapper()

    def bind_tools(self, tools):
        class Bound:
            def invoke(_, messages):
                if any(isinstance(m, ToolMessage) for m in messages):
                    return AIMessage(content="done")
                prompt = [m for m in messages if m.type == "human"][-1].content
                what = re.search(r'"title_variants": \["([^"]+)"', prompt).group(1)
                where = re.search(r'"locations": \["([^"]+)"', prompt).group(1)
                days = int(re.search(r'"max_days_old": (\d+)', prompt).group(1))
                return AIMessage(content="", tool_calls=[{"name": "search_jobs", "id": "c1", "args": {"keywords": what, "location": where, "max_days_old": days}}])
        return Bound()


fake = DynamicFake()
llm_mod.get_llm = lambda: fake
nodes.get_llm = lambda: fake
adzuna.fetch_page = lambda country, what, where, page, max_days_old, **kw: {"count": 45, "results": make_postings(45, title=what.title())}
ratelimit.config.RATE_LIMIT_PER_MIN = ratelimit.config.GLOBAL_RATE_LIMIT_PER_MIN = ratelimit.config.MAX_RUNS_PER_HOUR = 0

from app import main  # noqa: E402  (imported after the patches so the app picks them up)

if __name__ == "__main__":
    import uvicorn
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8010
    print(f"\n*** FAKE BACKEND on http://127.0.0.1:{port}: invented postings, fake LLM, no cost. Not for real research. ***\n")
    uvicorn.run(main.app, host="127.0.0.1", port=port, log_level="warning")
