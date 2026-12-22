"""Role-specific SAMPLE reports (no API calls, no LLM, no tokens).

The 'View sample report' button must show a sample for the role the person typed, not always a Data Analyst. We build it by
creating synthetic postings (fictional employers, example.com links, invented pay) and running them through the REAL
deterministic pipeline: the same statistics, confidence rules, hiring-outlook rule and brief assembly as a live run, with the
model-written summary replaced by the template one. So a sample is internally consistent (it even passes evals/verify_brief.py)
and shows exactly what a real brief looks like. Everything is labelled as sample data; none of it is a market finding.
Output is deterministic for a given (role, location, seniority) apart from the generated-at timestamp."""
from __future__ import annotations

import hashlib
import random
import re
from datetime import datetime, timedelta, timezone

from . import config, nodes as N, processing as P
from .markets import guess_country
from .report import render_markdown
from .schemas import MarketBrief

# (profile name, role regex, salary factor vs. a mid-level data analyst, [(skill, % of postings)])
PROFILES = [
    ("data scientist / ML", r"data scien|machine learning|\bml\b|\bai\b|deep learning|nlp|research scien",
     1.45, [("Python", 92), ("Machine Learning", 78), ("SQL", 61), ("TensorFlow", 38), ("PyTorch", 41), ("Statistics", 47), ("AWS", 29)]),
    ("data engineer", r"data engineer|etl|analytics engineer|big data",
     1.4, [("SQL", 88), ("Python", 84), ("Spark", 55), ("AWS", 52), ("Airflow", 41), ("Kafka", 33), ("Snowflake", 28)]),
    ("data / business analyst", r"data analy|business analy|bi |\bbi\b|reporting analy|insight|analytics",
     1.0, [("SQL", 81), ("Excel", 66), ("Python", 58), ("Power BI", 44), ("Tableau", 31), ("Statistics", 24)]),
    ("frontend developer", r"front.?end|ui developer|react|angular|vue|web developer",
     1.2, [("JavaScript", 88), ("React", 72), ("HTML", 70), ("CSS", 66), ("TypeScript", 61), ("Git", 52), ("Node.js", 31)]),
    ("mobile developer", r"android|ios|mobile|flutter|react native",
     1.25, [("Kotlin", 52), ("Swift", 47), ("Android", 55), ("iOS", 44), ("Java", 38), ("Flutter", 26), ("Git", 60)]),
    ("devops / cloud", r"devops|sre|site reliability|cloud|platform engineer|infrastructure",
     1.4, [("AWS", 71), ("Docker", 66), ("Kubernetes", 64), ("Linux", 58), ("Terraform", 52), ("CI/CD", 49), ("Python", 38), ("Azure", 30)]),
    ("QA / test engineer", r"\bqa\b|quality assurance|test engineer|tester|sdet|automation test",
     0.95, [("Selenium", 52), ("Test Automation", 61), ("Java", 40), ("Python", 38), ("SQL", 36), ("Jira", 55), ("API Testing", 44)]),
    ("security engineer", r"security|cyber|infosec|penetration|soc analyst",
     1.45, [("SIEM", 42), ("Python", 38), ("Linux", 50), ("Network Security", 56), ("AWS", 33), ("Splunk", 29)]),
    ("software / backend engineer", r"software|backend|back.?end|full.?stack|developer|programmer|engineer|sde|java|python|golang|\.net",
     1.3, [("Python", 52), ("Java", 46), ("SQL", 49), ("AWS", 44), ("Docker", 41), ("Git", 63), ("REST APIs", 38), ("Kubernetes", 29)]),
    ("product manager", r"product manager|product owner|\bpm\b|product lead",
     1.6, [("Jira", 61), ("SQL", 38), ("Roadmapping", 47), ("A/B Testing", 33), ("Analytics", 44), ("Figma", 22)]),
    ("designer", r"design|ux|ui/ux|graphic|creative",
     1.05, [("Figma", 82), ("Prototyping", 58), ("User Research", 49), ("Adobe XD", 40), ("Sketch", 24), ("HTML", 18)]),
    ("project / program manager", r"project manager|program manager|scrum|delivery manager|agile coach",
     1.3, [("Agile", 66), ("Jira", 62), ("Scrum", 48), ("MS Project", 41), ("Excel", 55), ("PMP", 30)]),
    ("marketing", r"market|seo|content|growth|brand|social media|digital",
     0.9, [("SEO", 68), ("Google Analytics", 61), ("Google Ads", 52), ("HubSpot", 41), ("Excel", 45), ("SQL", 18)]),
    ("sales / business development", r"sales|account exec|business develop|\bbdr\b|\bsdr\b|inside sales",
     0.95, [("Salesforce", 54), ("CRM", 63), ("HubSpot", 38), ("Excel", 40), ("LinkedIn Sales Navigator", 29)]),
    ("HR / recruiting", r"recruit|talent|\bhr\b|human resources|people ops|hrbp",
     0.85, [("ATS", 52), ("Workday", 33), ("LinkedIn Recruiter", 47), ("Excel", 44), ("HRIS", 36)]),
    ("finance / accounting", r"financ|account|audit|tax|payroll|controller|treasury",
     0.95, [("Excel", 82), ("SAP", 44), ("QuickBooks", 36), ("Power BI", 26), ("SQL", 28), ("IFRS", 31)]),
    ("customer success / support", r"customer|support|success manager|helpdesk|service desk|csm",
     0.7, [("Zendesk", 52), ("Salesforce", 38), ("CRM", 57), ("Excel", 33), ("Jira", 29), ("SQL", 22)]),
]
GENERIC = ("general role (no specific profile matched)", 1.0,
           [("Microsoft Office", 62), ("Excel", 41), ("Customer Service", 33), ("Scheduling", 24), ("CRM", 19), ("Reporting", 17)])

# Illustrative annual median pay (local currency) of a mid-level data analyst, per market. Invented placeholders, NOT statistics.
BASE_PAY = {"in": 950_000, "us": 78_000, "gb": 42_000, "ca": 70_000, "au": 88_000, "sg": 66_000, "de": 58_000, "fr": 46_000,
            "nl": 54_000, "at": 52_000, "es": 36_000, "it": 38_000, "pl": 130_000, "br": 96_000, "mx": 420_000, "nz": 82_000, "za": 420_000}
LEVEL_FACTOR = {"Junior": 0.7, "Mid/Unspecified": 1.0, "Senior": 1.4, "Lead+": 1.85}
EMPLOYERS = ["Acme Analytics", "Globex", "Initech", "Umbrella Corp", "Hooli", "Vandelay Industries", "Stark Works", "Wayne Tech",
             "Wonka Labs", "Cyberdyne", "Soylent Systems", "Pied Piper", "Massive Dynamic", "Tyrell Corp", "Oscorp", "Aperture Labs",
             "Gringotts Digital", "Dunder Systems", "Nakatomi Group", "Monarch Solutions", "Black Mesa", "Blue Sun", "Virtucon", "Zorg Industries"]
_SENIOR = re.compile(r"\b(senior|sr\.?|lead|principal|staff|head|junior|jr\.?|associate|entry[- ]level|fresher|graduate|trainee|intern)\b", re.I)


def _profile(role: str):
    r = role.lower()
    for name, rx, factor, skills in PROFILES:
        if re.search(rx, r):
            return name, factor, skills
    return GENERIC


def _seed(*parts: str) -> int:
    return int(hashlib.sha256("|".join(parts).lower().encode()).hexdigest()[:12], 16)


def build_sample(role: str, location: str, seniority: str | None = None, now: datetime | None = None) -> dict:
    """Return {"brief": MarketBrief dict, "markdown": str, "sample": True, "profile": str, "notes": [str]}."""
    typed_role, typed_loc = " ".join((role or "").split()), " ".join((location or "").split())
    role = typed_role[:80] or "Data Analyst"
    location = typed_loc[:80] or "Bangalore"
    now = now or datetime.now(timezone.utc)
    notes: list[str] = []
    if not typed_role or not typed_loc:
        what = "role and location" if not typed_role and not typed_loc else "role" if not typed_role else "location"
        notes.append(f"You have not typed a {what}, so this is an example for {role} in {location}. Type your own role and location to see a sample for it.")
    cc = guess_country(location)
    if not cc:
        cc = "in"
        notes.append(f"Location '{location}' was not recognised as one of the supported markets, so the sample uses India (INR).")
    currency = config.COUNTRY_CURRENCY[cc]
    base = " ".join(_SENIOR.sub(" ", role).split()) or role                 # 'Senior Backend Engineer' -> 'Backend Engineer'
    typed_level = P.title_level(role)
    want = seniority or (typed_level.lower() if typed_level != "Mid/Unspecified" else None)
    pname, factor, skills = _profile(base)
    if pname == GENERIC[0]:
        notes.append("The role did not match a known skill profile, so neutral placeholder skills are shown; a live run extracts the real ones.")
    rng = random.Random(_seed(role, location, seniority or ""))

    n = 24 + rng.randrange(0, 60)                                             # 24-83 relevant postings (outlook varies with it)
    emp_n = min(len(EMPLOYERS), max(8, int(n * rng.uniform(0.35, 0.55))))
    emp_pool = EMPLOYERS[:]; rng.shuffle(emp_pool); emp_pool = emp_pool[:emp_n]
    weights = [1 / (i + 1) ** 0.7 for i in range(emp_n)]                      # a few big hirers, a long tail
    req = P.requested_level(want)
    mix = {"Senior": 0.6, "Mid/Unspecified": 0.22, "Lead+": 0.13, "Junior": 0.05} if req == "Senior" else \
          {"Junior": 0.6, "Mid/Unspecified": 0.32, "Senior": 0.08} if req == "Junior" else \
          {"Lead+": 0.5, "Senior": 0.35, "Mid/Unspecified": 0.15} if req == "Lead+" else \
          {"Mid/Unspecified": 0.56, "Senior": 0.2, "Junior": 0.18, "Lead+": 0.06}
    prefix = {"Junior": "Junior ", "Mid/Unspecified": "", "Senior": "Senior ", "Lead+": "Lead "}
    levels = rng.choices(list(mix), weights=list(mix.values()), k=n)
    round_to = 10_000 if currency in ("INR", "MXN", "ZAR", "BRL", "PLN") else 1_000
    postings = []
    for i in range(n):
        lvl = levels[i]
        age = round(rng.random() ** 1.4 * 29, 1)
        created = now - timedelta(days=age)
        p = {"id": f"S{i + 1:03d}", "title": f"{prefix[lvl]}{base}", "company": rng.choices(emp_pool, weights=weights)[0],
             "location": location, "description": f"Sample posting {i + 1} (synthetic).", "salary_min": None, "salary_max": None,
             "salary_period": "annual", "salary_is_predicted": False, "created": created.isoformat(), "age_days": age,
             "url": f"https://example.com/sample/{i + 1}", "contract_type": None}
        r = rng.random()
        if r < 0.46 or r > 0.92:                                              # ~46% disclose pay; ~8% carry a model-predicted figure
            mid = BASE_PAY[cc] * factor * LEVEL_FACTOR[lvl] * rng.uniform(0.82, 1.18)
            lo, hi = round(mid * 0.9 / round_to) * round_to, round(mid * 1.1 / round_to) * round_to
            p.update(salary_min=float(lo), salary_max=float(hi), salary_is_predicted=r > 0.92)
        postings.append(p)
    batch_skills: dict[str, set] = {p["id"]: set() for p in postings}
    for name, pct in skills:                                                  # each skill appears in ~pct% of postings, jittered
        k = min(n, max(1, round(n * pct / 100 + rng.uniform(-1.5, 1.5))))
        for pid in rng.sample(list(batch_skills), k):
            batch_skills[pid].add(name)
    dup, extra = rng.randrange(6, 26), rng.randrange(8, 30)
    state = {
        "role": role, "location": location, "country_code": cc, "currency": currency, "seniority": want, "expected_salary": None,
        "search_plan": {"title_variants": [role], "title_match_terms": [base.lower()], "exclude_title_terms": [], "locations": [location],
                        "max_days_old": 30, "target_postings": config.TARGET_POSTINGS},
        "search_attempt": 1, "raw_postings": [{}] * (n + dup + extra), "duplicates_removed": dup,
        "relevant_postings": postings, "batches": [postings[i:i + config.BATCH_SIZE] for i in range(0, n, config.BATCH_SIZE)],
        "batch_results": [{"skills": batch_skills, "llm_ok": True}],
        "assumptions": notes[:], "clarification_log": [], "errors": [],
    }
    state.update(N.aggregate(state))
    state.update(N.evaluate_evidence(state))
    brief = MarketBrief.model_validate(N._build_brief(state, use_llm=False)["market_brief"])
    brief.data_source = "Sample data (synthetic postings, illustrative only)"
    brief.run_notes.limitations.insert(0, "SAMPLE REPORT: the postings, employers, links and pay are invented placeholders generated by the same "
                                          "code that analyses real postings; they are NOT market findings.")
    return {"brief": brief.model_dump(), "markdown": render_markdown(brief), "sample": True, "profile": pname, "notes": notes}
