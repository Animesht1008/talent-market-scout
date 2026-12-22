"""Pydantic models: LLM structured-output schemas and the final MarketBrief."""
from typing import Literal, Optional
from pydantic import BaseModel, Field, field_validator, model_validator

Confidence = Literal["High", "Medium", "Low"]
Outlook = Literal["Favourable", "Competitive", "Hard to fill"]


# ---------- LLM structured outputs (intermediate) ----------
class RequestAssessment(BaseModel):
    """LLM's reading of the hiring request.
    NOTE: LLM-facing schemas avoid nullable fields and hard upper bounds: some providers (notably Gemini) ignore
    max_length/ge/le or choke on anyOf/null, which would fail validation again and again. Limits are enforced in code."""
    normalized_role: str = Field(description="Role title with obvious typos fixed, no location")
    country_code: str = Field("", description="ISO 2-letter lowercase country code of the location; empty string if unknown")
    seniority: str = Field("", description="e.g. 'senior', 'junior', '5+ years'; empty string if not stated")
    is_ambiguous: bool = Field(description="True ONLY if a search would be meaningless without more info")
    questions: list[str] = Field(default_factory=list, description="0 to 3 targeted questions; only what is truly needed")
    assumptions: list[str] = Field(default_factory=list, description="Assumptions made if proceeding")

    @field_validator("questions")
    @classmethod
    def _max3(cls, v):
        return v[:3]


class SearchPlan(BaseModel):
    title_variants: list[str] = Field(min_length=1, description="2-5 job title search phrases")
    title_match_terms: list[str] = Field(min_length=1, description="Lowercase phrases; a posting title must contain at least one to be relevant")
    exclude_title_terms: list[str] = Field(default_factory=list, description="Lowercase words that disqualify a title (e.g. intern)")
    locations: list[str] = Field(min_length=1, description="1-3 location strings for the jobs API, most specific first")
    max_days_old: int = Field(30, description="Posting age window in days, 1-365")
    target_postings: int = Field(30, description="Relevant postings wanted, 5-500")

    @model_validator(mode="after")
    def _clamp(self):
        self.title_variants = self.title_variants[:6]
        self.locations = self.locations[:3]
        self.max_days_old = min(365, max(1, self.max_days_old))
        self.target_postings = min(500, max(5, self.target_postings))
        return self


class PostingSkills(BaseModel):
    id: str
    skills: list[str] = Field(default_factory=list, description="Up to 15 canonical skill names")

    @field_validator("skills")
    @classmethod
    def _max25(cls, v):
        return v[:25]


class BatchSkills(BaseModel):
    postings: list[PostingSkills]


class BriefNarrative(BaseModel):
    summary: str = Field(description="2-3 sentences. Use ONLY numbers present in the facts.")
    suggested_job_title: str = Field(description="Pick exactly one of the candidate titles provided")


# ---------- Final output ----------
class EvidenceRef(BaseModel):
    posting_id: str
    title: str
    company: Optional[str] = None
    url: Optional[str] = None


class MarketInsight(BaseModel):
    kind: str = Field("", description="volume | employers | recency | salary | skill | seniority | seniority_salary | expected_salary (lets verify_brief re-check the confidence rule)")
    finding: str
    confidence: Confidence
    evidence_count: int = Field(description="Number of postings behind this finding")
    evidence: list[EvidenceRef] = Field(default_factory=list, description="Sample of supporting postings (up to 6)")
    reasoning: str = Field(description="Why this confidence level (rule-based)")


class Recommendations(BaseModel):
    suggested_job_title: str
    salary_min: Optional[float] = None
    salary_max: Optional[float] = None
    currency: Optional[str] = None
    salary_period: Optional[str] = None
    salary_note: str = ""
    top_skills: list[str] = Field(default_factory=list)


class HiringOutlook(BaseModel):
    classification: Outlook
    reason: str
    signals: list[str] = Field(default_factory=list)


class DemandMetrics(BaseModel):
    relevant_postings: int
    unique_employers: int
    top_employers: list[tuple[str, int]]
    median_age_days: Optional[float] = None
    posted_last_7_days: int = 0
    posted_last_14_days: int = 0


class CompensationMetrics(BaseModel):
    currency: Optional[str] = None
    period: str = "annual"
    postings_with_valid_salary: int = 0
    postings_with_predicted_salary_excluded: int = 0
    postings_with_invalid_salary_excluded: int = 0
    disclosure_rate_pct: float = 0.0
    min: Optional[float] = None
    p25: Optional[float] = None
    median: Optional[float] = None
    p75: Optional[float] = None
    max: Optional[float] = None
    method: str = "Per-posting midpoint of min/max; predicted salaries excluded"


class SkillCount(BaseModel):
    skill: str
    postings: int
    pct: float
    posting_ids: list[str] = Field(default_factory=list, description="Every posting that mentions this skill")


class PostingRef(BaseModel):
    """One row of the audit appendix: every analysed posting, so any number can be re-derived."""
    id: str
    title: str
    company: Optional[str] = None
    location: Optional[str] = None
    url: Optional[str] = None
    created: Optional[str] = None
    level: str = "Mid/Unspecified"
    salary_annual_mid: Optional[float] = None
    salary_status: str = "missing"


class SeniorityBreakdown(BaseModel):
    distribution: dict[str, int] = Field(default_factory=dict)
    requested_level: Optional[str] = None
    requested_level_postings: int = 0
    requested_level_salary_n: int = 0
    requested_level_salary_median: Optional[float] = None


class RunNotes(BaseModel):
    questions_asked: list[str] = Field(default_factory=list)
    answers_given: list[str] = Field(default_factory=list)
    search_plan: dict = Field(default_factory=dict)
    search_rounds: int = 0
    postings_collected_raw: int = 0
    duplicates_removed: int = 0
    postings_relevant: int = 0
    postings_analysed: int = 0
    batches: int = 0
    assumptions: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    rejected_title_examples: list[str] = Field(default_factory=list, description="Most common titles the relevance filter rejected (to judge whether it is too strict)")


class MarketBrief(BaseModel):
    role: str
    location: str
    expected_salary: Optional[float] = None
    generated_at: str = ""
    data_source: str = "Adzuna Jobs API (live postings)"
    summary: str
    insights: list[MarketInsight]
    recommendations: Recommendations
    hiring_outlook: HiringOutlook
    demand: DemandMetrics
    compensation: CompensationMetrics
    skills: list[SkillCount]
    seniority: SeniorityBreakdown = Field(default_factory=SeniorityBreakdown)
    analysed_postings: list[PostingRef] = Field(default_factory=list)
    run_notes: RunNotes
