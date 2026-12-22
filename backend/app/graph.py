"""Graph assembly + a small runner that handles interrupts/resume by thread_id."""
from __future__ import annotations
import uuid
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command

from . import config as cfg
from . import nodes as N
from .observability import timed
from .state import ScoutState


def build_graph(checkpointer=None):
    g = StateGraph(ScoutState)
    for name, fn in [("intake", N.intake), ("validate_request", N.validate_request), ("clarify", N.clarify),
                     ("plan_search", N.plan_search), ("approve_plan", N.approve_plan), ("search_round", N.search_round),
                     ("process_postings", N.process_postings), ("broaden_search", N.broaden_search),
                     ("prepare_batches", N.prepare_batches), ("analyse_batch", N.analyse_batch),
                     ("aggregate", N.aggregate), ("evaluate_evidence", N.evaluate_evidence), ("write_brief", N.write_brief), ("stop_run", N.stop_run)]:
        g.add_node(name, timed(fn, name))
    g.add_edge(START, "intake")
    g.add_edge("intake", "validate_request")
    g.add_conditional_edges("validate_request", N.route_request, {"clarify": "clarify", "plan_search": "plan_search", "stop": "stop_run"})  # Decision A
    g.add_edge("clarify", "validate_request")                      # re-validate answers (vague answer -> ask again)
    g.add_edge("plan_search", "approve_plan")
    g.add_edge("approve_plan", "search_round")
    g.add_edge("search_round", "process_postings")
    g.add_conditional_edges("process_postings", N.route_postings, {"broaden": "broaden_search", "analyse": "prepare_batches"})  # Decision B
    g.add_edge("broaden_search", "search_round")
    g.add_conditional_edges("prepare_batches", N.fan_out, ["analyse_batch", "aggregate"])   # Send API fan-out
    g.add_edge("analyse_batch", "aggregate")
    g.add_edge("aggregate", "evaluate_evidence")
    g.add_edge("evaluate_evidence", "write_brief")
    g.add_edge("write_brief", END)
    g.add_edge("stop_run", END)
    return g.compile(checkpointer=checkpointer or MemorySaver())


def pending_interrupt(graph, config) -> dict | None:
    for t in graph.get_state(config).tasks:
        for i in t.interrupts:
            return i.value
    return None


def _final(graph, thread_id: str) -> dict:
    config = {"configurable": {"thread_id": thread_id}}
    intr = pending_interrupt(graph, config)
    if intr is not None:
        return {"thread_id": thread_id, "status": "needs_input", "interrupt": intr}
    st = graph.get_state(config).values
    if st.get("stop_reason"):
        return {"thread_id": thread_id, "status": "failed", "reason": st["stop_reason"]}
    return {"thread_id": thread_id, "status": "completed", "brief": st.get("market_brief"), "markdown": st.get("markdown_report"),
            "run_notes": st.get("run_notes", [])}


def _cfg(thread_id: str) -> dict:
    return {"configurable": {"thread_id": thread_id}, "max_concurrency": cfg.MAX_CONCURRENCY}


def run_step(graph, thread_id: str, payload) -> dict:
    """payload = initial input dict, or Command(resume=...). Returns a status dict."""
    graph.invoke(payload, _cfg(thread_id))
    return _final(graph, thread_id)


def stream_step(graph, thread_id: str, payload):
    """Same as run_step but yields a progress event per finished node, then a final result/error event."""
    try:
        for chunk in graph.stream(payload, _cfg(thread_id), stream_mode="updates"):
            for node, upd in chunk.items():
                if node == "__interrupt__":
                    continue
                notes = upd.get("run_notes") if isinstance(upd, dict) else None
                yield {"type": "progress", "node": node, "detail": notes[-1] if notes else ""}
        yield {"type": "result", **_final(graph, thread_id)}
    except Exception as e:           # e.g. missing jobs-API credentials
        yield {"type": "error", "detail": str(e)}


def forget(graph, thread_id: str) -> None:
    """Drop a finished/abandoned run's checkpoints from the in-memory saver (otherwise every run is kept until restart)."""
    try:
        graph.checkpointer.delete_thread(thread_id)
    except Exception:
        pass


def start(graph, request: dict, thread_id: str | None = None) -> dict:
    return run_step(graph, thread_id or str(uuid.uuid4()), request)


def resume(graph, thread_id: str, value) -> dict:
    return run_step(graph, thread_id, Command(resume=value))
