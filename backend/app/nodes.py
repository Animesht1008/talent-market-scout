"""Graph nodes. Each takes the current state and returns a *partial* state update."""
from __future__ import annotations

import json
import logging
import re
from collections import Counter

from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage
from langgraph.types import interrupt, Send

from . import config, processing as P
from .adzuna import make_search_tool
from .llm import ensure_llm, get_llm, structured_call
from .schemas import (BatchSkills, BriefNarrative, MarketBrief, RequestAssessment, SearchPlan)
from .search_agent import build_search_graph
from .markets import guess_country
from .report import render_markdown
from .prompts import NARRATIVE_SYSTEM, PLAN_SYSTEM, SEARCH_SYSTEM, SKILLS_SYSTEM, VALIDATE_SYSTEM

log = logging.getLogger(__name__)

SUPPORTED_MARKETS = "India, United States, United Kingdom, Canada, Australia, Singapore, Germany, France, Netherlands, Austria, Spain, Italy, Poland, Brazil, Mexico, New Zealand, South Africa"
SENIORITY_WORDS = {"senior", "sr", "junior", "jr", "lead", "principal", "staff", "associate", "entry", "mid"}
GENERIC_ROLES = {"engineer", "developer", "manager", "analyst", "consultant", "specialist", "executive",
                 "officer", "administrator", "designer", "technician", "scientist", "assistant",
                 "coordinator", "architect", "programmer", "professional", "worker"}

def _core_role(role: str) -> str:
    words = [w for w in re.findall(r"[a-z+#.]+", role.lower()) if w not in SENIORITY_WORDS]
    return " ".join(words)


def merge_role(role: str, answer: str) -> str:
    """Combine a generic role with the user's clarification without duplicating words:
    ("Engineer", "Software Engineer") -> "Software Engineer"; ("Engineer", "software") -> "Software Engineer";
    ("Senior Engineer", "Civil") -> "Senior Civil Engineer"."""
    ans = " ".join(str(answer or "").split())
    if not ans or ans == "(no answer)":
        return role
    core = _core_role(role)
    prefix = [w for w in role.split() if w.lower().strip(".") in SENIORITY_WORDS]
    if ans.islower():
        ans = ans.title()
    base = ans if core and core in _core_role(ans) else f"{ans} {core.title()}".strip()
    if any(w.lower().strip(".") in base.lower().split() for w in prefix):
        prefix = []
    return " ".join(prefix + [base]).strip()


def _collapse_repeats(role: str) -> str:
    """'Software Engineer Engineer' -> 'Software Engineer' (adjacent repeated words, case-insensitive)."""
    out: list[str] = []
    for w in role.split():
        if not out or out[-1].lower() != w.lower():
            out.append(w)
    return " ".join(out)


_ROLE_QUESTION = re.compile(r"\b(role|type|function|discipline)\b", re.I)
_PLACE_QUESTION = re.compile(r"\b(country|location)\b", re.I)


def _answers_to(log_: list[dict], pattern) -> list[str]:
    return [e["answer"] for e in log_ if e.get("answer") and e["answer"] != "(no answer)" and pattern.search(e.get("question", ""))]


def country_from_answers(log_: list[dict]):
    """The user's own answer to a 'which country / location?' question is deterministic market evidence too."""
    for ans in reversed(_answers_to(log_, _PLACE_QUESTION)):
        if (c := guess_country(ans)):
            return c
    return None


def _is_generic(role: str) -> bool:
    return _core_role(role) in GENERIC_ROLES or not _core_role(role)


def fmt_money(v, currency) -> str:
    if v is None:
        return "n/a"
    if currency == "INR":
        return f"₹{v / 1e5:.1f} LPA"
    return f"{currency or ''} {v:,.0f}".strip()


# ============================================================ 1. intake
def intake(state: dict) -> dict:
    ensure_llm()                                   # configuration errors surface now, not halfway through a run
    if not (config.ADZUNA_APP_ID and config.ADZUNA_APP_KEY):
        raise RuntimeError("Jobs API unavailable: ADZUNA_APP_ID / ADZUNA_APP_KEY are not set (free keys: https://developer.adzuna.com/signup)")
    role, loc = (state.get("role") or "").strip(), (state.get("location") or "").strip()
    return {"role": role, "location": loc, "search_attempt": 0, "clarify_rounds": 0,
            "needs_clarification": False, "clarification_questions": []}


# ============================================================ 2. validate (LLM-assisted ambiguity detection)


def _heuristic_assessment(state: dict, log_: list[dict]) -> RequestAssessment:
    role = state["role"]
    good = _answers_to(log_, _ROLE_QUESTION)       # only answers to ROLE questions refine the role: a country answer must not leak into the title
    if _is_generic(role) and good:
        role = merge_role(role, good[0])
    qs = []
    if not role:
        qs.append("What role are you hiring for?")
    elif _is_generic(role):
        qs.append(f"'{role}' is broad. Which specific type of {role.lower()} (function/discipline)?")
    return RequestAssessment(normalized_role=role, country_code=guess_country(state.get("location", "")) or country_from_answers(log_) or "",
                             seniority=state.get("seniority") or "", is_ambiguous=bool(qs), questions=qs)


def validate_request(state: dict) -> dict:
    log_ = state.get("clarification_log", [])
    rounds = state.get("clarify_rounds", 0)
    ctx = (f"role: {state.get('role')!r}\nlocation: {state.get('location')!r}\n"
           f"seniority: {state.get('seniority')!r}\nwork_mode: {state.get('work_mode')!r}\n")
    if log_:
        ctx += "Clarification so far:\n" + "\n".join(f"Q: {e['question']}\nA: {e['answer']}" for e in log_)
    a = structured_call(RequestAssessment, [SystemMessage(VALIDATE_SYSTEM), HumanMessage(ctx)],
                        fallback=lambda: _heuristic_assessment(state, log_), fresh=bool(state.get("refresh")))

    role = _collapse_repeats((a.normalized_role or state.get("role") or "").strip())
    location = state.get("location", "")
    det = guess_country(location) or country_from_answers(log_)   # deterministic evidence (location text, then the user's answer) wins...
    llm_c = (a.country_code or "").strip().lower()
    country = det or (llm_c if llm_c in config.COUNTRY_CURRENCY else None)    # ...the LLM's guess is only a fallback
    override_note = (f"The location text indicates '{det}', which was used instead of the model's guess '{llm_c}'."
                     if det and llm_c and llm_c != det else None)
    questions = [q.strip() for q in a.questions if q and q.strip()][:3]

    # ---- deterministic guards: the pause must not depend on LLM mood
    if not role:
        questions.insert(0, "What role are you hiring for?")
    elif _is_generic(role) and not questions:      # LLM didn't ask: force the question (don't duplicate its own)
        questions.insert(0, f"'{role}' could mean many things. Which specific type/function of {role.lower()} do you need (e.g. software, civil, mechanical)?")
    if not location:
        questions.append("Which location (city, state or country) should we research?")
    elif country is None:
        questions.append(f"Which country is '{location}' in? Supported markets: {SUPPORTED_MARKETS}.")
    ambiguous = bool(questions) or (a.is_ambiguous and not questions)
    if ambiguous and not questions:
        questions = ["Could you describe the role and location in a bit more detail?"]
    questions = list(dict.fromkeys(questions))[:3]

    if ambiguous and rounds < config.MAX_CLARIFY_ROUNDS:
        return {"needs_clarification": True, "clarification_questions": questions, "role": role or state.get("role", "")}

    # ---- proceed (clear, or clarification budget exhausted -> proceed with disclosed assumptions)
    assumptions = list(a.assumptions) + ([override_note] if override_note else [])
    if ambiguous:
        assumptions.append(f"Clarification limit reached; proceeding with best interpretation: role '{role}', location '{location}'.")
    if country is None:                     # never silently research a different market than the one asked for
        return {"needs_clarification": False, "clarification_questions": [], "role": role, "country_code": None,
                "stop_reason": (f"Could not determine a supported job market for location '{location or '(none)'}'. "
                                f"Supported countries: {SUPPORTED_MARKETS}. Please rerun with a location in one of them, e.g. 'Bangalore, India'.")}
    local_cur = config.COUNTRY_CURRENCY[country]
    pref = (state.get("currency") or "").upper() or None
    if pref and pref != local_cur:
        assumptions.append(f"Requested currency {pref}, but postings are in {local_cur}; no FX conversion applied (no defensible exchange-rate basis).")
    if state.get("work_mode") and state["work_mode"].lower() not in ("any", ""):
        assumptions.append(f"Work mode '{state['work_mode']}' is not a filter in the jobs API; applied only through search keywords where possible.")
    exp = P.parse_salary(state.get("expected_salary"))
    if state.get("expected_salary") not in (None, "") and exp is None:
        assumptions.append(f"Could not interpret expected salary '{state.get('expected_salary')}'; ignored.")
    elif exp is not None and exp < 1000:
        if local_cur == "INR":
            exp *= 1e5
            assumptions.append("Expected salary below 1,000 read as lakhs per annum (LPA).")
        else:
            assumptions.append(f"Expected salary {exp:g} looks too small to be annual pay; ignored.")
            exp = None
    return {"needs_clarification": False, "clarification_questions": [], "role": role, "country_code": country,
            "seniority": a.seniority or state.get("seniority"), "currency": local_cur, "expected_salary": exp, "stop_reason": None, "assumptions": assumptions}


# ============================================================ 2b. HITL pause #1
def coerce_answers(questions: list[str], value) -> list[tuple[str, str]]:
    """Accept list / dict / str resume values, align them to the questions and cap each answer at 300 characters."""
    return [(q, a[:300]) for q, a in _coerce_answers(questions, value)]


def _coerce_answers(questions: list[str], value) -> list[tuple[str, str]]:
    if isinstance(value, dict) and "answers" in value:
        value = value["answers"]
    if isinstance(value, str):
        return [(" / ".join(questions), value.strip() or "(no answer)")]
    if isinstance(value, dict):
        vals = list(value.values())
        return [(q, str(value.get(q, vals[i] if i < len(vals) else "")).strip() or "(no answer)") for i, q in enumerate(questions)]
    vals = list(value) if isinstance(value, (list, tuple)) else []
    return [(q, str(vals[i]).strip() if i < len(vals) and str(vals[i]).strip() else "(no answer)") for i, q in enumerate(questions)]


def clarify(state: dict) -> dict:
    # NOTE: on resume this whole node re-executes from the top, so nothing before interrupt() may have side effects.
    questions = state["clarification_questions"]
    rnd = state.get("clarify_rounds", 0) + 1
    answer = interrupt({"type": "clarification", "round": rnd, "questions": questions})
    return {"clarification_log": [{"question": q, "answer": a, "round": rnd} for q, a in coerce_answers(questions, answer)],
            "clarify_rounds": rnd, "needs_clarification": False}


def route_request(state: dict) -> str:
    if state.get("stop_reason"):
        return "stop"
    return "clarify" if state.get("needs_clarification") else "plan_search"


def stop_run(state: dict) -> dict:
    """Terminal node for requests we cannot research honestly (e.g. unresolved/unsupported market)."""
    return {"errors": [state["stop_reason"]], "run_notes": ["Run stopped: " + state["stop_reason"]]}


# ============================================================ 3. plan search


def _fallback_plan(state: dict) -> SearchPlan:
    role = state["role"]
    core = _core_role(role) or role.lower()
    variants = list(dict.fromkeys([role, core, f"senior {core}" if state.get("seniority") and "senior" in state["seniority"].lower() else core]))
    return SearchPlan(title_variants=variants[:4], title_match_terms=[core], exclude_title_terms=["intern", "internship", "trainee"],
                      locations=[state["location"]], max_days_old=30, target_postings=config.TARGET_POSTINGS)


def plan_search(state: dict) -> dict:
    ctx = f"role: {state['role']}\nlocation: {state['location']}\ncountry: {state.get('country_code')}\nseniority: {state.get('seniority')}\nwork_mode: {state.get('work_mode')}"
    plan = structured_call(SearchPlan, [SystemMessage(PLAN_SYSTEM), HumanMessage(ctx)], fallback=lambda: _fallback_plan(state), fresh=bool(state.get("refresh")))
    d = plan.model_dump()
    d["title_match_terms"] = [t.lower().strip() for t in d["title_match_terms"] if t.strip()] or [_core_role(state["role"])]
    d["exclude_title_terms"] = [t.lower().strip() for t in d["exclude_title_terms"] if t.strip()]
    d["target_postings"] = config.TARGET_POSTINGS
    return {"search_plan": d, "run_notes": [f"Search plan: variants={d['title_variants']}, locations={d['locations']}, days<={d['max_days_old']}"]}


# ============================================================ 3b. HITL pause #2 (optional)
def approve_plan(state: dict) -> dict:
    if not state.get("review_plan"):
        return {}
    decision = interrupt({"type": "plan_approval", "plan": state["search_plan"]})
    edits = decision.get("plan") if isinstance(decision, dict) else None
    if isinstance(decision, dict) and decision.get("approved") is False and not edits:
        return {"run_notes": ["User rejected the plan without edits; keeping the original."]}
    if edits:
        try:
            merged = SearchPlan.model_validate({**state["search_plan"], **edits}).model_dump()
            merged["target_postings"] = state["search_plan"]["target_postings"]
            return {"search_plan": merged, "run_notes": ["User edited the search plan before fetching."]}
        except Exception as e:
            return {"run_notes": [f"User plan edit was invalid ({e}); kept original plan."]}
    return {"run_notes": ["User approved the search plan."]}


# ============================================================ 4. search round (LLM + bound @tool, ReAct subgraph)


def search_round(state: dict) -> dict:
    plan, attempt = state["search_plan"], state.get("search_attempt", 0)
    refresh = bool(state.get("refresh"))
    tool = make_search_tool(state["country_code"], refresh)
    graph = build_search_graph([tool], get_llm(), refresh)
    prompt = (f"Search plan (round {attempt + 1}):\n{json.dumps({k: plan[k] for k in ('title_variants', 'locations', 'max_days_old', 'target_postings')})}\n"
              f"Role: {state['role']} | Location: {state['location']} | Work mode: {state.get('work_mode') or 'any'}")
    notes, errors, results, hits = [], [], [], 0
    try:
        out = graph.invoke({"messages": [SystemMessage(SEARCH_SYSTEM.format(max_calls=config.MAX_TOOL_CALLS_PER_ROUND)), HumanMessage(prompt)]},
                           {"recursion_limit": 25})
        msgs = [m for m in out["messages"] if isinstance(m, ToolMessage)]
    except Exception as e:                          # LLM/provider failure
        msgs = []
        errors.append(f"Search agent LLM failed in round {attempt + 1}: {e}")
    for m in msgs:
        art = m.artifact if isinstance(m.artifact, dict) else {}
        if getattr(m, "status", "success") == "error":          # e.g. the model passed invalid tool arguments
            errors.append(f"Search tool call rejected: {str(m.content)[:150]}")
        if art.get("fatal"):
            raise RuntimeError(f"Jobs API unavailable: {art['fatal']}")
        results.extend(art.get("results", []))
        hits += 1 if art.get("from_cache") else 0
        if art.get("error"):
            errors.append(f"Jobs API call failed {art.get('query')}: {art['error']}")
    if not msgs:                                     # model issued no tool calls: deterministic fallback
        notes.append("LLM made no tool calls; fell back to a direct tool invocation of the first plan query.")
        from .adzuna import fetch_page
        try:
            results.extend(fetch_page(state["country_code"], plan["title_variants"][0], plan["locations"][0], 1, plan["max_days_old"], refresh=refresh).get("results", []))
        except Exception as e:
            errors.append(f"Fallback fetch failed: {e}")
    calls = len(msgs) or (1 if results or hits else 0)
    notes.append(f"Search round {attempt + 1}: {calls} tool call(s) ({calls - hits} sent to Adzuna, {hits} served from the local cache), {len(results)} raw postings.")
    out = {"raw_postings": results, "search_attempt": attempt + 1, "run_notes": notes, "errors": errors}
    if hits:                                             # tell the reader of the BRIEF that some data may not be the very latest
        out["assumptions"] = [f"{hits} Adzuna page(s) in round {attempt + 1} came from a local cache (at most {config.CACHE_TTL_HOURS:g} h old), so the newest postings may be missing."]
    return out


# ============================================================ 5. normalise / dedupe / relevance
def process_postings(state: dict) -> dict:
    norm = [p for p in (P.normalize_posting(r) for r in state.get("raw_postings", []) if isinstance(r, dict)) if p]
    unique, removed = P.dedupe(norm)
    relevant = P.filter_relevant(unique, state["search_plan"])
    keep = {p["id"] for p in relevant}
    rejected = [t for t, _ in Counter(p["title"] for p in unique if p["id"] not in keep).most_common(5)]     # shows what the relevance filter dropped
    return {"postings": unique, "relevant_postings": relevant, "duplicates_removed": removed, "rejected_titles": rejected,
            "run_notes": [f"After round {state.get('search_attempt')}: {len(state.get('raw_postings', []))} raw -> {len(unique)} unique -> {len(relevant)} relevant (target {state['search_plan']['target_postings']})."]}


def route_postings(state: dict) -> str:
    """Decision B: enough relevant postings? Else broaden, at most MAX_BROADEN_ATTEMPTS times."""
    if len(state.get("relevant_postings", [])) >= state["search_plan"]["target_postings"]:
        return "analyse"
    if state.get("search_attempt", 1) - 1 < config.MAX_BROADEN_ATTEMPTS:
        return "broaden"
    return "analyse"


# ============================================================ 5b. broaden
def widen_plan(plan: dict, attempt: int) -> dict:
    """Deterministic broadening (also the fallback when the LLM can't)."""
    p = json.loads(json.dumps(plan))
    p["max_days_old"] = min(180, p["max_days_old"] * 2)
    strip = lambda s: " ".join(w for w in s.split() if w.lower() not in SENIORITY_WORDS) or s
    p["title_variants"] = list(dict.fromkeys(p["title_variants"] + [strip(v) for v in p["title_variants"]]))[:6]
    if attempt >= 2:
        extra = [loc.split(",")[-1].strip() for loc in p["locations"]]
        p["locations"] = list(dict.fromkeys(p["locations"] + extra))[:3]
    return p


def broaden_search(state: dict) -> dict:
    attempt = state.get("search_attempt", 1)            # 1 -> first broadening, 2 -> second
    old = state["search_plan"]
    fb = widen_plan(old, attempt)
    msg = (f"Only {len(state.get('relevant_postings', []))} relevant postings (target {old['target_postings']}). Broaden this plan "
           f"(attempt {attempt} of {config.MAX_BROADEN_ATTEMPTS}): add synonym titles, widen the date window, and if attempt 2 widen the location. Keep title_match_terms relevant to the role.\n"
           f"Current plan: {json.dumps(old)}")
    new = structured_call(SearchPlan, [SystemMessage(PLAN_SYSTEM), HumanMessage(msg)], fallback=lambda: SearchPlan.model_validate(fb), fresh=bool(state.get("refresh"))).model_dump()
    new["title_match_terms"] = [t.lower().strip() for t in new["title_match_terms"] if t.strip()] or old["title_match_terms"]
    new["exclude_title_terms"] = [t.lower().strip() for t in new["exclude_title_terms"] if t.strip()]
    new["max_days_old"] = max(new["max_days_old"], old["max_days_old"])   # a broadening must not narrow the window
    new["target_postings"] = old["target_postings"]
    return {"search_plan": new, "run_notes": [f"Broadened search (attempt {attempt}): days<={new['max_days_old']}, variants={new['title_variants']}, locations={new['locations']}"]}


# ============================================================ 6. batch analysis (parallel via Send)
def prepare_batches(state: dict) -> dict:
    rel = state.get("relevant_postings", [])
    n = config.BATCH_SIZE
    return {"batches": [rel[i:i + n] for i in range(0, len(rel), n)]}


def fan_out(state: dict):
    batches = state.get("batches", [])
    if not batches:
        return ["aggregate"]
    return [Send("analyse_batch", {"batch_id": i, "postings": b, "refresh": bool(state.get("refresh"))}) for i, b in enumerate(batches)]




def analyse_batch(payload: dict) -> dict:
    postings = payload["postings"]
    ids = {p["id"] for p in postings}
    by_id = {p["id"]: p for p in postings}
    text = "\n\n".join(f"<posting>\nID: {p['id']}\nTitle: {p['title']}\nDescription: {p['description'][:700]}\n</posting>" for p in postings)
    skills: dict[str, set] = {p["id"]: set() for p in postings}
    llm_ok, missing = True, 0
    try:
        res = structured_call(BatchSkills, [SystemMessage(SKILLS_SYSTEM), HumanMessage(text)], fresh=bool(payload.get("refresh")))
        seen = set()
        for ps in res.postings:
            if ps.id in ids:                                   # ignore hallucinated ids
                seen.add(ps.id)
                body = f"{by_id[ps.id]['title']} {by_id[ps.id]['description']}"
                for x in ps.skills:                                # keep only skills literally present in the posting text
                    c = P.normalize_skill(x)
                    if c and P.skill_in_text(x, c, body):
                        skills[ps.id].add(c)
        missing = len(ids - seen)
    except Exception as e:
        llm_ok, missing = False, len(ids)
        log.warning("batch %s LLM extraction failed: %s", payload["batch_id"], e)
    for p in postings:                                        # deterministic baseline, always unioned
        skills[p["id"]] |= P.dictionary_skills(f"{p['title']} {p['description']}")
    return {"batch_results": [{"batch_id": payload["batch_id"], "n": len(postings), "llm_ok": llm_ok,
                               "llm_missing": missing, "skills": {k: sorted(v) for k, v in skills.items()}}]}


# ============================================================ 7. aggregate (global, deterministic)
def aggregate(state: dict) -> dict:
    rel = state.get("relevant_postings", [])
    merged: dict[str, set] = {}
    for br in state.get("batch_results", []):
        for pid, sk in br["skills"].items():
            merged.setdefault(pid, set()).update(sk)
    for p in rel:                                              # postings no batch covered
        merged.setdefault(p["id"], P.dictionary_skills(f"{p['title']} {p['description']}"))
    n_batches = len(state.get("batches", []))
    bad = sum(1 for b in state.get("batch_results", []) if not b["llm_ok"])
    notes = [f"Analysed {len(rel)} postings in {n_batches} batch(es) of <= {config.BATCH_SIZE}."]
    if bad:
        notes.append(f"{bad} batch(es) fell back to dictionary-only skill extraction after LLM failure.")
    return {"demand": P.demand_stats(rel), "compensation": P.salary_stats(rel, state.get("currency")),
            "skills": P.count_skills(merged, len(rel)),
            "posting_skills": {k: sorted(v) for k, v in merged.items()}, "run_notes": notes}


# ============================================================ 8. evidence + confidence (deterministic)
def _ref(p: dict) -> dict:
    return {"posting_id": p["id"], "title": p["title"], "company": p.get("company"), "url": p.get("url")}


def evaluate_evidence(state: dict) -> dict:
    rel, dem, comp, cur = state.get("relevant_postings", []), state["demand"], state["compensation"], state.get("currency")
    n = dem["relevant_postings"]
    by_id = {p["id"]: p for p in rel}
    insights = []
    vc, vwhy = P.confidence_volume(n)
    recent = sorted(rel, key=lambda p: p.get("age_days") if p.get("age_days") is not None else 1e9)
    insights.append({"kind": "volume", "finding": f"{n} relevant postings from {dem['unique_employers']} employers in the last {state['search_plan']['max_days_old']} days.",
                     "confidence": vc, "evidence_count": n, "evidence": [_ref(p) for p in recent[:5]], "reasoning": vwhy})
    if dem["top_employers"]:
        top = ", ".join(f"{c} ({k})" for c, k in dem["top_employers"][:3])
        names = [c for c, _ in dem["top_employers"][:3]]
        k = sum(k for _, k in dem["top_employers"][:3])
        share = round(100 * k / n) if n else 0
        per = {c: [p for p in rel if p.get("company") == c] for c in names}      # evidence from ALL three employers, not just #1
        ev = [_ref(per[c][i]) for i in range(2) for c in names if i < len(per[c])]
        insights.append({"kind": "employers", "finding": f"Top hiring employers: {top}; the top 3 account for {share}% of relevant postings.", "confidence": vc, "evidence_count": k,
                         "evidence": ev[:6], "reasoning": vwhy})
    if n and dem["median_age_days"] is not None:
        insights.append({"kind": "recency", "finding": f"{dem['posted_last_14_days']} of {n} postings ({round(100 * dem['posted_last_14_days'] / n)}%) were posted in the last 14 days; median posting age is {dem['median_age_days']} days.",
                         "confidence": vc, "evidence_count": dem["posted_last_14_days"], "evidence": [_ref(p) for p in recent[:5]], "reasoning": vwhy})
    nv = comp["postings_with_valid_salary"]
    sc, swhy = P.confidence_salary(nv, comp["p25"], comp["median"], comp["p75"])
    sal_posts = [p for p in rel if P.posting_salary(p)[1] == "valid"]
    if nv >= 3:
        f = (f"Median annual salary is {fmt_money(comp['median'], cur)} (middle 50%: {fmt_money(comp['p25'], cur)} to {fmt_money(comp['p75'], cur)}), "
             f"based on {nv} postings; {comp['disclosure_rate_pct']}% of postings disclose usable pay.")
    else:
        f = (f"Salary evidence is insufficient: only {nv} of {n} postings carry usable (non-predicted) pay "
             f"({comp['postings_with_predicted_salary_excluded']} predicted salaries excluded).")
    insights.append({"kind": "salary", "finding": f, "confidence": sc, "evidence_count": nv, "evidence": [_ref(p) for p in sal_posts[:5]], "reasoning": swhy})
    for s in state.get("skills", [])[:5]:
        c, why = P.confidence_skill(s["postings"], n)
        ids = [pid for pid, sk in state.get("posting_skills", {}).items() if s["skill"] in sk]
        insights.append({"kind": "skill", "finding": f"{s['skill']} is requested in {s['pct']}% of relevant postings ({s['postings']} of {n}).",
                         "confidence": c, "evidence_count": s["postings"], "evidence": [_ref(by_id[i]) for i in ids[:5] if i in by_id], "reasoning": why})
    exp = state.get("expected_salary")
    mids = [P.posting_salary(p)[0] for p in rel if P.posting_salary(p)[1] == "valid"]
    pay_rank = P.salary_percentile_rank(exp, mids) if exp and nv >= 3 else None
    if exp and nv >= 3:
        pos = "below market (under the 25th percentile)" if pay_rank < 25 else "within the middle 50% of the market" if pay_rank <= 75 else "above market (over the 75th percentile)"
        ec, ewhy = P.confidence_salary(nv, comp["p25"], comp["median"], comp["p75"])
        insights.append({"kind": "expected_salary", "finding": f"Expected salary {fmt_money(exp, cur)} sits at about the {pay_rank}th percentile of {nv} disclosed salaries: {pos}; market median is {fmt_money(comp['median'], cur)}.",
                         "confidence": ec, "evidence_count": nv, "evidence": [_ref(p) for p in sal_posts[:5]], "reasoning": ewhy})
    elif exp:
        insights.append({"kind": "expected_salary", "finding": f"Expected salary {fmt_money(exp, cur)} cannot be benchmarked: only {nv} postings carry usable pay.",
                         "confidence": "Low", "evidence_count": nv, "evidence": [], "reasoning": "fewer than 3 usable salaries"})
    cls, signals, pts = P.hiring_outlook(dem, pay_rank)
    reason = f"{cls}: " + "; ".join(signals) + (" (directional only: based on a thin sample)" if n < 10 else " (directional: postings measure employer demand, not candidate supply)")
    # ---- seniority-specific evidence: make the brief answer the request that was actually made
    sb = P.seniority_breakdown(rel, state.get("seniority"), cur)
    sub = sb.pop("_sub_stats")
    lvl = sb["requested_level"]
    if lvl and sb["requested_level_postings"]:
        m = sb["requested_level_postings"]
        mc, mwhy = P.confidence_volume(m)
        lv_ids = [p for p in rel if P.title_level(p["title"]) == lvl]
        insights.append({"kind": "seniority", "finding": f"{m} of {n} relevant postings ({round(100 * m / n)}%) are {lvl}-level by title, matching the requested seniority '{state.get('seniority')}'.",
                         "confidence": mc, "evidence_count": m, "evidence": [_ref(p) for p in lv_ids[:5]], "reasoning": mwhy})
        if sub and sub["postings_with_valid_salary"] >= 3:
            c2, why2 = P.confidence_salary(sub["postings_with_valid_salary"], sub["p25"], sub["median"], sub["p75"])
            insights.append({"kind": "seniority_salary", "finding": f"{lvl}-level median annual salary is {fmt_money(sub['median'], cur)} (middle 50%: {fmt_money(sub['p25'], cur)} to {fmt_money(sub['p75'], cur)}) across {sub['postings_with_valid_salary']} postings.",
                             "confidence": c2, "evidence_count": sub["postings_with_valid_salary"],
                             "evidence": [_ref(p) for p in lv_ids if P.posting_salary(p)[1] == "valid"][:5], "reasoning": why2})
    elif lvl:
        sb["requested_level_postings"] = 0
    use_sub = bool(sub and sub["postings_with_valid_salary"] >= 5)
    band = sub if use_sub else comp
    ok = (sub["postings_with_valid_salary"] >= 5) if use_sub else nv >= 3
    rec = {"salary_min": band["p25"] if ok else None, "salary_max": band["p75"] if ok else None,
           "currency": cur, "salary_period": "annual",
           "salary_note": (f"Middle 50% of posted annual salaries for {lvl}-level postings (n={band['postings_with_valid_salary']})." if use_sub
                           else "Middle 50% of posted annual salaries (P25-P75)." if ok else "Not enough comparable salary data to recommend a band."),
           "top_skills": [s["skill"] for s in state.get("skills", [])[:8]]}
    return {"seniority_breakdown": sb, "insights": insights, "recommendations": rec, "outlook": {"classification": cls, "reason": reason, "signals": signals}}


# ============================================================ 9. write the brief (Pydantic) + markdown
def write_brief(state: dict) -> dict:
    return _build_brief(state, use_llm=True)


def _build_brief(state: dict, use_llm: bool) -> dict:
    """Assemble the Pydantic brief. use_llm=False (used by the sample generator) never calls a model: template summary."""
    rel, dem, comp, cur = state.get("relevant_postings", []), state["demand"], state["compensation"], state.get("currency")
    n = len(rel)
    titles = [t for t, _ in Counter(p["title"] for p in rel).most_common(8)]
    candidates = list(dict.fromkeys(titles + state["search_plan"]["title_variants"])) or [state["role"]]
    facts = (f"role={state['role']}; seniority={state.get('seniority')}; location={state['location']}; relevant_postings={n}; employers={dem['unique_employers']}; "
             f"top_employers={dem['top_employers'][:3]}; median_age_days={dem['median_age_days']}; salary_postings={comp['postings_with_valid_salary']}; "
             f"disclosure_pct={comp['disclosure_rate_pct']}; median={fmt_money(comp['median'], cur)}; p25={fmt_money(comp['p25'], cur)}; "
             f"p75={fmt_money(comp['p75'], cur)}; top_skills={[(s['skill'], s['pct']) for s in state.get('skills', [])[:5]]}; "
             f"outlook={state['outlook']['classification']}; sample_target={state['search_plan']['target_postings']}")
    template = (f"Found {n} relevant postings from {dem['unique_employers']} employers for {state['role']} in {state['location']}. "
                + (f"Median advertised salary is {fmt_money(comp['median'], cur)} per year across {comp['postings_with_valid_salary']} postings with usable pay. " if comp['postings_with_valid_salary'] >= 3 else "Too few postings disclose usable salary to estimate pay. ")
                + f"Directional outlook: {state['outlook']['classification']}.")
    title = candidates[0]
    summary = template
    if n and use_llm:
        try:
            nar = structured_call(BriefNarrative, [SystemMessage(NARRATIVE_SYSTEM + json.dumps(candidates)),
                                                   HumanMessage(facts)], fresh=bool(state.get("refresh")))
            if P.numbers_grounded(nar.summary, facts):
                summary = nar.summary
            else:
                log.warning("LLM summary contained ungrounded numbers; used template summary.")
            if nar.suggested_job_title in candidates:
                title = nar.suggested_job_title
        except Exception as e:
            log.warning("narrative failed, using template: %s", e)
    log_ = state.get("clarification_log", [])
    limits = [f"All pay figures are annual amounts in the local market currency ({cur}); no currency conversion is applied (no defensible exchange-rate basis).",
              "Postings measure employer demand, not candidate supply: the outlook is directional.",
              "Adzuna descriptions are truncated snippets, so skill percentages are lower bounds.",
              "Adzuna sample may not cover every employer or board."]
    if n < state["search_plan"]["target_postings"]:
        limits.append(f"Only {n} relevant postings after {state.get('search_attempt')} search round(s) (target {state['search_plan']['target_postings']}); treat findings as thinner evidence.")
    if comp["postings_with_predicted_salary_excluded"]:
        limits.append(f"{comp['postings_with_predicted_salary_excluded']} postings carried Adzuna-*predicted* salaries, excluded from pay statistics.")
    if comp["postings_with_invalid_salary_excluded"]:
        limits.append(f"{comp['postings_with_invalid_salary_excluded']} postings had inconsistent salary data and were excluded.")
    rec = {**state["recommendations"], "suggested_job_title": title}
    insights = state["insights"] or [{"finding": "No relevant postings were found; no market conclusions can be drawn.", "confidence": "Low", "evidence_count": 0, "evidence": [], "reasoning": "0 relevant postings"}]
    from datetime import datetime, timezone
    skills_out = [{**s, "posting_ids": [pid for pid, sk in state.get("posting_skills", {}).items() if s["skill"] in sk]} for s in state.get("skills", [])]
    appendix = []
    for p in rel:
        v, status = P.posting_salary(p)
        appendix.append({"id": p["id"], "title": p["title"], "company": p.get("company"), "location": p.get("location"), "url": p.get("url"),
                         "created": p.get("created"), "level": P.title_level(p["title"]), "salary_annual_mid": v, "salary_status": status})
    brief = MarketBrief(
        generated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"), expected_salary=state.get("expected_salary"),
        seniority=state.get("seniority_breakdown", {}), analysed_postings=appendix,
        role=state["role"], location=state["location"], summary=summary, insights=insights,
        recommendations=rec, hiring_outlook=state["outlook"], demand=dem, compensation=comp,
        skills=skills_out,
        run_notes={"questions_asked": [e["question"] for e in log_], "answers_given": [e["answer"] for e in log_],
                   "search_plan": state["search_plan"], "search_rounds": state.get("search_attempt", 0),
                   "postings_collected_raw": len(state.get("raw_postings", [])), "duplicates_removed": state.get("duplicates_removed", 0),
                   "postings_relevant": n, "postings_analysed": n, "batches": len(state.get("batches", [])),
                   "assumptions": state.get("assumptions", []), "limitations": limits, "errors": state.get("errors", []),
                   "rejected_title_examples": state.get("rejected_titles", [])})
    return {"market_brief": brief.model_dump(), "markdown_report": render_markdown(brief)}
