"""LLM access + a robust structured-output helper (bounded retries, optional fallback)."""
from __future__ import annotations
import logging
from typing import Callable, Optional, Type, TypeVar
from pydantic import BaseModel
import json
from . import cache, config

log = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)
_llm = None


def _kwargs() -> dict:
    return {"temperature": float(config.LLM_TEMPERATURE)} if config.LLM_TEMPERATURE != "" else {}


def get_llm():
    """Lazily build the chat model. Tests monkeypatch this function."""
    global _llm
    if _llm is None:
        from langchain.chat_models import init_chat_model
        _llm = init_chat_model(config.LLM_MODEL, **_kwargs())
    return _llm


_fallback = None


class LLMNotConfigured(RuntimeError):
    """The language model cannot be created (missing key, missing provider package, unknown model name...)."""


def ensure_llm() -> None:
    """Fail fast, with a readable message, BEFORE any question is asked or token spent. Transient model failures later in a run are
    handled by retries/fallbacks; a configuration problem is not something a fallback should hide."""
    try:
        get_llm()
    except Exception as e:
        import re
        why = " ".join(str(e).split()).split("[type=")[0].strip()
        why = re.sub(r"^\d+ validation errors? for \w+ (Value error, )?", "", why)[:300]       # drop pydantic boilerplate
        raise LLMNotConfigured(f"The language model is not configured (LLM_MODEL={config.LLM_MODEL}): {why} "
                               "Set the provider's API key (e.g. GOOGLE_API_KEY, ANTHROPIC_API_KEY or OPENAI_API_KEY) in backend/.env or the host's environment, "
                               "install the provider package, and check LLM_MODEL.") from e


def get_fallback_llm():
    global _fallback
    if _fallback is None and config.LLM_FALLBACK_MODEL:
        from langchain.chat_models import init_chat_model
        _fallback = init_chat_model(config.LLM_FALLBACK_MODEL, **_kwargs())
    return _fallback


def structured_call(schema: Type[T], messages: list, retries: Optional[int] = None,
                    fallback: Optional[Callable[[], T]] = None, fresh: bool = False) -> T:
    """Call the LLM with a Pydantic schema (with_structured_output). Retries on malformed
    output; if still failing, use `fallback` or re-raise. Never returns unvalidated data."""
    retries = config.LLM_MAX_RETRIES if retries is None else retries
    ckey = cache.make_key("llm", config.LLM_MODEL, schema.__name__, schema.model_json_schema(), [(m.type, str(m.content)) for m in messages])
    if not fresh and (hit := cache.get("llm", ckey)):                         # saved answer: no tokens spent
        try:
            saved = schema.model_validate_json(hit)
            cache.note_call("llm", True)                                      # counted as saved only if the entry was really usable
            return saved
        except Exception:
            log.warning("ignoring unreadable cache entry for %s", schema.__name__)
    last: Exception | None = None
    getters = [get_llm] + ([get_fallback_llm] if config.LLM_FALLBACK_MODEL else [])   # primary, then optional fallback model
    for getter in getters:
        for attempt in range(retries + 1):
            try:
                cache.note_call("llm", False)                                  # every live attempt (retries included) is a paid call
                out = getter().with_structured_output(schema).invoke(messages)
                if isinstance(out, dict):
                    out = schema.model_validate(out)
                if not isinstance(out, schema):
                    raise ValueError(f"LLM returned {type(out).__name__}, expected {schema.__name__}")
                cache.put("llm", ckey, out.model_dump_json())                 # only validated LLM output is cached (never fallbacks)
                return out
            except Exception as e:       # ValidationError, OutputParserException, API errors
                last = e
                log.warning("structured_call(%s) %s attempt %d failed: %s", schema.__name__, getter.__name__, attempt + 1, e)
    if fallback is not None:
        return fallback()
    raise RuntimeError(f"LLM failed to produce valid {schema.__name__}: {last}")
