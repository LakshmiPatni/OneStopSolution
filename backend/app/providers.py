"""Calls models through LiteLLM: effort scaling, streaming, failover, usage logging, and Ollama discovery."""
import asyncio
import os
import time
from typing import AsyncIterator

import httpx
import litellm

from app import db
from app.registry import ModelSpec

# Ignore request params a given provider does not support instead of erroring.
litellm.drop_params = True
litellm.suppress_debug_info = True

OLLAMA_BASE = os.getenv("OLLAMA_API_BASE", "http://localhost:11434").rstrip("/")
# Per-stage limit: a stuck call fails over after this many seconds instead of hanging the request.
STAGE_TIMEOUT = float(os.getenv("STAGE_TIMEOUT", "25"))

# In-memory circuit breaker: model_id -> monotonic expiry timestamp.
# 429 / rate_limited -> 60s cooldown; timeout -> 120s cooldown.
MODEL_COOLDOWNS: dict[str, float] = {}


def is_cooled_down(model_id: str) -> bool:
    exp = MODEL_COOLDOWNS.get(model_id)
    if exp is None:
        return False
    if time.monotonic() >= exp:
        MODEL_COOLDOWNS.pop(model_id, None)
        return False
    return True


def mark_cooldown(model_id: str, status: str) -> None:
    if status == "rate_limited":
        MODEL_COOLDOWNS[model_id] = time.monotonic() + 60.0
    elif status == "timeout":
        MODEL_COOLDOWNS[model_id] = time.monotonic() + 120.0


def filter_ready(specs: list[ModelSpec]) -> list[ModelSpec]:
    """Return candidates not currently in circuit-breaker cooldown."""
    return [s for s in specs if not is_cooled_down(s.id)]

# Effort scaling. The mediator picks low / medium / high; each level sets sampling and output limits.
EFFORT_SETTINGS = {
    "low": {
        "temperature": 0.2,
        "max_tokens": 1024,
        "system": "Answer concisely and directly. No preamble, no filler.",
    },
    "medium": {
        "temperature": 0.4,
        "max_tokens": 4096,
        "system": "Answer with balanced depth: give the answer, then the key reasoning or steps briefly.",
    },
    "high": {
        "temperature": 0.6,
        "max_tokens": 8192,
        "system": "Reason carefully. Work through the problem step by step, check the result before you state it, "
                  "and call out assumptions and edge cases.",
    },
}


class AllModelsFailed(Exception):
    def __init__(self, attempts: list[dict]):
        super().__init__("All candidate models failed")
        self.attempts = attempts


def classify_error(exc: Exception) -> str:
    """Map a provider exception to a telemetry status."""
    name = type(exc).__name__.lower()
    text = str(exc).lower()
    if "ratelimit" in name or "429" in text or "rate limit" in text:
        return "rate_limited"
    if "timeout" in name or "timed out" in text:
        return "timeout"
    if "connection" in name or "connect" in text or "unreachable" in text:
        return "offline"
    return "error"


def build_kwargs(spec: ModelSpec, messages: list[dict], effort: str, stream: bool, max_tokens: int | None = None) -> dict:
    cfg = EFFORT_SETTINGS[effort]
    system = {"role": "system", "content": "You are a helpful assistant. " + cfg["system"]}
    kwargs = {
        "model": spec.litellm_model,
        "messages": [system, *messages],
        "temperature": cfg["temperature"],
        "max_tokens": max_tokens or cfg["max_tokens"],
        "timeout": spec.timeout,
        "stream": stream,
    }
    if spec.api_base:
        kwargs["api_base"] = spec.api_base
    if spec.api_key_env:
        # Each model gets its own key, e.g. Riva Translate uses NVIDIA_RIVA_API_KEY, Nemotron uses NVIDIA_NIM_API_KEY.
        key = os.getenv(spec.api_key_env)
        if not key:
            raise RuntimeError(f"{spec.api_key_env} is not set")
        kwargs["api_key"] = key
    if spec.supports_reasoning_effort:
        kwargs["reasoning_effort"] = effort  # native reasoning control
    elif effort == "high":
        # No native reasoning flag: ask for an explicit step-by-step check instead.
        system["content"] += " Before answering, verify each step; if something fails the check, fix it first."
    return kwargs


async def call_model(spec: ModelSpec, messages: list[dict], effort: str, max_tokens: int | None = None) -> str:
    """Single non-streaming completion, capped at spec.timeout (or STAGE_TIMEOUT) seconds."""
    timeout_s = float(spec.timeout or STAGE_TIMEOUT)
    try:
        response = await asyncio.wait_for(
            litellm.acompletion(**build_kwargs(spec, messages, effort, stream=False, max_tokens=max_tokens)),
            timeout_s,
        )
        return response.choices[0].message.content or ""
    except Exception as exc:
        mark_cooldown(spec.id, classify_error(exc))
        raise


async def stream_model(spec: ModelSpec, messages: list[dict], effort: str) -> AsyncIterator[str]:
    """Yield text deltas as the model produces them. Each wait is capped at spec.timeout (or STAGE_TIMEOUT)."""
    timeout_s = float(spec.timeout or STAGE_TIMEOUT)
    try:
        response = await asyncio.wait_for(
            litellm.acompletion(**build_kwargs(spec, messages, effort, stream=True)),
            timeout_s,
        )
        chunks = response.__aiter__()
        while True:
            try:
                chunk = await asyncio.wait_for(chunks.__anext__(), timeout_s)
            except StopAsyncIteration:
                break
            delta = chunk.choices[0].delta.content if chunk.choices else None
            if delta:
                yield delta
    except Exception as exc:
        mark_cooldown(spec.id, classify_error(exc))
        raise


async def run_with_failover(
    candidates: list[ModelSpec], messages: list[dict], effort: str
) -> tuple[ModelSpec, str, list[dict]]:
    """Try each non-cooled-down candidate in order. Any error moves to the next one."""
    attempts: list[dict] = []
    for spec in candidates:
        if is_cooled_down(spec.id):
            attempts.append({"model": spec.id, "status": "cooldown_skipped", "latency_ms": 0})
            continue
        started = time.monotonic()
        try:
            text = await call_model(spec, messages, effort)
            latency = round((time.monotonic() - started) * 1000)
            db.record_usage(spec.id, "ok", latency)
            attempts.append({"model": spec.id, "status": "ok", "latency_ms": latency})
            return spec, text, attempts
        except Exception as exc:  # any provider failure should fail over
            status = classify_error(exc)
            mark_cooldown(spec.id, status)
            db.record_usage(spec.id, status, None, str(exc))
            attempts.append({"model": spec.id, "status": status, "error": f"{type(exc).__name__}: {str(exc)[:200]}"})
    raise AllModelsFailed(attempts)


async def fetch_ollama_tags() -> list[dict]:
    """Return the models Ollama has installed right now (GET /api/tags). Empty list if Ollama is offline."""
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            res = await client.get(f"{OLLAMA_BASE}/api/tags")
            res.raise_for_status()
            return res.json().get("models", [])
    except Exception:
        return []
