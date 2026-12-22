"""Measure how many paid calls the disk cache really saves, on YOUR workload, with your real keys.

    python benchmark_usage.py                                   # 3 default requests, each repeated 4 times (12 analyses)
    python benchmark_usage.py --repeats 10 --request "Data Analyst|Bangalore" --request "Software Engineer|Texas"
    request format: "Role|Location"  or  "Role|Location|answer to the clarifying question"

It uses a TEMPORARY empty cache (your real cache is untouched), so the first analysis of each request is cold (all calls live) and later
repeats are warm. The first repeat costs real money/quota; the rest should cost nothing. Report the numbers it prints, with the workload
(how many analyses, how many distinct requests), never a bigger number than you measured."""
import argparse
import sys
import tempfile
from evals.usage_report import summarize

DEFAULTS = ["Data Analyst|Bangalore", "Software Engineer|Bangalore", "Data Analyst|Texas"]


def benchmark(requests: list[str], repeats: int, run_one, snapshot, reset) -> dict:
    """Run every request `repeats` times; returns per-run rows and a summary. `run_one(req_dict)` executes one analysis,
    `snapshot()` returns the cumulative usage dict, `reset()` zeroes it."""
    reset()
    rows, prev = [], snapshot()
    for rep in range(1, repeats + 1):
        for raw in requests:
            parts = [p.strip() for p in raw.split("|")]
            run_one({"role": parts[0], "location": parts[1], "_answer": parts[2] if len(parts) > 2 else None})
            cur = snapshot()
            delta = {k: {t: cur[k][t] - prev[k][t] for t in ("live", "cached")} for k in cur}
            rows.append({"repeat": rep, "request": f"{parts[0]}, {parts[1]}", **delta})
            prev = cur
    return {"rows": rows, "summary": summarize(rows)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--request", action="append", help='"Role|Location" (repeatable)')
    ap.add_argument("--repeats", type=int, default=4)
    a = ap.parse_args()
    from app import cache, config, graph as G
    config.CACHE_DIR, config.CACHE_ENABLED = tempfile.mkdtemp(prefix="usage-bench-"), True
    g = G.build_graph()

    def run_one(req):
        ans = req.pop("_answer")
        out = G.start(g, req)
        while out["status"] == "needs_input":
            qs = out["interrupt"].get("questions", [])
            out = G.resume(g, out["thread_id"], [ans or "Software Engineer"] * len(qs) if qs else {"approved": True})
        if out["status"] != "completed":
            sys.exit(f"analysis failed: {out.get('reason') or out}")

    res = benchmark(a.request or DEFAULTS, a.repeats, run_one, cache.usage, cache.reset_usage)
    print(f"{'#':>2} {'request':32} {'adzuna live/cached':>19} {'llm live/cached':>16} {'agent live/cached':>18}")
    for i, r in enumerate(res["rows"], 1):
        print(f"{i:>2} {r['request'][:32]:32} {r['adzuna']['live']:>9}/{r['adzuna']['cached']:<9} {r['llm']['live']:>7}/{r['llm']['cached']:<8} {r['agent']['live']:>8}/{r['agent']['cached']:<8}")
    s = res["summary"]
    print(f"\n{s['analyses']} analyses over {len(a.request or DEFAULTS)} distinct request(s): {s['total_calls']} calls in total, {s['live_calls']} live, {s['cached_calls']} served from the cache.")
    print(f"Calls avoided by the cache vs an uncached system doing the same work: {s['avoided_pct']}%  (Adzuna {s['by_kind']['adzuna']['avoided_pct']}%, LLM {s['by_kind']['llm']['avoided_pct']}%, agent {s['by_kind']['agent']['avoided_pct']}%)")
    ev = cache.events()
    print(f"Why some Adzuna calls were live: {ev.get('adzuna_empty', 0)} returned no postings (remembered for {config.CACHE_EMPTY_TTL_HOURS:g} h), {ev.get('adzuna_failed', 0)} failed (never cached), {ev.get('adzuna_skipped', 0)} impossible page requests skipped without a call.")


if __name__ == "__main__":
    main()
