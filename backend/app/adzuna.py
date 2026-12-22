"""Adzuna jobs API exposed as a LangChain @tool (bound to the LLM in the search subgraph)."""
from __future__ import annotations

import json
import time
import httpx
from langchain_core.tools import tool

from . import cache, config

BASE = "https://api.adzuna.com/v1/api/jobs"


class AdzunaAuthError(RuntimeError):
    """Bad / missing credentials: retrying is pointless, surface loudly."""


def fetch_page(country: str, what: str, where: str, page: int, max_days_old: int,
               results_per_page: int = 50, client: httpx.Client | None = None, sleep=time.sleep, refresh: bool = False) -> dict:
    """One Adzuna call with bounded retry + exponential backoff on 429 / 5xx / timeouts."""
    if not (config.ADZUNA_APP_ID and config.ADZUNA_APP_KEY):
        raise AdzunaAuthError("ADZUNA_APP_ID / ADZUNA_APP_KEY are not set")
    ckey = cache.make_key("adzuna", country, what.strip().lower(), where.strip().lower(), page, max_days_old, results_per_page)
    if not refresh and (hit := cache.get("adzuna", ckey)):                     # saved response: no API call
        cache.note_call("adzuna", True)
        return {**json.loads(hit), "_from_cache": True}
    if page > 1 and not refresh and (first := cache.get("adzuna", cache.make_key("adzuna", country, what.strip().lower(), where.strip().lower(), 1, max_days_old, results_per_page))):
        total = json.loads(first).get("count")
        if isinstance(total, int) and total <= results_per_page * (page - 1):   # page 1 already returned every match: this page is certainly empty
            cache.note_call("adzuna", True); cache.note_event("adzuna_skipped")
            return {"count": total, "results": [], "_from_cache": True, "_skipped": True}
    cache.note_call("adzuna", False)                                           # one logical (paid/quota) Adzuna call
    params = {
        "app_id": config.ADZUNA_APP_ID, "app_key": config.ADZUNA_APP_KEY,
        "results_per_page": results_per_page, "what": what, "where": where,
        "max_days_old": max_days_old, "sort_by": "date", "content-type": "application/json",
    }
    url = f"{BASE}/{country}/search/{page}"
    own = client is None
    client = client or httpx.Client(timeout=config.API_TIMEOUT_S)
    last = None
    try:
        for attempt in range(config.API_MAX_RETRIES):
            try:
                r = client.get(url, params=params)
                if r.status_code in (401, 403):
                    raise AdzunaAuthError(f"Adzuna rejected credentials (HTTP {r.status_code})")
                if r.status_code == 429 or r.status_code >= 500:
                    last = f"HTTP {r.status_code}"
                elif r.status_code >= 400:
                    raise ValueError(f"Adzuna HTTP {r.status_code}: {r.text[:200]}")
                else:
                    data = r.json()
                    if not isinstance(data, dict) or "results" not in data:
                        raise ValueError("Unexpected Adzuna response shape")
                    if data.get("results"):
                        cache.put("adzuna", ckey, json.dumps(data))
                    else:                                                      # a real "no postings" answer is valid: remember it briefly
                        cache.note_event("adzuna_empty")
                        cache.put("adzuna", ckey, json.dumps(data), ttl_hours=config.CACHE_EMPTY_TTL_HOURS)
                    return data
            except (httpx.TimeoutException, httpx.TransportError) as e:
                last = f"{type(e).__name__}"
            sleep(2 ** attempt)     # 1s, 2s, 4s
        raise RuntimeError(f"Adzuna failed after {config.API_MAX_RETRIES} attempts ({last})")
    finally:
        if own:
            client.close()


def make_search_tool(country: str, refresh: bool = False):
    """Build the tool with the country fixed by the graph (the LLM must not guess it)."""

    @tool(response_format="content_and_artifact")
    def search_jobs(keywords: str, location: str, page: int = 1, max_days_old: int = 30):
        """Search real, current job postings (Adzuna).

        Args:
            keywords: job title / search phrase, e.g. "senior backend engineer".
            location: city, state or region, e.g. "Bangalore" or "Texas".
            page: result page, starting at 1 (50 results per page).
            max_days_old: only postings newer than this many days.
        """
        try:
            data = fetch_page(country, keywords, location, max(1, int(page)), max(1, int(max_days_old)), refresh=refresh)
        except AdzunaAuthError as e:               # fatal: flagged in the artifact, graph raises
            return f"FATAL: {e}. Do not retry.", {"results": [], "fatal": str(e)}
        except Exception as e:                    # timeouts / rate limits exhausted / bad response (never cached)
            cache.note_event("adzuna_failed")
            return f"ERROR: {e}. Try a different query or stop.", {"results": [], "error": str(e), "query": [keywords, location, page]}
        results = data.get("results", [])
        summary = (f"{len(results)} postings returned (total matching: {data.get('count', '?')}) "
                   f"for '{keywords}' in '{location}', page {page}.")
        if data.get("_skipped"):
            summary += " No further pages: every matching posting was already returned."
        elif not results:
            summary += " No results: try broader keywords or a wider location."
        return summary, {"results": results, "count": data.get("count"), "query": [keywords, location, page], "from_cache": bool(data.get("_from_cache"))}

    return search_jobs
