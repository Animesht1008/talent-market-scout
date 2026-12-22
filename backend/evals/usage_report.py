"""Summarise measured call usage (the usage.json files that `run.py --out` writes) into the percentages you can quote.
    python evals/usage_report.py ../samples/clear_request ../samples/ambiguous_request
"cached" = calls that did NOT have to be paid for because the disk cache answered them. Against an uncached system doing the same
analyses every one of those calls would have been live, so avoided % = cached / (live + cached)."""
import json
import sys
from pathlib import Path

KINDS = ("adzuna", "llm", "agent")


def summarize(usages: list[dict]) -> dict:
    tot = {k: {"live": 0, "cached": 0} for k in KINDS}
    for u in usages:
        for k in KINDS:
            tot[k]["live"] += u.get(k, {}).get("live", 0)
            tot[k]["cached"] += u.get(k, {}).get("cached", 0)
    out = {"analyses": len(usages), "by_kind": {}}
    live = cached = 0
    for k, v in tot.items():
        n = v["live"] + v["cached"]
        out["by_kind"][k] = {**v, "total": n, "avoided_pct": round(100 * v["cached"] / n, 1) if n else 0.0}
        live += v["live"]; cached += v["cached"]
    out["live_calls"], out["cached_calls"], out["total_calls"] = live, cached, live + cached
    out["avoided_pct"] = round(100 * cached / (live + cached), 1) if live + cached else 0.0
    out["avg_live_calls_per_analysis"] = round(live / len(usages), 2) if usages else 0.0
    out["avg_live_adzuna_per_analysis"] = round(tot["adzuna"]["live"] / len(usages), 2) if usages else 0.0
    return out


def main(paths: list[str]) -> int:
    files = []
    for p in map(Path, paths):
        files += sorted(p.glob("**/usage.json")) if p.is_dir() else [p]
    if not files:
        print("no usage.json files found (run.py --out writes one next to each brief)")
        return 1
    s = summarize([json.loads(f.read_text(encoding="utf-8")) for f in files])
    print(f"{s['analyses']} analysis run(s): {s['total_calls']} calls, {s['live_calls']} live, {s['cached_calls']} served from cache ({s['avoided_pct']}% avoided)")
    for k, v in s["by_kind"].items():
        print(f"  {k:7} live {v['live']:3}  cached {v['cached']:3}  avoided {v['avoided_pct']}%")
    print(f"  average live calls per analysis: {s['avg_live_calls_per_analysis']} (Adzuna: {s['avg_live_adzuna_per_analysis']})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
