# Deployment

## Local
```bash
cd backend && pip install -r requirements.lock.txt && cp ../.env.example .env   # fill keys (use requirements.txt for the newest compatible versions)
uvicorn app.main:app --port 8000        # UI + API at http://localhost:8000
```

## Docker
```bash
docker build -f deploy/Dockerfile -t talent-scout .
docker run --env-file backend/.env -p 8000:8000 talent-scout
```
## Docker Compose with NGINX (TLS termination / rate limit)
`docker compose -f deploy/docker-compose.yml up --build` → http://localhost. Add Certbot for HTTPS on a VM.

## Render (simplest public link)
Push to GitHub → Render → New → Blueprint → select the repo (`render.yaml`). Set `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` and your LLM key in the dashboard.
Free instances sleep; open the URL once before a demo.

## Disk cache on a server
The cache lives in `backend/.cache/cache.sqlite3` (override with `CACHE_DIR`). It is git-ignored and excluded from the Docker image. On Render's free plan the container disk is not persistent, so the cache is rebuilt after each restart or redeploy (harmless: it only saves tokens). To keep it across restarts, mount a persistent disk and point `CACHE_DIR` at it. It contains public job-posting data and model outputs for requests made on that server; it contains no keys. Empty Adzuna answers are kept only `CACHE_EMPTY_TTL_HOURS` (default 1). Clear everything with `python -m app.cache clear`. Set `CACHE_ENABLED=false` to turn it off, or `CACHE_TTL_HOURS` to change how long results are reused (default 24).

## Memory
The checkpointer is in memory, so the app deletes a run's checkpoints as soon as the run finishes, fails or errors, and drops paused runs nobody resumed after `PAUSED_RUN_TTL_MINUTES` (default 60). This keeps a small free instance from filling up over days. A restart still loses paused runs (documented limitation).

## Rate limiting: which layer protects what
- **Render (and any plain `uvicorn` deployment): the app's own limiter protects you.** NGINX is *not* in the path there, so `deploy/nginx.conf` limits do nothing on Render. The built-in limiter (`RATE_LIMIT_PER_MIN`, `GLOBAL_RATE_LIMIT_PER_MIN`, `MAX_CONCURRENT_RUNS`) always runs.
- **Behind NGINX/Docker Compose:** both layers apply. Set `TRUSTED_PROXY_HOPS` to the number of proxies in front of the app (Render: 1; add 1 if a CDN such as Cloudflare is also in front), otherwise every user may share one bucket. The global limit and run cap hold regardless of IP spoofing.
- A global **hourly budget of new analyses** (`MAX_RUNS_PER_HOUR`, default 30) caps spend directly and ignores the caller, so it holds even if an IP is faked. Invalid requests and resumes of an already-started run don't use it.
- Do **not** start uvicorn with `--forwarded-allow-ips='*'` to "fix" client IPs: uvicorn then trusts the LEFT-most `X-Forwarded-For` entry, which the caller controls, and anyone could get a fresh rate-limit bucket per request. The app reads the right-hand (proxy-appended) side itself via `TRUSTED_PROXY_HOPS`.
- Limits are in-memory per process (single worker) and reset on restart.

## Protect a public deployment
Set `ACCESS_CODE` in the host's environment variables. The UI then shows an unlock screen and a Sign out link; API calls without the code get 401. Also set a spending limit with your LLM provider.

## Image hygiene and health checks
- `.dockerignore` (repo root) keeps `.env`, virtualenvs, tests, docs and samples out of the Docker image, so keys are never baked in. Pass secrets as environment variables.
- The container listens on `$PORT` (Render sets it; default 8000) and exposes `GET /health` for the platform health check (configured in `render.yaml`).
- CI (`.github/workflows/ci.yml`) runs the offline tests on every push and verifies any committed sample briefs.

## LLM configuration on the host
Set `LLM_MODEL` (model names are retired often; confirm yours exists in the provider's model list) plus the matching API key. Leave `LLM_TEMPERATURE` empty unless your model accepts it. Optionally set `LLM_FALLBACK_MODEL` and keep `MAX_CONCURRENCY` low on free tiers. Dependencies are pinned in `backend/requirements.lock.txt` (the Docker image and CI install from it). If you add a provider package (e.g. `langchain-anthropic`), run `pip install` it and regenerate the lock with `pip freeze > requirements.lock.txt`.

## Must-know constraints
1. **Single worker.** `MemorySaver` is per-process; multiple workers would lose paused runs. For scale use `PostgresSaver`.
2. **Timeouts.** A run can take 30-90 s. NGINX/platform timeouts must exceed that (see `deploy/nginx.conf`); the UI uses a streamed response so progress appears immediately.
3. **Secrets** only in environment variables, never in git.
4. Restarting the server loses paused runs (documented limitation).
5. Docker/NGINX files are provided but were not executed in the authoring sandbox; run them once before relying on them.
