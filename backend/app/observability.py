"""Logging + per-node timing. For full tracing set LANGSMITH_TRACING=true and LANGSMITH_API_KEY (LangChain reads them)."""
import functools, logging, os, time

log = logging.getLogger("scout")


def setup_logging():
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def timed(fn, name: str):
    """Log how long each graph node takes (also logs nodes that pause via interrupt)."""
    @functools.wraps(fn)
    def wrapper(state):
        t = time.perf_counter()
        try:
            return fn(state)
        finally:
            log.info("node=%s duration=%.2fs", name, time.perf_counter() - t)
    return wrapper
