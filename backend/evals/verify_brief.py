"""Re-derive the figures and rule-based judgements in a saved brief from its own `analysed_postings` appendix.

Usage:  python evals/verify_brief.py ../samples/clear_request/market_brief.json
Exit code 1 if anything cannot be reproduced.

Verified: relevant/employer counts, top-employer names AND counts, employer-evidence coverage, recency stats,
salary statistics and disclosure rate, skill counts/percentages/posting IDs, seniority mix, the confidence tag of each
insight (re-applying the documented thresholds to the recomputed numbers), the hiring-outlook classification and signals,
recommendation consistency (top skills, salary band, job title), and that every evidence ID exists in the appendix.
Not verifiable offline: relevance of a title to the plan, or the wording of the LLM-written summary."""
import json, statistics, sys
from collections import Counter
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))     # allow `python evals/verify_brief.py` from backend/
from app import processing as P                                   # the same documented thresholds the pipeline uses


def _quart(vals):
    vals = sorted(vals)
    if not vals:
        return None, None, None
    if len(vals) == 1:
        return round(vals[0]), round(vals[0]), round(vals[0])
    q = statistics.quantiles(vals, n=4, method="inclusive")
    return round(q[0]), round(statistics.median(vals)), round(q[2])


def verify(b: dict) -> list[str]:
    bad, ap = [], b.get("analysed_postings", [])
    ids, n = {x["id"] for x in ap}, len(ap)
    chk = lambda ok, msg: None if ok else bad.append(msg)
    d, c, rn = b["demand"], b["compensation"], b["run_notes"]

    # ---- demand
    chk(d["relevant_postings"] == n and rn["postings_relevant"] == n and rn["postings_analysed"] == n, "relevant/analysed counts differ from appendix size")
    emp = Counter(x["company"] for x in ap if x.get("company"))
    chk(d["unique_employers"] == len(emp), "unique_employers mismatch")
    chk(sorted(k for _, k in d["top_employers"]) == sorted(k for _, k in emp.most_common(5)), "top_employers counts are not the true top counts")
    for name, k in d["top_employers"]:
        chk(emp.get(name) == k, f"top employer '{name}': listed {k}, appendix has {emp.get(name)}")
    # ---- recency (ages relative to generated_at; tolerance for the seconds between fetch and report)
    gen = datetime.fromisoformat(b["generated_at"]) if b.get("generated_at") else None
    if gen:
        ages = []
        for x in ap:
            if x.get("created"):
                cr = datetime.fromisoformat(x["created"])
                ages.append(max(0.0, (gen - cr).total_seconds() / 86400))
        if ages:
            chk(abs(d["median_age_days"] - statistics.median(ages)) <= 0.1, "median_age_days mismatch")
            for lim, key in ((7, "posted_last_7_days"), (14, "posted_last_14_days")):
                lo, hi = sum(a <= lim - 0.02 for a in ages), sum(a <= lim + 0.02 for a in ages)
                chk(lo <= d[key] <= hi, f"{key} mismatch")
    # ---- compensation
    sal = sorted(x["salary_annual_mid"] for x in ap if x.get("salary_status") == "valid" and x.get("salary_annual_mid") is not None)
    nv = len(sal)
    chk(c["postings_with_valid_salary"] == nv, "valid salary count mismatch")
    chk(c["disclosure_rate_pct"] == (round(100 * nv / n, 1) if n else 0.0), "disclosure rate mismatch")
    p25, med, p75 = _quart(sal)
    if sal:
        chk(c["median"] == med and (c["p25"], c["p75"]) == (p25, p75), "median/P25/P75 mismatch")
        chk((c["min"], c["max"]) == (round(sal[0]), round(sal[-1])), "min/max mismatch")
    # ---- skills
    for s in b["skills"]:
        chk(len(s["posting_ids"]) == s["postings"], f"skill {s['skill']}: posting_ids != postings")
        chk(set(s["posting_ids"]) <= ids, f"skill {s['skill']}: unknown posting id")
        chk(s["pct"] == (round(100 * s["postings"] / n, 1) if n else 0), f"skill {s['skill']}: pct mismatch")
    chk([s["postings"] for s in b["skills"]] == sorted((s["postings"] for s in b["skills"]), reverse=True), "skills not ordered by frequency")
    # ---- seniority
    sn = b.get("seniority", {})
    if sn.get("distribution") is not None and ap:
        chk(sn["distribution"] == dict(Counter(x["level"] for x in ap)), "seniority distribution mismatch")
        if sn.get("requested_level"):
            chk(sn["requested_level_postings"] == sum(x["level"] == sn["requested_level"] for x in ap), "requested-level posting count mismatch")
    lvl_sal = sorted(x["salary_annual_mid"] for x in ap if sn.get("requested_level") and x["level"] == sn.get("requested_level")
                     and x.get("salary_status") == "valid" and x.get("salary_annual_mid") is not None)
    # ---- confidence tags: re-apply the documented rules to the recomputed numbers
    for i in b["insights"]:
        k, conf = i.get("kind", ""), i["confidence"]
        if k in ("volume", "employers", "recency"):
            chk(conf == P.confidence_volume(n)[0], f"insight '{k}': confidence {conf} != rule {P.confidence_volume(n)[0]}")
        elif k in ("salary", "expected_salary"):
            exp_conf = P.confidence_salary(nv, p25, med, p75)[0] if nv >= 3 else "Low"
            chk(conf == exp_conf, f"insight '{k}': confidence {conf} != rule {exp_conf}")
        elif k == "skill":
            chk(conf == P.confidence_skill(i["evidence_count"], n)[0], f"skill insight: confidence {conf} != rule")
        elif k == "seniority":
            chk(conf == P.confidence_volume(i["evidence_count"])[0] and i["evidence_count"] == sn.get("requested_level_postings"), "seniority insight mismatch")
        elif k == "seniority_salary":
            a, m_, z = _quart(lvl_sal)
            chk(conf == P.confidence_salary(len(lvl_sal), a, m_, z)[0] and i["evidence_count"] == len(lvl_sal), "seniority salary insight mismatch")
        for e in i["evidence"]:
            chk(e["posting_id"] in ids, f"insight evidence id {e['posting_id']} not in appendix")
        if k == "employers" and d["top_employers"]:         # evidence must span all top-3 employers (each has postings by definition)
            top3 = {nm for nm, _ in d["top_employers"][:3]}
            names = {e.get("company") for e in i["evidence"]}
            chk(names == top3, f"employer evidence covers {sorted(x for x in names if x)} but top 3 are {sorted(top3)}")
    # ---- hiring outlook (needs the expected-salary percentile when given)
    exp = b.get("expected_salary")
    rank = P.salary_percentile_rank(exp, sal) if exp and nv >= 3 else None
    cls, signals, _ = P.hiring_outlook(d, rank)
    chk(b["hiring_outlook"]["classification"] == cls, f"hiring outlook {b['hiring_outlook']['classification']} != recomputed {cls}")
    chk(b["hiring_outlook"].get("signals") == signals, "hiring outlook signals mismatch")
    # ---- recommendations
    r = b["recommendations"]
    chk(r["top_skills"] == [s["skill"] for s in b["skills"][:8]], "recommended top_skills != top 8 skills")
    chk(r["currency"] == c["currency"], "recommendation currency != compensation currency")
    if len(lvl_sal) >= 5:
        a, _, z = _quart(lvl_sal); want = (a, z)
    elif nv >= 3:
        want = (p25, p75)
    else:
        want = (None, None)
    chk((r["salary_min"], r["salary_max"]) == want, f"recommended salary band {(r['salary_min'], r['salary_max'])} != recomputed {want}")
    allowed = {x["title"] for x in ap} | set(rn.get("search_plan", {}).get("title_variants", []))
    chk(not ap or r["suggested_job_title"] in allowed, "suggested job title is neither an observed nor a planned title")
    return bad


if __name__ == "__main__":
    problems = verify(json.load(open(sys.argv[1], encoding="utf-8")))
    print("OK: all figures and rule-based judgements are reproducible from the appendix" if not problems else "\n".join("FAIL: " + p for p in problems))
    sys.exit(1 if problems else 0)
