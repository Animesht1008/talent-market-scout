"""Typed graph state. Fields with reducers (operator.add) accumulate across nodes/rounds;
all others are last-write-wins."""
import operator
from typing import Annotated, Optional, TypedDict


class ScoutState(TypedDict, total=False):
    # --- 1. request (input)
    role: str
    location: str
    seniority: Optional[str]
    work_mode: Optional[str]
    currency: Optional[str]
    expected_salary: Optional[float]       # annual, local currency (parsed from user text)
    refresh: bool                          # ignore saved (cached) Adzuna/LLM results for this run
    review_plan: bool                      # enable the optional 2nd pause (plan approval)
    # --- 2. validation / human-in-the-loop
    country_code: Optional[str]
    needs_clarification: bool
    stop_reason: Optional[str]            # set when the run cannot proceed honestly (e.g. unsupported market)
    clarification_questions: list[str]
    clarify_rounds: int
    clarification_log: Annotated[list[dict], operator.add]   # [{"question","answer","round"}]
    # --- 3. planning and search
    search_plan: dict
    search_attempt: int                    # number of search rounds executed so far
    raw_postings: Annotated[list[dict], operator.add]        # accumulates across rounds
    # --- 4. processed data
    postings: list[dict]                   # normalised + deduplicated
    relevant_postings: list[dict]
    duplicates_removed: int
    rejected_titles: list[str]            # most common titles dropped by the relevance filter (transparency)
    batches: list[list[dict]]
    batch_results: Annotated[list[dict], operator.add]       # fan-in from parallel workers
    # --- 5. analysis + output
    demand: dict
    compensation: dict
    skills: list[dict]
    seniority_breakdown: dict
    posting_skills: dict                   # posting id -> [canonical skills]
    insights: list[dict]
    recommendations: dict
    outlook: dict
    market_brief: dict
    markdown_report: str
    # --- 6. metadata
    assumptions: Annotated[list[str], operator.add]
    run_notes: Annotated[list[str], operator.add]
    errors: Annotated[list[str], operator.add]
