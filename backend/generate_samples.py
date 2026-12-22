"""One command to create BOTH required sample runs with your real keys, then check them.
    python generate_samples.py            (run from the backend/ folder, with backend/.env filled in)
Uses real Adzuna + LLM calls (small cost). Review the outputs before committing."""
import os
import subprocess
import sys
from pathlib import Path

from app import config                       # loads backend/.env

ROOT = Path(__file__).resolve().parent.parent / "samples"
RUNS = [
    (["Data Analyst", "Bangalore", "--refresh"], ROOT / "clear_request"),
    (["Engineer", "Texas", "--answer", "Software Engineer", "--refresh"], ROOT / "ambiguous_request"),
]
PROVIDER_KEYS = {"google_genai": ("GOOGLE_API_KEY", "GEMINI_API_KEY"), "anthropic": ("ANTHROPIC_API_KEY",), "openai": ("OPENAI_API_KEY",)}


def missing_settings(env, model: str, adzuna_id: str, adzuna_key: str) -> list[str]:
    """Pre-flight: explain missing keys BEFORE spending time/money on a run that is certain to fail."""
    problems = []
    if not adzuna_id or not adzuna_key:
        problems.append("ADZUNA_APP_ID / ADZUNA_APP_KEY are empty in backend/.env (free keys: https://developer.adzuna.com/signup)")
    provider = model.split(":", 1)[0] if ":" in model else ""
    names = PROVIDER_KEYS.get(provider)
    if names and not any(env.get(n) for n in names):
        problems.append(f"No API key for LLM provider '{provider}' (LLM_MODEL={model}): set {' or '.join(names)} in backend/.env")
    return problems


def main() -> int:
    problems = missing_settings(os.environ, config.LLM_MODEL, config.ADZUNA_APP_ID, config.ADZUNA_APP_KEY)
    if problems:
        print("Cannot generate the samples yet:\n  - " + "\n  - ".join(problems))
        return 2
    for args, out in RUNS:
        print(f"\n=== {' '.join(args)} -> {out}")
        code = subprocess.call([sys.executable, "run.py", *args, "--out", str(out)])
        if code != 0:
            print(f"run failed (exit {code}); fix the error above and re-run")
            return code
    return subprocess.call([sys.executable, "evals/check_samples.py", str(ROOT)])


if __name__ == "__main__":
    sys.exit(main())
