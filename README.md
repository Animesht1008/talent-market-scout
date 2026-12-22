# Talent Market Scout

A human-in-the-loop **LangGraph** agent that turns a hiring request ("Data Analyst, Bangalore") into an evidence-backed
talent-market brief (JSON + Markdown) built from **real Adzuna job postings**. Every number is computed in Python from
posting data; the LLM only plans, extracts skills and phrases the narrative.

## Project structure
```
backend/app/   config, state, schemas (Pydantic), prompts, llm, adzuna (@tool), cache (disk), sample (role-specific sample reports), markets (country hints), ratelimit, nodes, search_agent (ReAct subgraph),
               processing (pure functions), report, graph, observability, main (FastAPI)
backend/evals/ verify_brief.py (re-derives figures AND rule-based judgements from the brief's appendix), check_samples.py (gate for the 2 required sample runs)
backend/       generate_samples.py (one command: both sample runs + check), requirements.txt (flexible), requirements.lock.txt (exact tested versions)
backend/tests/ 191 offline tests (graph, processing, API, Adzuna client, verifier, review-fix regressions, rate limiting, country hints, disk cache, call caps, sample reports)
frontend/      index.html (dashboard UI, no build step); frontend/tests/ (UI checks in a simulated browser)
backend/tests/fake_backend.py   the real app with a FAKE LLM and INVENTED postings: rehearse the UI with no keys (never for real research)
deploy/        Dockerfile, docker-compose.yml, nginx.conf        render.yaml, .dockerignore (root)
.github/       workflows/ci.yml (tests + sample verification on every push)
docs/          architecture.md, deployment.md, api.md, evaluation.md        samples/  the two required runs
```

## Graph
```
START → intake → validate_request ──needs clarification──▶ clarify (interrupt) ─┐
              ▲                    └─clear─▶ plan_search → approve_plan (optional interrupt) → search_round
              └──────────────────────────────────────────────────────────────────┘                │
 search_round (subgraph: LLM + bound @tool search_jobs ⇄ ToolNode) → process_postings (normalise/dedupe/relevance)
   ── too few & <2 retries ─▶ broaden_search ─▶ search_round
   ── enough, or retries used ─▶ prepare_batches ─Send×N▶ analyse_batch ─▶ aggregate → evaluate_evidence → write_brief → END
```
Decision A (`route_request`) and Decision B (`route_postings`) are conditional edges in `backend/app/graph.py`.

## Setup
```bash
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.lock.txt   # exact versions the tests ran on (or requirements.txt for the latest compatible)
cp ../.env.example .env        # add ADZUNA keys + an LLM key
python -m pytest -q            # 191 offline tests (fake LLM + fake HTTP)
```
## Run
```bash
# CLI (prompts for clarification answers, or pre-supply with --answer)
python generate_samples.py            # real keys needed (pre-flight tells you what's missing): creates BOTH required sample runs, then checks them
# or one at a time:
python run.py "Data Analyst" "Bangalore" --out ../samples/clear_request
python run.py "Engineer" "Texas" --answer "Software Engineer" --out ../samples/ambiguous_request
python run.py "Data Analyst" "Bangalore" --review-plan          # second pause: approve/edit the plan
python run.py "Data Analyst" "Bangalore" --refresh               # ignore saved results: fetch fresh data (uses more tokens)
python run.py "Senior Backend Engineer" "Bangalore" --seniority "5+ years" --expected-salary "25 LPA"
# Web UI
uvicorn app.main:app --port 8000        # open http://localhost:8000
```
API: `POST /api/runs` → `{status: needs_input|completed, thread_id, interrupt|brief}`; `POST /api/runs/{thread_id}/resume {"value": [...]}`.

## Key design decisions
- **State**: typed `ScoutState` (`state.py`); list fields that several nodes/workers append to use `operator.add` reducers.
- **HITL**: `interrupt()` in `clarify` and (optional) `approve_plan`; `MemorySaver` + stable `thread_id`; resume via `Command(resume=...)`.
  After answers the graph loops back to `validate_request`, so a vague answer is re-asked (max 2 rounds, then proceeds with a disclosed assumption).
  `interrupt()` re-executes its node on resume, so no side effects precede it.
- **Tool calling**: `search_jobs` is a LangChain `@tool` (`content_and_artifact`) bound with `bind_tools` inside a ReAct subgraph; the LLM sees a short summary, full postings travel in the artifact. Country is fixed by the graph, not guessed by the LLM.
- **Batching**: relevant postings are split into batches of 40 and analysed in parallel with `Send`; demand/salary stats are computed once globally (no double-counting).
- **Structured output**: all LLM calls use Pydantic via `with_structured_output`, with bounded retries and deterministic fallbacks. LLM-facing schemas avoid nullable fields and hard upper bounds (some providers, notably Gemini, ignore or reject them); limits are clamped in code instead.
- **Grounding**: LLM prose is rejected if it contains a number absent from the computed facts; suggested title must come from observed/planned titles; hallucinated posting IDs are ignored; LLM-extracted skills must literally appear in the posting text to be counted.

## Traceability and robustness features
- JSON includes `analysed_postings` (every posting analysed: id, title, company, URL, level, salary) and per-skill `posting_ids`, so any figure can be re-derived.
- Seniority-aware: title-level mix, and a requested-level insight/salary band when enough data exists.
- Optional `LLM_FALLBACK_MODEL` (tried after the primary model's retries fail); `MAX_CONCURRENCY` caps parallel batch workers.
- Job descriptions are wrapped in `<posting>` tags and treated as untrusted data (prompt-injection hygiene).
- LLM-extracted skills only count if the skill (or a known alias) literally appears in that posting's text; unknown posting IDs are ignored.
- **Expected salary** (optional, e.g. `12 LPA`, `120k`, `1200000`): benchmarked as a percentile of disclosed salaries and used as a hiring-difficulty signal when it is below market (P25).
- Streaming progress (NDJSON) to the UI; `/health` endpoint; optional `ACCESS_CODE` for public deployments.
- CI (`.github/workflows/ci.yml`) runs the tests and re-verifies committed sample briefs; `.dockerignore` keeps `.env` and tests out of the Docker image.

## Configuration (`backend/.env`, see `.env.example`)
| Variable | Purpose |
|---|---|
| `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` | Adzuna credentials (required) |
| `LLM_MODEL` | `provider:model`, default `google_genai:gemini-3.5-flash-lite`; model names are retired often, check your provider's list |
| `GOOGLE_API_KEY` / `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` | key for the chosen provider |
| `LLM_FALLBACK_MODEL` | optional second model used if the primary keeps failing |
| `LLM_TEMPERATURE` | empty by default (newer models ignore/reject it); set only if your model accepts it |
| `TARGET_POSTINGS` | relevant postings wanted before analysis (default 30) |
| `MAX_CONCURRENCY` | parallel batch workers (default 3) |
| `ACCESS_CODE` | optional passcode protecting `/api/*` on public deployments |
| `RATE_LIMIT_PER_MIN`, `GLOBAL_RATE_LIMIT_PER_MIN`, `MAX_CONCURRENT_RUNS` | abuse limits (defaults 6 / 30 / 3; `0` disables a check) |
| `MAX_RUNS_PER_HOUR` | hard cap on NEW analyses per hour across all clients (default 30; `0` disables): the direct limit on LLM/Adzuna spend |
| `SAMPLE_RATE_LIMIT_PER_MIN` | sample-report requests per client per minute (default 30; free, separate from the analysis limits) |
| `PAUSED_RUN_TTL_MINUTES` | an abandoned (never resumed) paused run is dropped from server memory after this long (default 60) |
| `MAX_TOOL_CALLS_PER_ROUND` | Adzuna calls the model may make per search round (default 2, i.e. up to 100 raw postings per round) |
| `LLM_MAX_RETRIES` | extra attempts per model when a structured LLM answer is malformed (default 1) |
| `CACHE_EMPTY_TTL_HOURS` | how long a genuinely empty Adzuna answer is remembered (default 1; failures are never cached) |
| `CACHE_ENABLED`, `CACHE_DIR`, `CACHE_TTL_HOURS`, `CACHE_MAX_ENTRIES` | disk cache of Adzuna and LLM results (default on, `backend/.cache`, 24 hours, 3000 entries) |
| `TRUSTED_PROXY_HOPS` | proxies in front of the app used to find the real client IP in `X-Forwarded-For` (default 1; use 2 if something like Cloudflare sits in front of Render) |

## Policies (what the agent does and does not do)
- **Relevance:** a posting counts only if its title contains a plan term as a whole word/phrase (plural tolerated), so `java` does not match `JavaScript`; exclusion terms use the same rule.
- **Relevance transparency:** the brief's run notes (and Markdown) list the most common titles the relevance filter rejected, so you can see at a glance whether the filter is too strict for a role.
- **Currency:** pay is always reported in the local market currency, annual. A requested currency is accepted but **not converted** (no defensible exchange-rate source); this is stated in the brief's assumptions and limitations.
- **Market/country:** deterministic hints cover **all 17 supported markets** (country names, major cities, states/provinces; accent-insensitive; the last part of "City, Region" and the longest match win, so `Paris, Texas` is the US and `New Mexico` is not Mexico). Names that exist in two supported markets (e.g. Birmingham, Cambridge) are deliberately not hinted: the agent asks instead of guessing. The user's own answer to a "which country?" question counts as evidence too. This evidence **outranks the LLM's country guess**, which is only a fallback. If the country still cannot be determined the agent asks, and after the clarification budget **stops with a clear reason** (`status: failed`) instead of silently researching another market.
- **Abuse protection (works on Render, where NGINX is not in the path):** application-level limits on all `/api/*` calls: per client per minute (`RATE_LIMIT_PER_MIN`, default 6), globally (`GLOBAL_RATE_LIMIT_PER_MIN`, 30), simultaneous runs (`MAX_CONCURRENT_RUNS`, 3) and a **global hourly budget of new analyses** (`MAX_RUNS_PER_HOUR`, 30; it ignores the caller, so it still holds if an IP is faked; invalid requests and resumes don't spend it), returning HTTP 429 with `Retry-After`. The client IP is read from the trusted (right-hand) side of `X-Forwarded-For`; the Docker image deliberately does **not** use `uvicorn --forwarded-allow-ips='*'`, which would let callers fake their address. The limit check runs before the access-code check, so guessing the code is throttled too. Limits are in-memory and per process (we run one worker); they reset on restart. They complement, not replace, the access code and your LLM provider's spending cap.
- **Dependencies:** `requirements.lock.txt` pins the versions the tests ran on (Docker and CI use it); `requirements.txt` is the flexible list.
- **Sample runs:** `python evals/check_samples.py ../samples` fails unless both required runs exist, behave as specified (clear = no questions, ambiguous = pauses) and verify; CI runs it, so CI stays red until the samples are committed.

## Cost controls and saved results
- **Disk cache (`app/cache.py`, SQLite in `backend/.cache`, git-ignored):** successful Adzuna responses, validated LLM answers and the search agent's tool-call decisions are saved for `CACHE_TTL_HOURS` (default 24). Repeating the same request then makes **zero** Adzuna and **zero** LLM calls, and the run notes say how many Adzuna calls came from the cache. Failures and rule-based fallbacks are never cached; a genuinely empty Adzuna answer is remembered only briefly (`CACHE_EMPTY_TTL_HOURS`, default 1), and a request for page N is skipped without any API call when page 1 already showed there is no page N (found with the real benchmark: such calls used to be live on every repeat); a cache error can never break a run. A request that needs clarification still **pauses every time** (only the underlying calls are reused).
- **Fresh data on demand:** tick "Fetch fresh data" in the UI, or `--refresh` on the CLI / `"refresh": true` in the API, to bypass saved results for that run (it still saves the new results). `generate_samples.py` always uses `--refresh`. Run `python -m app.cache clear` (or delete `backend/.cache`) to clear everything; `python -m app.cache` shows what is saved. When a brief uses saved Adzuna pages it says so in its assumptions ("... came from a local cache (at most 24 h old), so the newest postings may be missing").
- **Lower call caps:** 2 Adzuna calls per search round (was 4), 1 LLM retry per model (was 2), and tighter abuse limits (see the table above). All are environment variables.
- **UI keeps your real result safe:** the sample report is built by the backend (`GET /api/sample`, `app/sample.py`): synthetic postings (invented employers, example.com links, invented pay scaled by a role profile and the market) are run through the **same deterministic pipeline as a live run** with a template summary, so it has the same structure, confidence tags and posting appendix as a real brief and even passes `evals/verify_brief.py`. It follows the role/location you typed, costs no Adzuna calls and no LLM tokens, and is labelled as sample data throughout. If the backend is unreachable (for example the HTML opened straight from a file) a role-aware preview is built in the browser instead. It has its own tab and never replaces your last real report. The real report is also kept for the browser tab session, so viewing the sample or refreshing the page does not force a paid re-run. "Download JSON" always downloads the real report.

## Server hygiene and the UI form
- **Memory:** a finished, failed or errored run is removed from the in-memory checkpointer immediately (otherwise every run would stay in memory until restart); a paused run that is never resumed expires after `PAUSED_RUN_TTL_MINUTES`. Request fields are length-limited (role/location 100 characters, experience 60, expected salary 40; clarification answers are cut at 300) and rejected with HTTP 422 beyond that.
- **Fail fast on missing configuration:** if the model key/provider or the Adzuna keys are missing, a run stops at its very first step with a readable message (HTTP 502 for the API, an error event in the stream, "Cannot run: ..." in the CLI) before any question is asked or token spent; a test proves no model call is made.
- **The form starts empty** (placeholders only), so nothing is pre-selected. Run with an empty role or location is explained in the page without a server call; the sample report with nothing typed shows a labelled example.
- **Try the UI with no keys:** `cd backend && python tests/fake_backend.py 8010` runs the real app against invented postings and a fake model. `frontend/tests/e2e_fake.test.js` drives the real page against it (35 checks: empty form, role-specific samples, real result kept when viewing the sample, reload restore, pause/resume, plan approval, failed run, fresh-data flag).

## Measuring what the cache and caps really save
Every Adzuna request, model call and search-agent decision is counted as **live** (paid) or **served from the cache** (`cache.usage()`).
- `python run.py ... --out DIR` prints the counts for that run and writes `DIR/usage.json`; `python evals/usage_report.py DIR ...` sums several runs.
- `python benchmark_usage.py [--repeats 10] [--request "Role|Location"]` runs your own workload on a **temporary empty cache** (your real cache is untouched) and prints live vs cached calls per run and the share avoided versus an uncached system doing the same analyses. The saving depends on the workload: if every repeat after the first is fully cached it is about `1 - 1/repeats` of calls (roughly 77% at 4 repeats of each request, 91% at 10, 95% at 20). Quote measured numbers together with the workload (how many analyses, how many distinct requests). The benchmark also prints why some Adzuna calls were live (returned no postings / failed / impossible page skipped).

## Confidence thresholds (rule-based, `processing.py`)
| Insight | High | Medium | Low |
|---|---|---|---|
| Volume / employers / recency | ≥30 relevant postings | 10–29 | <10 |
| Salary | ≥20 usable salaries | 8–19 | 3–7 (<3 ⇒ "insufficient"); downgraded one level if IQR > 80% of median |
| Skill | ≥10 mentions and sample ≥30 | ≥3 mentions and sample ≥10 | otherwise |

**Hiring outlook** (points): thin market <10 postings +3; ≥25 employers +2 (≥10: +1); ≥100 postings +1; median age ≥21 days +1.
≥4 Hard to fill, 2–3 Competitive, else Favourable. It is *directional*: postings measure demand, not candidate supply.

## Salary handling
Adzuna salaries are annual. Predicted salaries (`salary_is_predicted=1`) are excluded; missing ones stay missing; min>max or implausibly small
values are excluded and counted. Per-posting midpoint → median/P25/P75 (inclusive quartiles). No FX conversion; INR shown as LPA.

## Access control
No user accounts. For public deployments set `ACCESS_CODE`; the UI asks for it and the API requires `X-Access-Code`. Leave it empty for local use.

## Known limitations
- Adzuna descriptions are truncated snippets ⇒ skill percentages are lower bounds.
- Relevance is title-term matching (transparent, but can miss unusual titles).
- `MemorySaver` is in-memory: paused runs are lost on server restart.
- The outlook heuristic is a documented rule of thumb, not a calibrated model.
- Seniority and work mode are not API filters; they only influence search keywords.

## More documentation
[Architecture](docs/architecture.md) · [Deployment](docs/deployment.md) · [API](docs/api.md) · [Testing & evaluation](docs/evaluation.md) · [Write-up](writeup.md)
