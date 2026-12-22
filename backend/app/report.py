"""Render a MarketBrief to client-ready Markdown."""
from .schemas import MarketBrief


def _money(v, cur):
    if v is None:
        return "n/a"
    return f"₹{v / 1e5:.1f} LPA" if cur == "INR" else f"{cur or ''} {v:,.0f}".strip()


def render_markdown(b: MarketBrief) -> str:
    cur, c, r, n = b.compensation.currency, b.compensation, b.recommendations, b.run_notes
    L = [f"# Talent Market Brief: {b.role}, {b.location}", ""] + ([f"_Client expected salary: {_money(b.expected_salary, b.compensation.currency)}_", ""] if b.expected_salary else []) + [ "## Summary", b.summary, "",
         f"## Hiring outlook: **{b.hiring_outlook.classification}**", b.hiring_outlook.reason, ""]
    L += ["## Insights", "| Finding | Confidence | Postings | Why this confidence |", "|---|---|---|---|"]
    for i in b.insights:
        L.append(f"| {i.finding} | {i.confidence} | {i.evidence_count} | {i.reasoning} |")
    L += ["", "### Evidence (sample posting links)"]
    for i in b.insights:
        if i.evidence:
            L.append(f"- **{i.finding[:70]}…**")
            L += [f"  - [{e.title}]({e.url}) at {e.company or 'n/a'} (id `{e.posting_id}`)" if e.url else f"  - {e.title} at {e.company or 'n/a'} (id `{e.posting_id}`)" for e in i.evidence]
    L += ["", "## Recommendations", f"- **Suggested title:** {r.suggested_job_title}",
          f"- **Salary band ({r.salary_period or 'annual'}):** " + (f"{_money(r.salary_min, cur)} to {_money(r.salary_max, cur)}" if r.salary_min is not None else "not enough data") + (f" ({r.salary_note})" if r.salary_note else ""),
          f"- **Lead the job description with:** {', '.join(r.top_skills) or 'n/a'}", "",
          "## Demand", f"- Relevant postings: {b.demand.relevant_postings}; unique employers: {b.demand.unique_employers}",
          f"- Median posting age: {b.demand.median_age_days} days; posted in last 7 / 14 days: {b.demand.posted_last_7_days} / {b.demand.posted_last_14_days}",
          "", "| Top employers | Postings |", "|---|---|"] + [f"| {e} | {k} |" for e, k in b.demand.top_employers]
    L += ["", "## Compensation", f"- Postings with usable salary: {c.postings_with_valid_salary} ({c.disclosure_rate_pct}% disclosure)",
          f"- Min / P25 / Median / P75 / Max: {' / '.join(_money(x, cur) for x in (c.min, c.p25, c.median, c.p75, c.max))}",
          f"- Method: {c.method}", "", "## Top skills (share of postings, counted once per posting)", "| Skill | Postings | % |", "|---|---|---|"]
    L += [f"| {s.skill} | {s.postings} | {s.pct}% |" for s in b.skills]
    if b.seniority.distribution:
        L += ["", "## Seniority mix (by title)", "- " + ", ".join(f"{k}: {v}" for k, v in sorted(b.seniority.distribution.items(), key=lambda x: -x[1]))]
        if b.seniority.requested_level:
            L.append(f"- Requested level **{b.seniority.requested_level}**: {b.seniority.requested_level_postings} postings; "
                     f"{b.seniority.requested_level_salary_n} with usable salary (median {_money(b.seniority.requested_level_salary_median, cur)})")
    L += ["", f"_Generated {b.generated_at} from {b.data_source}. All {len(b.analysed_postings)} analysed postings (id, title, company, URL, salary) are listed in `analysed_postings` in the JSON so every figure can be re-derived._"]
    L += ["", "## Run notes", f"- Questions asked: {n.questions_asked or 'none'}", f"- Answers given: {n.answers_given or 'none'}",
          f"- Search rounds: {n.search_rounds}; raw postings: {n.postings_collected_raw}; duplicates removed: {n.duplicates_removed}; relevant: {n.postings_relevant}; batches: {n.batches}",
          f"- Search plan: {n.search_plan}"] + ([f"- Titles the relevance filter rejected (examples): {'; '.join(n.rejected_title_examples)}"] if n.rejected_title_examples else [])
    L += [f"- Assumption: {a}" for a in n.assumptions] + [f"- Limitation: {x}" for x in n.limitations] + [f"- Error: {e}" for e in n.errors]
    return "\n".join(L) + "\n"
