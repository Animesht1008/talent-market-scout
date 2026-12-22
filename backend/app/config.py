"""Central configuration. All values can be overridden via environment / .env."""
import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

ADZUNA_APP_ID = os.getenv("ADZUNA_APP_ID", "")
ADZUNA_APP_KEY = os.getenv("ADZUNA_APP_KEY", "")
# Any "provider:model" string understood by langchain's init_chat_model, e.g.
#   google_genai:gemini-3.5-flash-lite | anthropic:claude-haiku-5-5 | openai:<current small model>
# Model names are retired often: check your provider's model list before running.
LLM_MODEL = os.getenv("LLM_MODEL", "google_genai:gemini-3.5-flash-lite")
# Empty = do not send a temperature (newer models ignore or reject it). Set e.g. 0 only if your model accepts it.
LLM_TEMPERATURE = os.getenv("LLM_TEMPERATURE", "")

LLM_FALLBACK_MODEL = os.getenv("LLM_FALLBACK_MODEL", "")      # optional second model used if the primary keeps failing
MAX_CONCURRENCY = int(os.getenv("MAX_CONCURRENCY", "3"))        # parallel batch workers (protects free-tier rate limits)
TARGET_POSTINGS = min(500, max(5, int(os.getenv("TARGET_POSTINGS", "30"))))   # relevant postings we want
MAX_BROADEN_ATTEMPTS = 2                                      # spec: at most 2 retries
MAX_CLARIFY_ROUNDS = 2                                        # bounded clarification loop
BATCH_SIZE = int(os.getenv("BATCH_SIZE", "40"))               # postings per LLM batch
# Adzuna calls the model may make per search round. One 50-result page usually reaches the 30-posting target, so the default is low to
# protect a small free-tier quota: worst case = (1 + MAX_BROADEN_ATTEMPTS) rounds x this cap = 6 calls per run.
MAX_TOOL_CALLS_PER_ROUND = max(1, int(os.getenv("MAX_TOOL_CALLS_PER_ROUND", "2")))
LLM_MAX_RETRIES = int(os.getenv("LLM_MAX_RETRIES", "1"))                     # extra attempts per model when a structured LLM call is malformed
API_MAX_RETRIES = 3
API_TIMEOUT_S = 15

# country code -> (currency, adzuna supported)
COUNTRY_CURRENCY = {
    "in": "INR", "us": "USD", "gb": "GBP", "ca": "CAD", "au": "AUD", "sg": "SGD",
    "de": "EUR", "fr": "EUR", "nl": "EUR", "at": "EUR", "es": "EUR", "it": "EUR",
    "pl": "PLN", "br": "BRL", "mx": "MXN", "nz": "NZD", "za": "ZAR",
}

# Optional shared passcode protecting /api/*. Empty = open (local dev). Set it on any public deployment.
ACCESS_CODE = os.getenv("ACCESS_CODE", "")

# --- abuse protection (application level; NGINX is not in the path on Render). 0 disables a check.
RATE_LIMIT_PER_MIN = int(os.getenv("RATE_LIMIT_PER_MIN", "6"))              # API calls per client per minute
GLOBAL_RATE_LIMIT_PER_MIN = int(os.getenv("GLOBAL_RATE_LIMIT_PER_MIN", "30"))  # API calls from everyone per minute
MAX_CONCURRENT_RUNS = int(os.getenv("MAX_CONCURRENT_RUNS", "3"))             # agent runs executing at once
TRUSTED_PROXY_HOPS = int(os.getenv("TRUSTED_PROXY_HOPS", "1"))               # proxies in front of the app (Render: 1; +1 if behind Cloudflare)
SAMPLE_RATE_LIMIT_PER_MIN = int(os.getenv("SAMPLE_RATE_LIMIT_PER_MIN", "30"))         # sample-report requests per client per minute (free, CPU only)
PAUSED_RUN_TTL_MINUTES = int(os.getenv("PAUSED_RUN_TTL_MINUTES", "60"))        # an abandoned (never resumed) paused run is dropped from memory after this long
MAX_RUNS_PER_HOUR = int(os.getenv("MAX_RUNS_PER_HOUR", "30"))                  # new analyses per hour across ALL clients: hard cap on LLM/Adzuna spend

# --- disk cache (SQLite file in CACHE_DIR). Saves Adzuna calls and LLM tokens on repeated requests. Delete the folder to clear it.
CACHE_ENABLED = os.getenv("CACHE_ENABLED", "true").lower() in ("1", "true", "yes", "on")
CACHE_DIR = os.getenv("CACHE_DIR", str(Path(__file__).resolve().parents[1] / ".cache"))
CACHE_TTL_HOURS = float(os.getenv("CACHE_TTL_HOURS", "24"))                 # 0 or negative disables reads; job postings change daily, so keep it short
CACHE_EMPTY_TTL_HOURS = float(os.getenv("CACHE_EMPTY_TTL_HOURS", "1"))      # a genuinely empty Adzuna answer is remembered for a shorter time
CACHE_MAX_ENTRIES = int(os.getenv("CACHE_MAX_ENTRIES", "3000"))
