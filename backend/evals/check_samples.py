"""Gate for the two REQUIRED sample runs. Fails (exit 1) when they are missing, incomplete, not what the assignment
asked for, or not fully traceable.   Usage: python evals/check_samples.py ../samples"""
import json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from evals.verify_brief import verify

FILES = ("market_brief.json", "market_brief.md", "clarifications.json", "run_notes.json")


def check(root) -> list[str]:
    root, bad = Path(root), []
    for name, role_kw, loc_kw, must_ask in (("clear_request", "analyst", "bangalore", False), ("ambiguous_request", "engineer", "texas", True)):
        d = root / name
        missing = [f for f in FILES if not (d / f).is_file()]
        if missing:
            bad.append(f"{name}: missing {', '.join(missing)} (generate with: python generate_samples.py)")
            continue
        brief = json.loads((d / "market_brief.json").read_text(encoding="utf-8"))
        asked = json.loads((d / "clarifications.json").read_text(encoding="utf-8"))
        if role_kw not in brief["role"].lower() or loc_kw not in brief["location"].lower():
            bad.append(f"{name}: brief is for '{brief['role']}, {brief['location']}', expected a {role_kw} in {loc_kw}")
        if must_ask and not asked:
            bad.append(f"{name}: no clarification questions recorded: the ambiguous request must trigger the pause")
        if not must_ask and asked:
            bad.append(f"{name}: the clear request should go straight through but {len(asked)} question(s) were asked")
        if brief["demand"]["relevant_postings"] == 0:
            bad.append(f"{name}: brief has 0 relevant postings (was the run made with real Adzuna keys?)")
        bad += [f"{name}: {p}" for p in verify(brief)]
    return bad


if __name__ == "__main__":
    problems = check(sys.argv[1] if len(sys.argv) > 1 else "../samples")
    print("OK: both required sample runs are present, correct and traceable" if not problems else "\n".join("FAIL: " + p for p in problems))
    sys.exit(1 if problems else 0)
