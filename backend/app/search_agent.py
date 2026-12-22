"""ReAct-style search subgraph: LLM (with the @tool bound via bind_tools) <-> ToolNode.
A fresh subgraph run per search round keeps each round's message history isolated."""
import json

from langchain_core.messages import ToolMessage, message_to_dict, messages_from_dict
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode

from . import cache, config


def build_search_graph(tools: list, llm, refresh: bool = False):
    bound = llm.bind_tools(tools)

    def agent(state: MessagesState):
        msgs = state["messages"]
        key = cache.make_key("agent", config.LLM_MODEL, [(m.type, str(m.content), getattr(m, "tool_calls", None)) for m in msgs])
        if not refresh and (hit := cache.get("agent", key)):                  # same conversation seen before: reuse the model's decision
            try:
                saved = messages_from_dict([json.loads(hit)])[0]
                cache.note_call("agent", True)                                # counted as saved only if the entry was really usable
                return {"messages": [saved]}
            except Exception:
                pass
        cache.note_call("agent", False)
        out = bound.invoke(msgs)
        if getattr(out, "tool_calls", None) or str(out.content).strip():
            cache.put("agent", key, json.dumps(message_to_dict(out), default=str))
        return {"messages": [out]}

    def should_continue(state: MessagesState) -> str:
        last = state["messages"][-1]
        used = sum(isinstance(m, ToolMessage) for m in state["messages"])
        if getattr(last, "tool_calls", None) and used < config.MAX_TOOL_CALLS_PER_ROUND:
            return "tools"
        return END

    g = StateGraph(MessagesState)
    g.add_node("agent", agent)
    g.add_node("tools", ToolNode(tools))
    g.add_edge(START, "agent")
    g.add_conditional_edges("agent", should_continue, {"tools": "tools", END: END})
    g.add_edge("tools", "agent")
    return g.compile()
