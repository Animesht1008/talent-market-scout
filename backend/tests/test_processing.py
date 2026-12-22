from app import processing as P
from tests.conftest import make_postings


def test_salary_percentiles_match_spec_example():
    posts = [{"salary_min": v, "salary_max": v, "salary_is_predicted": False} for v in (8, 10, 12, 14, 16)]
    posts = [{**p, "salary_min": p["salary_min"] * 100000, "salary_max": p["salary_max"] * 100000} for p in posts]
    s = P.salary_stats(posts, "INR")
    assert (s["p25"], s["median"], s["p75"]) == (1000000, 1200000, 1400000)
    assert s["disclosure_rate_pct"] == 100.0


def test_salary_excludes_missing_predicted_invalid_but_counts_denominator():
    posts = [
        {"salary_min": 1e6, "salary_max": 1.2e6, "salary_is_predicted": False},
        {"salary_min": None, "salary_max": None},
        {"salary_min": 5e5, "salary_max": 6e5, "salary_is_predicted": True},
        {"salary_min": 50, "salary_max": 60, "salary_is_predicted": False},            # hourly-looking garbage
        {"salary_min": 9e5, "salary_max": 1e5, "salary_is_predicted": False},          # min > max
    ]
    s = P.salary_stats(posts, "INR")
    assert s["postings_with_valid_salary"] == 1 and s["postings_with_predicted_salary_excluded"] == 1
    assert s["postings_with_invalid_salary_excluded"] == 2 and s["disclosure_rate_pct"] == 20.0


def test_salary_none_at_all():
    s = P.salary_stats([{"salary_min": None, "salary_max": None}], "USD")
    assert s["median"] is None and P.confidence_salary(0, None, None, None)[0] == "Low"


def test_hourly_period_conversion():
    v, st = P.posting_salary({"salary_min": 50, "salary_max": 60, "salary_period": "hourly", "salary_is_predicted": False})
    assert st == "valid" and v == 55 * 2080


def test_dedupe_by_id_url_fingerprint():
    a = P.normalize_posting(make_postings(1)[0])
    b = {**a}                                                    # same id
    c = {**a, "id": "other"}                                     # same url
    d = {**a, "id": "d", "url": "https://y.test/z"}              # same company/title/location
    e = {**a, "id": "e", "url": "https://y.test/e", "company": "Other"}
    out, removed = P.dedupe([a, b, c, d, e])
    assert [p["id"] for p in out] == ["0", "e"] and removed == 3


def test_relevance_filter():
    assert P.is_relevant("Senior Data Analyst - BI", ["data analyst"], ["intern"])
    assert not P.is_relevant("Data Analyst Intern", ["data analyst"], ["intern"])
    assert not P.is_relevant("Civil Engineer", ["software engineer"], [])
    assert P.is_relevant("Back-End Developer", ["back end"], [])


def test_skill_normalisation_and_once_per_posting():
    assert P.normalize_skill("Postgres") == "PostgreSQL" and P.normalize_skill("ReactJS") == "React"
    assert P.normalize_skill("Amazon Web Services") == "AWS"
    sk = P.dictionary_skills("Python python PYTHON, Postgres and PostgreSQL; node.js; C++ and C#; we like to go far")
    assert {"Python", "PostgreSQL", "Node.js", "C++", "C#"} <= sk and "Go" not in sk
    counts = P.count_skills({"1": {"Python"}, "2": {"Python", "SQL"}}, 4)
    assert counts[0] == {"skill": "Python", "postings": 2, "pct": 50.0}


def test_confidence_and_outlook_thresholds():
    assert P.confidence_volume(30)[0] == "High" and P.confidence_volume(29)[0] == "Medium" and P.confidence_volume(9)[0] == "Low"
    assert P.confidence_salary(25, 8, 10, 12)[0] == "High" and P.confidence_salary(25, 1, 10, 20)[0] == "Medium"
    assert P.hiring_outlook({"relevant_postings": 120, "unique_employers": 40, "median_age_days": 25})[0] == "Hard to fill"
    assert P.hiring_outlook({"relevant_postings": 20, "unique_employers": 5, "median_age_days": 5})[0] == "Favourable"
    assert P.hiring_outlook({"relevant_postings": 40, "unique_employers": 30, "median_age_days": 5})[0] == "Competitive"


def test_numbers_grounded():
    assert P.numbers_grounded("There are 40 postings", "relevant_postings=40")
    assert not P.numbers_grounded("There are 41 postings", "relevant_postings=40")


def test_level_helpers():
    from app import processing as P
    assert P.title_level("Sr. Backend Engineer") == "Senior" and P.title_level("Engineering Manager") == "Lead+"
    assert P.title_level("Junior Analyst") == "Junior" and P.title_level("Data Analyst") == "Mid/Unspecified"
    assert P.requested_level("5+ years") == "Senior" and P.requested_level("1 year") == "Junior"
    assert P.requested_level("2 years") == "Junior" and P.requested_level("senior") == "Senior" and P.requested_level(None) is None


def test_parse_salary_variants():
    from app import processing as P
    assert P.parse_salary("12 LPA") == 1_200_000 and P.parse_salary("120k") == 120_000 and P.parse_salary("1,200,000") == 1_200_000
    assert P.parse_salary("₹15 lakhs") == 1_500_000 and P.parse_salary("abc") is None and P.parse_salary("") is None and P.parse_salary(-5) is None
