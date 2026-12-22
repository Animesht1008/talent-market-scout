import copy
from app import graph as G
from evals.verify_brief import verify
from langgraph.checkpoint.memory import MemorySaver
from tests.conftest import make_postings


def test_generated_brief_is_fully_reproducible_and_tampering_is_caught(fake, jobs):
    jobs.provider = staticmethod(lambda d: make_postings(40))
    b = G.start(G.build_graph(MemorySaver()), {"role": "Data Analyst", "location": "Bangalore"})["brief"]
    assert verify(b) == []
    t = copy.deepcopy(b); t["compensation"]["median"] += 1
    t["skills"][0]["pct"] = 12.3
    t["insights"][0]["evidence"][0]["posting_id"] = "ghost"
    probs = verify(t)
    assert any("median" in p for p in probs) and any("pct" in p for p in probs) and any("ghost" in p for p in probs)
