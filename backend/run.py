"""CLI:  python run.py "Engineer" "Texas" --answer "Software Engineer" --out ../samples/ambiguous_request
Prompts interactively for any question that has no pre-supplied --answer."""
import argparse, json, sys
from collections import deque
from pathlib import Path

from app import cache, graph as G


def main():
    for stream in (sys.stdout, sys.stderr):      # Windows consoles/pipes may default to a non-UTF-8 codepage (₹, …)
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("role"); ap.add_argument("location")
    ap.add_argument("--seniority"); ap.add_argument("--work-mode"); ap.add_argument("--currency", help="accepted but not converted: pay is always reported in the local market currency"); ap.add_argument("--expected-salary", help='e.g. "12 LPA" or 120000')
    ap.add_argument("--refresh", action="store_true", help="ignore saved results: fetch fresh Adzuna data and fresh LLM answers (uses more tokens)")
    ap.add_argument("--review-plan", action="store_true", help="enable the 2nd pause (approve/edit search plan)")
    ap.add_argument("--answer", action="append", default=[], help="pre-supplied answer(s), consumed in order")
    ap.add_argument("--out", help="directory to write market_brief.json / .md / clarifications.json")
    a = ap.parse_args()

    g, answers, asked = G.build_graph(), deque(a.answer), []
    try:
        out = _run(g, a, answers, asked)
    except RuntimeError as e:                    # configuration problems (missing keys...) get a readable message, not a traceback
        print(f"\nCannot run: {e}")
        return 2
    return _finish(out, a, asked)


def _run(g, a, answers, asked):
    out = G.start(g, {"role": a.role, "location": a.location, "seniority": a.seniority, "work_mode": a.work_mode,
                      "currency": a.currency, "expected_salary": a.expected_salary, "review_plan": a.review_plan, "refresh": a.refresh})
    while out["status"] == "needs_input":
        intr = out["interrupt"]
        if intr["type"] == "clarification":
            print("\nThe agent needs clarification:")
            vals = []
            for q in intr["questions"]:
                ans = answers.popleft() if answers else input(f"  {q}\n  > ")
                print(f"  Q: {q}\n  A: {ans}")
                asked.append({"question": q, "answer": ans}); vals.append(ans)
            out = G.resume(g, out["thread_id"], vals)
        else:
            print("\nProposed search plan:\n", json.dumps(intr["plan"], indent=2))
            ok = input("Approve? [y/N or JSON edits] ").strip()
            out = G.resume(g, out["thread_id"], {"approved": True} if ok.lower() == "y" else {"plan": json.loads(ok)} if ok.startswith("{") else {"approved": False})
    return out


def _finish(out, a, asked):
    u = cache.usage()
    usage_line = " | ".join(f"{k}: {v['live']} live, {v['cached']} from cache" for k, v in u.items())
    if out["status"] == "failed":
        print("\nRun stopped:", out["reason"])
        return 2
    print(out["markdown"])
    print(f"\nCalls this run (Adzuna = job-API requests, llm = model calls, agent = search decisions): {usage_line}")
    if a.out:
        d = Path(a.out); d.mkdir(parents=True, exist_ok=True)
        (d / "market_brief.json").write_text(json.dumps(out["brief"], indent=2, ensure_ascii=False), encoding="utf-8")
        (d / "market_brief.md").write_text(out["markdown"], encoding="utf-8")
        (d / "clarifications.json").write_text(json.dumps(asked, indent=2, ensure_ascii=False), encoding="utf-8")
        (d / "usage.json").write_text(json.dumps(u, indent=2), encoding="utf-8")
        (d / "run_notes.json").write_text(json.dumps(out["brief"]["run_notes"], indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"\nSaved to {d}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
