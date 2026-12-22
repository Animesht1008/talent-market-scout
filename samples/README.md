# Sample runs (required deliverable)

These two folders must contain **real** outputs from your own keys (never hand-written or mocked):

```bash
cd backend
python generate_samples.py          # runs both scenarios with real Adzuna + LLM calls, then checks them
```
The generator always passes `--refresh`, so the samples are built from fresh Adzuna data and fresh LLM answers, never from the disk cache. First it runs a **pre-flight check** and tells you exactly which key is missing (Adzuna ID/key, or the key for your `LLM_MODEL` provider) instead of failing halfway. Then it creates, for each run, `market_brief.json`, `market_brief.md`, `clarifications.json` (empty for the clear request) and `run_notes.json`, then runs `evals/check_samples.py`, which fails unless:
- `clear_request` (Data Analyst, Bangalore) went straight through with **no** questions,
- `ambiguous_request` (Engineer, Texas) **did pause** and recorded the questions and answers,
- both briefs have postings and pass `verify_brief` (every figure, confidence tag, outlook and recommendation is reproducible from the brief's own appendix).

Read both briefs as a client would before committing. CI runs the same check, so it stays red until the samples are committed.
