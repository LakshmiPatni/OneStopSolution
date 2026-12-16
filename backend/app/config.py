"""Loads environment variables and the model registry file."""
import os
from pathlib import Path

import yaml
from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BACKEND_DIR / ".env")

MODELS_FILE = BACKEND_DIR / "models.yaml"

# Mediator fallback chain, in order, when the NVIDIA Perplexity decider is unavailable.
# Each entry is a registry id. Missing or keyless entries are skipped, then the rule-based router runs.
MEDIATOR_CHAIN = [
    m.strip()
    for m in os.getenv("MEDIATOR_CHAIN", "groq-gpt-oss-20b,ollama-llama3.2-3b").split(",")
    if m.strip()
]
# Timeout for the decider call, in seconds
DECIDER_TIMEOUT = float(os.getenv("DECIDER_TIMEOUT", "45"))  # the hosted decider took 15-26s in testing
# Set USE_LLM_MEDIATOR=true in .env to let a model read the registry and pick; otherwise use the rule-based router.
USE_LLM_MEDIATOR = os.getenv("USE_LLM_MEDIATOR", "false").lower() == "true"


def load_registry_file() -> list[dict]:
    with MODELS_FILE.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f)["models"]
