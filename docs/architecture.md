# Architecture

## 1. Overview
A LangGraph `StateGraph` orchestrates a human-in-the-loop research agent. **LLMs decide and extract; Python computes.**
Every figure in the brief is derived from real Adzuna postings and traceable via the `analysed_postings` appendix.

```
Browser (frontend/index.html) --NDJSON stream--> FastAPI (app/main.py) --> LangGraph (app/graph.py)
                                                                   ├─ LLM (app/llm.py, init_chat_model; optional fallback model)
                                                                   ├─ Adzuna tool (app/adzuna.py, LangChain @tool)
                                                                   └─ Checkpointer (MemorySaver, keyed by thread_id)
```

## 2. Graph (generated from the code)
```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	intake(intake)
	validate_request(validate_request)
	clarify(clarify)
	plan_search(plan_search)
	approve_plan(approve_plan)
	search_round(search_round)
	process_postings(process_postings)
	broaden_search(broaden_search)
	prepare_batches(prepare_batches)
	analyse_batch(analyse_batch)
	aggregate(aggregate)
	evaluate_evidence(evaluate_evidence)
	write_brief(write_brief)
	stop_run(stop_run)
	__end__([<p>__end__</p>]):::last
	__start__ --> intake;
	aggregate --> evaluate_evidence;
	analyse_batch --> aggregate;
	approve_plan --> search_round;
	broaden_search --> search_round;
	clarify --> validate_request;
	evaluate_evidence --> write_brief;
	intake --> validate_request;
	plan_search --> approve_plan;
	prepare_batches -.-> aggregate;
	prepare_batches -.-> analyse_batch;
	process_postings -. &nbsp;broaden&nbsp; .-> broaden_search;
	process_postings -. &nbsp;analyse&nbsp; .-> prepare_batches;
	search_round --> process_postings;
	validate_request -.-> clarify;
	validate_request -.-> plan_search;
	validate_request -. &nbsp;stop&nbsp; .-> stop_run;
	stop_run --> __end__;
	write_brief --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```

## 3. Nodes
| Node | Purpose | LLM? |
|---|---|---|
| intake | trim input, init counters | no |
| validate_request | decide if the request is clear; fix role, find country; deterministic guards; parse expected salary (e.g. "12 LPA") | yes (+ rules) |
| clarify | **interrupt** with 1-3 questions; log answers on resume | no |
| plan_search | title variants, match/exclude terms, locations, window | yes (+ fallback) |
| approve_plan | optional **interrupt** to approve/edit the plan | no |
| search_round | ReAct subgraph: LLM + bound `search_jobs` tool + ToolNode | yes |
| process_postings | normalise, dedupe (id → URL → fingerprint), relevance filter | no |
| broaden_search | looser plan (max 2 times) | yes (+ fallback) |
| prepare_batches / analyse_batch | batches of 40; parallel skill extraction via `Send`; an LLM skill counts only if it appears in that posting's text | yes (+ dictionary) |
| aggregate | global demand, salary stats, skill counts (once per posting) | no |
| evaluate_evidence | insights, confidence, seniority mix and level-specific pay, expected-salary percentile, outlook, recommendations | no |
| stop_run | terminal node when the market cannot be determined: ends with a clear reason (`status: failed`), nothing is fetched | no |
| write_brief | narrative (grounding-checked), Pydantic `MarketBrief`, Markdown | yes (+ template) |

## 4. State (`app/state.py`)
Request fields; HITL fields (`needs_clarification`, `clarification_questions`, `clarify_rounds`, `clarification_log`); search (`search_plan`, `search_attempt`, `raw_postings`);
processed data (`postings`, `relevant_postings`, `batches`, `batch_results`); results (`demand`, `compensation`, `skills`, `posting_skills`, `seniority_breakdown`, `insights`, `recommendations`, `outlook`, `market_brief`, `markdown_report`); metadata (`assumptions`, `run_notes`, `errors`).
Fields written by several nodes or parallel workers use `operator.add` reducers.

## 5. Routing decisions
- **A `route_request`**: `stop_reason` set → `stop_run`; `needs_clarification` → `clarify`; else `plan_search`.
- **B `route_postings`**: relevant ≥ target → analyse; else if broadenings used < 2 → `broaden_search`; else analyse with what we have (disclosed in the brief).

## 6. Pause and resume
`clarify` calls `interrupt({questions})`. State is checkpointed under `thread_id`. The client resumes with `Command(resume=answers)`; the node re-executes and `interrupt()` returns the answers.
The graph then loops to `validate_request`, so vague answers are re-asked (max 2 rounds). `approve_plan` works the same way for the optional second pause.

## 7. Failure handling
| Failure | Behaviour |
|---|---|
| Malformed LLM output | retry (`LLM_MAX_RETRIES`, default 1) → fallback model (if set) → deterministic fallback |
| Model key/provider or Adzuna keys missing | the first node checks configuration and stops with a readable message (502 / stream error / CLI "Cannot run"), before any question or token; transient model failures later are still handled by retries and fallbacks |
| Server memory growth | finished/failed/errored runs are deleted from the in-memory checkpointer at once; abandoned paused runs expire after `PAUSED_RUN_TTL_MINUTES` (default 60) |
| Oversized or abusive input | field length limits (HTTP 422) and a 300-character cap per clarification answer, before anything is sent to a model |
| Adzuna returns no postings / asks for a page that cannot exist | genuinely empty answers are cached for `CACHE_EMPTY_TTL_HOURS` (1 h); a page beyond the total match count (known from page 1) is skipped with no API call; failures are never cached; counters (`adzuna_empty`, `adzuna_failed`, `adzuna_skipped`) explain live calls in the benchmark |
| Relevance filter too strict for a role | the brief lists the most common rejected titles (`run_notes.rejected_title_examples`) |
| Same request repeated | disk cache (`app/cache.py`): saved Adzuna responses, validated LLM answers and the search agent's tool-call decisions are reused for `CACHE_TTL_HOURS`; `refresh` bypasses it; failures/fallbacks/empty results are never cached; a clarified request still pauses |
| Runaway cost per run | at most `MAX_TOOL_CALLS_PER_ROUND` (2) Adzuna calls per round, max 2 broadenings, bounded retries, batch fan-out limited by `MAX_CONCURRENCY` |
| Adzuna 429/5xx/timeout | 3 attempts with exponential backoff, then recorded in `errors`; run continues |
| Bad/missing Adzuna credentials | fatal, clear error to the user |
| Model makes no tool call | direct fetch of the first plan query (noted in run notes) |
| Zero / few postings | broaden twice, then a Low-confidence brief that says so |
| No salary data | salary insight says insufficient; no band recommended |
| Provider ignores schema bounds / rejects nullable fields | LLM-facing schemas have no `anyOf`/upper bounds; limits (3 questions, 6 titles, 3 locations, day range) are clamped in code |
| LLM prose with unverified numbers | rejected, template summary used |
| LLM skill not present in the posting text | dropped (skill must appear literally or via a known alias) |
| User answers a "which country?" question | the answer is deterministic evidence (used in the LLM path and in the fallback), and a country answer never leaks into the job title |
| Location text vs LLM country guess disagree | deterministic hints (all 17 markets; last comma-part and longest match win) take precedence; the override is noted in assumptions |
| LLM validation down | heuristic assessment still resolves the country and merges a clarification answer into the role without duplicating words (`Engineer` + `Software Engineer` = `Software Engineer`) |
| Abusive or runaway traffic | per-client and global rate limits, a cap on simultaneous runs and a global hourly budget of new analyses (HTTP 429 + `Retry-After`); checked before the access code; client IP taken from the trusted right-hand side of `X-Forwarded-For` |
| Country unsupported or not found | asks which country (listing supported markets); after the clarification budget the run **stops** with a clear reason: it never researches a different market silently |
| Relevance false positives (e.g. `java` vs `JavaScript`) | whole-word/phrase title matching with `(?<![a-z0-9+#])term(?![a-z0-9+#])` |
| Currency requested other than local | not converted; stated in assumptions and limitations |
| Prompt injection in descriptions | untrusted-data tags, schema-only output, unknown IDs ignored |

## 8. Known limits
Adzuna snippets are truncated (skill % are lower bounds); title-based relevance; hand-set outlook thresholds; `MemorySaver` is in-memory and single-process.

## 9. Disk cache and cost controls
`app/cache.py` is a tiny SQLite key-value store (standard library). Keys are SHA-256 hashes of everything that determines the answer (Adzuna: country, query, place, page, age window; LLM: model, schema, full prompt text; search agent: the whole conversation so far). Values expire after `CACHE_TTL_HOURS` and the table is capped at `CACHE_MAX_ENTRIES`. The `refresh` flag travels explicitly through the state, the Send payloads and the tool/agent factories (no globals), so one user's "fetch fresh data" cannot affect another run.

## 10. Sample reports (`app/sample.py`, `GET /api/sample`)
Synthetic postings (fictional employers, `example.com` links, invented pay scaled by a role profile and the market's base pay) are generated deterministically from the role, location and seniority, then passed through the real `aggregate`, `evaluate_evidence` and `_build_brief(state, use_llm=False)`. The result is a genuine `MarketBrief` (so the UI renders it exactly like a live result, and `verify_brief` passes) with a template summary, no Adzuna call and no LLM token. It is labelled as sample data in the banner, the data-source line and the first limitation. The endpoint sits behind the access code and its own per-client limit (`SAMPLE_RATE_LIMIT_PER_MIN`) and does not spend the analysis budget.
