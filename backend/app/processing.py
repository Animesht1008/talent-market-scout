"""Deterministic data processing: normalisation, dedupe, relevance, salary stats,
skill normalisation/counting, confidence and outlook rules. No LLM in this file,
so every number in the brief is reproducible and unit-tested."""
from __future__ import annotations

import hashlib
import re
import statistics
from collections import Counter
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlsplit

# ---------------------------------------------------------------- normalise
def _clean(s) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()


def parse_date(s: Optional[str]) -> Optional[datetime]:
    if not s:
        return None
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def normalize_posting(raw: dict, now: Optional[datetime] = None) -> Optional[dict]:
    """Map an Adzuna record to our flat schema. Missing data stays None. Returns None if unusable."""
    now = now or datetime.now(timezone.utc)
    title = _clean(raw.get("title"))
    if not title:
        return None
    created = parse_date(raw.get("created"))
    company = _clean((raw.get("company") or {}).get("display_name")) or None
    location = _clean((raw.get("location") or {}).get("display_name")) or None

    def num(x):
        try:
            v = float(x)
            return v if v == v else None  # drop NaN
        except (TypeError, ValueError):
            return None

    return {
        "id": str(raw.get("id") or ""),
        "title": title,
        "company": company,
        "location": location,
        "description": _clean(re.sub(r"<[^>]+>", " ", str(raw.get("description") or ""))),
        "salary_min": num(raw.get("salary_min")),
        "salary_max": num(raw.get("salary_max")),
        "salary_period": raw.get("salary_period") or "annual",   # Adzuna annualises
        "salary_is_predicted": str(raw.get("salary_is_predicted", "0")) == "1",
        "created": created.isoformat() if created else None,
        "age_days": max(0.0, (now - created).total_seconds() / 86400) if created else None,
        "url": raw.get("redirect_url") or raw.get("url"),
        "contract_type": raw.get("contract_type") or raw.get("contract_time"),
    }


def _canon_url(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    p = urlsplit(url)
    return f"{p.netloc.lower()}{p.path.rstrip('/')}" if p.netloc else None


def _fingerprint(p: dict) -> str:
    # description prefix included: same company+title+city with a *different* ad is a distinct opening
    key = "|".join(re.sub(r"[^a-z0-9]", "", (p.get(k) or "").lower()[:120]) for k in ("company", "title", "location", "description"))
    return key


def dedupe(postings: list[dict]) -> tuple[list[dict], int]:
    """Deduplicate by ID, canonical URL, then company+title+location fingerprint.
    First occurrence wins. Returns (unique, n_removed)."""
    seen_ids, seen_urls, seen_fp = set(), set(), set()
    out = []
    for p in postings:
        pid, url, fp = p.get("id"), _canon_url(p.get("url")), _fingerprint(p)
        if (pid and pid in seen_ids) or (url and url in seen_urls) or (fp.replace("|", "") and fp in seen_fp):
            continue
        if pid:
            seen_ids.add(pid)
        if url:
            seen_urls.add(url)
        seen_fp.add(fp)
        if not pid:                       # guarantee a stable ID for evidence tracing
            p = {**p, "id": "fp-" + hashlib.md5(fp.encode()).hexdigest()[:10]}
        out.append(p)
    return out, len(postings) - len(out)


# ---------------------------------------------------------------- relevance
def _norm_title(t: str) -> str:
    t = t.lower().replace("-", " ").replace("/", " ")
    return re.sub(r"\s+", " ", t)


def _term_re(term: str):
    """Whole-word/phrase match (so 'java' does not match 'javascript'); tolerates a plural 's'; +/# count as word chars (c++, c#)."""
    return re.compile(rf"(?<![a-z0-9+#]){re.escape(_norm_title(term))}s?(?![a-z0-9+#])")


def is_relevant(title: str, match_terms: list[str], exclude_terms: list[str]) -> bool:
    t = _norm_title(title)
    if any(_term_re(x).search(t) for x in exclude_terms if x and x.strip()):
        return False
    return any(_term_re(m).search(t) for m in match_terms if m and m.strip())


def filter_relevant(postings: list[dict], plan: dict) -> list[dict]:
    return [p for p in postings if is_relevant(p["title"], plan.get("title_match_terms", []), plan.get("exclude_title_terms", []))]


# ---------------------------------------------------------------- salary
PERIOD_TO_ANNUAL = {"annual": 1, "year": 1, "yearly": 1, "monthly": 12, "month": 12, "weekly": 52, "hourly": 2080, "hour": 2080}
MIN_PLAUSIBLE_ANNUAL = 1000   # below this an "annual" figure is almost certainly hourly/monthly/garbage


def posting_salary(p: dict) -> tuple[Optional[float], str]:
    """Annual midpoint for one posting. Returns (value|None, status) where status is
    'valid' | 'missing' | 'predicted' | 'invalid'."""
    lo, hi = p.get("salary_min"), p.get("salary_max")
    if lo is None and hi is None:
        return None, "missing"
    if p.get("salary_is_predicted"):
        return None, "predicted"
    factor = PERIOD_TO_ANNUAL.get(str(p.get("salary_period", "annual")).lower())
    if factor is None:
        return None, "invalid"
    vals = [v for v in (lo, hi) if v is not None and v > 0]
    if not vals or (len(vals) == 2 and lo > hi):
        return None, "invalid"
    mid = (sum(vals) / len(vals)) * factor
    if mid < MIN_PLAUSIBLE_ANNUAL:
        return None, "invalid"
    return mid, "valid"


def salary_stats(postings: list[dict], currency: Optional[str]) -> dict:
    mids, status = [], Counter()
    for p in postings:
        v, s = posting_salary(p)
        status[s] += 1
        if v is not None:
            mids.append(v)
    n_total = len(postings)
    out = {
        "currency": currency, "period": "annual",
        "postings_with_valid_salary": len(mids),
        "postings_with_predicted_salary_excluded": status["predicted"],
        "postings_with_invalid_salary_excluded": status["invalid"],
        "disclosure_rate_pct": round(100 * len(mids) / n_total, 1) if n_total else 0.0,
        "min": None, "p25": None, "median": None, "p75": None, "max": None,
    }
    if mids:
        mids.sort()
        out["min"], out["max"] = round(mids[0]), round(mids[-1])
        out["median"] = round(statistics.median(mids))
        if len(mids) >= 2:
            q = statistics.quantiles(mids, n=4, method="inclusive")
            out["p25"], out["p75"] = round(q[0]), round(q[2])
        else:
            out["p25"] = out["p75"] = out["median"]
    return out


# ---------------------------------------------------------------- skills
# canonical -> variants (all lowercase). Used for BOTH normalising LLM output and as a
# deterministic fallback extractor over the description text.
SKILL_ALIASES: dict[str, list[str]] = {
    "Python": ["python", "python3"], "Java": ["java"], "JavaScript": ["javascript", "js", "ecmascript"],
    "TypeScript": ["typescript"], "Go": ["golang", "go lang"], "C++": ["c++"], "C#": ["c#", ".net", "dotnet"],
    "Node.js": ["node.js", "nodejs", "node js", "node"], "React": ["react", "reactjs", "react.js"],
    "Angular": ["angular", "angularjs"], "Spring Boot": ["spring boot", "springboot", "spring"],
    "Django": ["django"], "Flask": ["flask"], "FastAPI": ["fastapi"],
    "SQL": ["sql", "t-sql", "pl/sql", "plsql"], "PostgreSQL": ["postgresql", "postgres", "psql"],
    "MySQL": ["mysql"], "MongoDB": ["mongodb", "mongo"], "Redis": ["redis"],
    "Kafka": ["kafka", "apache kafka"], "Elasticsearch": ["elasticsearch", "elastic search"],
    "AWS": ["aws", "amazon web services"], "Azure": ["azure", "microsoft azure"],
    "GCP": ["gcp", "google cloud", "google cloud platform"], "Docker": ["docker"],
    "Kubernetes": ["kubernetes", "k8s"], "Terraform": ["terraform"], "CI/CD": ["ci/cd", "cicd", "ci cd"],
    "Git": ["git", "github", "gitlab"], "Linux": ["linux", "unix"],
    "REST APIs": ["rest api", "rest apis", "restful", "rest"], "GraphQL": ["graphql"],
    "Microservices": ["microservices", "microservice"],
    "Excel": ["excel", "advanced excel", "ms excel"], "Power BI": ["power bi", "powerbi"],
    "Tableau": ["tableau"], "Looker": ["looker"], "R": ["r programming"],
    "Pandas": ["pandas"], "NumPy": ["numpy"], "Spark": ["spark", "pyspark", "apache spark"],
    "Hadoop": ["hadoop"], "Airflow": ["airflow"], "dbt": ["dbt"],
    "Snowflake": ["snowflake"], "BigQuery": ["bigquery", "big query"], "Redshift": ["redshift"],
    "Machine Learning": ["machine learning", "ml"], "Statistics": ["statistics", "statistical analysis"],
    "ETL": ["etl", "elt"], "Data Visualization": ["data visualization", "data visualisation"],
    "Scikit-learn": ["scikit-learn", "sklearn"], "TensorFlow": ["tensorflow"], "PyTorch": ["pytorch"],
    "Agile": ["agile", "scrum"], "System Design": ["system design", "distributed systems"],
}
_ALIAS_TO_CANON = {a: c for c, al in SKILL_ALIASES.items() for a in al}
_ALIAS_TO_CANON.update({c.lower(): c for c in SKILL_ALIASES})
# word-ish boundary that also works for c++, c#, node.js
_ALIAS_RE = {a: re.compile(rf"(?<![a-z0-9+#]){re.escape(a)}(?![a-z0-9+#])") for a in _ALIAS_TO_CANON if a not in {"r programming"}}
_AMBIGUOUS = {"go", "r", "js", "ml", "spring", "node", "rest", "git", "elt"}   # too noisy for text search


def normalize_skill(raw: str) -> Optional[str]:
    s = _clean(raw).strip(".,;:()").lower()
    if not s or len(s) > 40:
        return None
    return _ALIAS_TO_CANON.get(s, _clean(raw).strip(".,;:()"))   # unknown skills keep their own spelling


def skill_in_text(raw: str, canon: str, text: str) -> bool:
    """Grounding check for LLM-extracted skills: the skill (or any known alias) must literally appear in the posting."""
    t = text.lower()
    cands = {raw.lower().strip(), canon.lower()} | set(SKILL_ALIASES.get(canon, []))
    return any(c and re.search(rf"(?<![a-z0-9+#]){re.escape(c)}(?![a-z0-9+#])", t) for c in cands)


def dictionary_skills(text: str) -> set[str]:
    """Deterministic fallback extractor. Returns canonical skills (a set => once per posting)."""
    t = text.lower()
    found = set()
    for alias, canon in _ALIAS_TO_CANON.items():
        if alias in _AMBIGUOUS or alias not in _ALIAS_RE:
            continue
        if _ALIAS_RE[alias].search(t):
            found.add(canon)
    return found


def count_skills(skills_by_posting: dict[str, set[str]], n_postings: int, top: int = 15) -> list[dict]:
    c = Counter()
    for sk in skills_by_posting.values():
        c.update(set(sk))             # a set => each skill counted at most once per posting
    return [{"skill": s, "postings": n, "pct": round(100 * n / n_postings, 1)}
            for s, n in c.most_common(top)] if n_postings else []


# ---------------------------------------------------------------- demand
def demand_stats(postings: list[dict]) -> dict:
    emp = Counter(p["company"] for p in postings if p.get("company"))
    ages = [p["age_days"] for p in postings if p.get("age_days") is not None]
    return {
        "relevant_postings": len(postings),
        "unique_employers": len(emp),
        "top_employers": emp.most_common(5),
        "median_age_days": round(statistics.median(ages), 1) if ages else None,
        "posted_last_7_days": sum(1 for a in ages if a <= 7),
        "posted_last_14_days": sum(1 for a in ages if a <= 14),
    }


# ---------------------------------------------------------------- confidence (rule based)
def _downgrade(c: str) -> str:
    return {"High": "Medium", "Medium": "Low", "Low": "Low"}[c]


def confidence_volume(n: int) -> tuple[str, str]:
    if n >= 30:
        return "High", f"{n} relevant postings (>=30)"
    if n >= 10:
        return "Medium", f"{n} relevant postings (10-29)"
    return "Low", f"only {n} relevant postings (<10)"


def confidence_salary(n_valid: int, p25: Optional[float], median: Optional[float], p75: Optional[float]) -> tuple[str, str]:
    if n_valid < 3:
        return "Low", f"only {n_valid} postings with usable salary (<3): salary evidence is effectively unavailable"
    c = "High" if n_valid >= 20 else "Medium" if n_valid >= 8 else "Low"
    why = f"{n_valid} postings with usable salary ({'>=20' if c == 'High' else '8-19' if c == 'Medium' else '3-7'})"
    if median and p25 is not None and p75 is not None and (p75 - p25) / median > 0.8:
        c, why = _downgrade(c), why + "; wide spread (IQR > 80% of median) so downgraded one level"
    return c, why


def confidence_skill(count: int, n: int) -> tuple[str, str]:
    if n >= 30 and count >= 10:
        return "High", f"{count} of {n} postings (sample >=30, >=10 mentions)"
    if n >= 10 and count >= 3:
        return "Medium", f"{count} of {n} postings (sample >=10, >=3 mentions)"
    return "Low", f"{count} of {n} postings: sample or mention count too small"


# ---------------------------------------------------------------- hiring outlook (rule based)
_UNITS = {"lpa": 1e5, "lakh": 1e5, "lakhs": 1e5, "lac": 1e5, "lacs": 1e5, "l": 1e5, "k": 1e3, "m": 1e6, "million": 1e6, "cr": 1e7, "crore": 1e7}


def parse_salary(x) -> Optional[float]:
    """'12 LPA' -> 1_200_000, '120k' -> 120000, '1,200,000' -> 1200000, None/garbage -> None."""
    if x is None or x == "":
        return None
    if isinstance(x, (int, float)):
        return float(x) if x > 0 else None
    s = str(x).lower().replace(",", "").replace("₹", "").replace("$", "").strip()
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(lpa|lakhs?|lacs?|l|k|m|million|cr|crore)?\b", s)
    if not m:
        return None
    v = float(m.group(1)) * _UNITS.get(m.group(2), 1)
    return v if v > 0 else None


def salary_percentile_rank(value: float, mids: list[float]) -> int:
    """Share (0-100) of disclosed salaries at or below `value`."""
    return round(100 * sum(1 for v in mids if v <= value) / len(mids)) if mids else 0


def hiring_outlook(demand: dict, pay_rank: Optional[int] = None) -> tuple[str, list[str], int]:
    """Directional heuristic from posting data only (we do not observe candidate supply)."""
    n, emp, age = demand["relevant_postings"], demand["unique_employers"], demand.get("median_age_days")
    pts, signals = 0, []
    if n < 10:
        pts += 3; signals.append(f"thin market: only {n} relevant postings (+3)")
    if emp >= 25:
        pts += 2; signals.append(f"{emp} employers competing for the profile (+2)")
    elif emp >= 10:
        pts += 1; signals.append(f"{emp} employers hiring (+1)")
    if n >= 100:
        pts += 1; signals.append(f"high posting volume: {n} (+1)")
    if age is not None and age >= 21:
        pts += 1; signals.append(f"median posting age {age} days: roles linger (+1)")
    if pay_rank is not None and pay_rank < 25:
        pts += 1; signals.append(f"expected salary is at the {pay_rank}th percentile of posted pay, below the market's middle 50% (+1)")
    cls = "Hard to fill" if pts >= 4 else "Competitive" if pts >= 2 else "Favourable"
    return cls, signals or ["low volume and few competing employers (0)"], pts


# ---------------------------------------------------------------- grounding check
def numbers_grounded(text: str, facts: str) -> bool:
    """True if every number in `text` also appears in `facts` (guards LLM-written prose)."""
    nums = re.findall(r"\d[\d,]*\.?\d*", text)
    f = facts.replace(",", "")
    return all(n.replace(",", "").rstrip(".") in f for n in nums)


# ---------------------------------------------------------------- seniority (title-based, deterministic)
def title_level(title: str) -> str:
    t = _norm_title(title)
    if re.search(r"\b(lead|principal|staff|head|director|manager|architect)\b", t):
        return "Lead+"
    if re.search(r"\b(senior|sr)\b", t):
        return "Senior"
    if re.search(r"\b(junior|jr|associate|entry|fresher|graduate|trainee|intern)\b", t):
        return "Junior"
    return "Mid/Unspecified"


def requested_level(seniority: Optional[str]) -> Optional[str]:
    """Map the user's free-text seniority ('senior', '5+ years', ...) to a title level."""
    if not seniority:
        return None
    s = seniority.lower()
    if re.search(r"\b(lead|principal|staff|head|director)\b", s):
        return "Lead+"
    if re.search(r"\b(senior|sr)\b", s):
        return "Senior"
    if re.search(r"\b(junior|jr|entry|fresher|graduate)\b", s):
        return "Junior"
    m = re.search(r"(\d+)\s*\+?\s*(?:years?|yrs?|y)\b|(\d+)\s*\+", s)
    if m:
        yrs = int(m.group(1) or m.group(2))
        return "Senior" if yrs >= 5 else "Junior" if yrs <= 2 else "Mid/Unspecified"
    return None


def seniority_breakdown(postings: list[dict], seniority: Optional[str], currency: Optional[str]) -> dict:
    dist = Counter(title_level(p["title"]) for p in postings)
    lvl = requested_level(seniority)
    sub = [p for p in postings if lvl and title_level(p["title"]) == lvl]
    st = salary_stats(sub, currency) if sub else None
    return {"distribution": dict(dist), "requested_level": lvl, "requested_level_postings": len(sub),
            "requested_level_salary_n": st["postings_with_valid_salary"] if st else 0,
            "requested_level_salary_median": st["median"] if st else None,
            "_sub_stats": st}
