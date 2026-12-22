# API

| Method | Path | Body | Returns |
|---|---|---|---|
| POST | `/api/runs` | `{role, location, seniority?, work_mode?, expected_salary? (e.g. "12 LPA"), review_plan?}` | JSON status |
| POST | `/api/runs/{thread_id}/resume` | `{value: [...answers] \| {"approved":true} \| {"plan":{...}}}` | JSON status |
| POST | `/api/runs/stream` | same as `/api/runs` | NDJSON events |
| POST | `/api/runs/{thread_id}/resume/stream` | same as resume | NDJSON events |
| GET | `/` | | web UI |
| GET | `/api/sample?role=&location=&seniority=` | | role-specific SAMPLE brief + markdown built from synthetic postings (no Adzuna, no LLM); access code applies; own limit `SAMPLE_RATE_LIMIT_PER_MIN` |
| GET | `/health` | | `{"status":"ok"}` (always open; used by platform health checks) |
| GET | `/api/auth/status` | | `{required: bool}` |
| POST | `/api/auth/check` | header `X-Access-Code` | `{ok: true}` or 401 |

The brief's `run_notes.rejected_title_examples` lists the most common titles the relevance filter rejected.

Limits: `role` and `location` max 100 characters, `seniority` 60, `work_mode` 20, `currency` 10, `expected_salary` 40 (HTTP 422 beyond that); each clarification answer is cut at 300 characters.

Request notes: `refresh` (bool, default false) ignores saved results for this run and fetches fresh data (more tokens); the default reuses results saved on the server's disk cache for up to `CACHE_TTL_HOURS`.

Request notes: the UI label "Experience" maps to the `seniority` field; `expected_salary` is free text (`"12 LPA"`, `"120k"`, `"1,200,000"`), interpreted as an annual figure in the local currency (a bare number below 1,000 is read as LPA for INR).

**Status JSON**: `{thread_id, status: "needs_input"|"completed"|"failed", interrupt?, brief?, markdown?, reason?}`. `failed` (with a human-readable `reason`) is returned when the market cannot be determined; nothing was fetched.
`interrupt.type` is `clarification` (`questions[]`) or `plan_approval` (`plan{}`).
**NDJSON events** (one JSON per line): `{"type":"progress","node","detail"}` … then `{"type":"result", ...status}` or `{"type":"error","detail"}`.
Errors: 429 too many requests (header `Retry-After` seconds), the global hourly budget of new analyses is used up, or the server is already running its maximum number of analyses; 422 missing role/location; 404 unknown/finished thread on resume; 502 jobs-API credential problem (non-stream).

**Access code (optional).** If `ACCESS_CODE` is set, all `/api/runs*` calls must send header `X-Access-Code: <code>` (else 401). `GET /api/auth/status` → `{required}`; `POST /api/auth/check` validates a code. `/health` and `/` stay open. This is a shared passcode, not user accounts.
