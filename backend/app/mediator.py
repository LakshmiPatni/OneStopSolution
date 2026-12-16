"""Mediator: the single decision point for every request (text, image, PDF, code, web-grounded, edits, regenerations).

Two stages, with no bypasses:
  Stage 1, capability filtering (build the candidate pool):
    - image attached   -> vision models only (IMAGE_CANDIDATES)
    - PDF attached     -> only models whose context window fits the document
    - plain text       -> every available model
  Stage 2, decision: Perplexity Decider v1.3 picks the model (from the pool) and the effort level.
    It runs on every request. The Mediator steps down its resilience chain only if the Decider fails,
    times out, or is offline: Groq GPT-OSS 20B mediator -> local Llama 3.2 3B mediator -> rule-based router.
The only exception is a model the user picked by hand in the dropdown (handled in app/main.py).

Every decision carries a `trail` string for the Agent Activity timeline and the tier that made it.
"""
import json
import logging
import os
import re
import time
from dataclasses import dataclass

import httpx

from app import db
from app.agents import needs_web as _needs_web_heuristic
from app.config import DECIDER_TIMEOUT, MEDIATOR_CHAIN, USE_LLM_MEDIATOR
from app.providers import EFFORT_SETTINGS, call_model, classify_error, is_cooled_down
from app.registry import SPEED_SCORE, ModelSpec, Registry

log = logging.getLogger("mediator")

EFFORT_LEVELS = tuple(EFFORT_SETTINGS)  # ("low", "medium", "high"), defined with its settings in providers.py
DECIDER_URL = "https://integrate.api.nvidia.com/v1/decisions"
DECIDER_MODEL = "perplexity-ai/pplx-decider-v1.3"
DECIDER_USAGE_ID = "perplexity-decider"
GROQ_DECIDER_USAGE_ID = "groq-decider"
# Routing backend: 'groq' (default, fast, strict JSON) or 'perplexity' (hosted NVIDIA Decider, 23-44 s measured).
DECIDER_BACKEND = os.getenv("DECIDER_BACKEND", "groq").lower()
DECIDER_MODEL_ID = os.getenv("DECIDER_MODEL_ID", "groq-qwen3.8-27b")

VALID_INTENTS = (
    "quick_chat", "code_simple", "code_complex", "full_project",
    "debug", "vision", "translate", "image_gen", "video_gen", "web_research",
)
VALID_STRATEGIES = ("direct", "multi_agent", "council", "project_builder", "media")

LARGE_PROMPT_CHARS = 12_000
LARGE_PROMPT_CHAIN = [
    "nim-minimax-m3.1-flash",
    "gemini-3.5-flash-lite",
    "nim-qwen4-35b-a3b",
    "gemini-3.8-flash",
    "nim-nemotron-3.5-super-vl-120b",
    "nim-nemotron-3-ultra-550b",
    "openrouter-nemotron-3-ultra-free",
]

INTENT_TO_CATEGORY = {
    "quick_chat": "chat",
    "code_simple": "code",
    "code_complex": "code",
    "full_project": "code",
    "debug": "code",
    "vision": "vision",
    "translate": "translation",
    "image_gen": "image",
    "video_gen": "video",
    "web_research": "chat",
}

INTENT_CHAINS = {
    "code_complex": [
        "nim-minimax-m3.1-flash", "gemini-3.5-flash-lite", "groq-gpt-oss-120b",
        "nim-qwen4-35b-a3b", "nim-nemotron-3.5-super-vl-120b",
        "nim-nemotron-3-ultra-550b", "openrouter-nemotron-3-ultra-free", "ollama-qwen2.5-coder-7b",
    ],
    "full_project": [
        "nim-minimax-m3.1-flash", "nim-qwen4-35b-a3b", "groq-qwen3.8-27b",
        "gemini-3.5-flash-lite", "groq-gpt-oss-120b",
        "nim-nemotron-3-ultra-550b", "openrouter-nemotron-3-ultra-free", "ollama-qwen2.5-coder-7b",
    ],
    "code_simple": ["groq-qwen3.8-27b", "nim-qwen4-35b-a3b", "nim-minimax-m3.1-flash", "gemini-3.5-flash-lite", "ollama-qwen2.5-coder-7b"],
    "debug": ["groq-qwen3.8-27b", "nim-qwen4-35b-a3b", "nim-minimax-m3.1-flash", "gemini-3.5-flash-lite", "ollama-qwen2.5-coder-7b"],
    "vision": ["nim-nemotron-3-nano-omni-30b", "nim-nemotron-3.5-super-vl-120b", "gemini-3.5-flash-lite", "gemini-3.8-flash", "ollama-gemma3-4b"],
    "translate": ["nim-riva-translate-4b", "groq-qwen3.8-27b", "ollama-llama3.1-8b"],
    "image_gen": ["media-pollinations-image"],
    "video_gen": ["media-omni-video-t2v", "media-omni-video-i2v"],
    "quick_chat": ["groq-qwen3.8-27b", "groq-gpt-oss-20b", "gemini-3.5-flash-lite", "ollama-llama3.2-3b"],
    "web_research": ["groq-qwen3.8-27b", "groq-gpt-oss-20b", "gemini-3.5-flash-lite", "ollama-llama3.2-3b"],
}

GROQ_DECIDER_PROMPT = (
    "You are a fast, context-aware Strategy & Capability Router. Classify the user's latest prompt using the recent conversation context, prompt length, and attachment flags.\n"
    "Reply with ONLY valid JSON and nothing else:\n"
    '{"intent": "quick_chat|code_simple|code_complex|full_project|debug|vision|translate|image_gen|video_gen|web_research", '
    '"strategy": "direct|multi_agent|council|project_builder|media", '
    '"effort": "low|medium|high", '
    '"needs_web": true|false, '
    '"reason": "1-line reason for UI"}\n\n'
    "Examples:\n"
    '1) Context: built a web app earlier. Prompt: "give me as a combined folder"\n'
    '-> {"intent":"full_project","strategy":"project_builder","effort":"high","needs_web":false,"reason":"Follow-up requesting a complete downloadable multi-file project."}\n'
    '2) Attachments: pdf. Prompt: "Build this spec into a web app"\n'
    '-> {"intent":"full_project","strategy":"project_builder","effort":"high","needs_web":false,"reason":"Building a multi-file implementation from an attached PDF spec."}\n'
    '3) Attachments: pdf. Prompt: "Break down, analyze, and explain how to approach this"\n'
    '-> {"intent":"code_complex","strategy":"multi_agent","effort":"high","needs_web":false,"reason":"Deep breakdown and architectural analysis of an attached PDF."}\n'
    '4) Prompt: "Translate \'Good morning\' into French"\n'
    '-> {"intent":"translate","strategy":"direct","effort":"low","needs_web":false,"reason":"Direct language translation request."}\n'
    '5) Prompt: "Design a distributed rate limiter in Python with Redis and explain trade-offs"\n'
    '-> {"intent":"code_complex","strategy":"council","effort":"high","needs_web":false,"reason":"Complex architecture question requiring cross-provider Council."}\n'
    '6) Prompt: "What is the capital of Japan?"\n'
    '-> {"intent":"quick_chat","strategy":"direct","effort":"low","needs_web":false,"reason":"Simple factual lookup."}'
)
# Stage 1 candidates for image requests (cloud vision first, local Gemma as the offline option).
IMAGE_CANDIDATES = ["nim-nemotron-3-nano-omni-30b", "nim-nemotron-3.5-super-vl-120b", "gemini-3.5-flash-lite", "gemini-3.8-flash", "ollama-gemma3-4b"]
CHARS_PER_TOKEN = 4
PDF_RESERVED_TOKENS = 6000  # room for the system prompt, the reply, and chat history
EFFORT_CRITERIA = [
    "low: simple lookup, translation, or brief summary",
    "medium: standard coding, writing, or multi-step explanation",
    "high: complex system architecture, deep debugging, or mathematical proof",
]

CATEGORY_KEYWORDS = {
    "translation": ["translate", "translation", "in french", "in spanish", "in german", "in japanese",
                    "in hindi", "in chinese", "in korean", "in italian", "into french", "into spanish",
                    "into german", "into japanese", "into hindi", "into chinese"],
    "code": ["code", "function", "bug", "python", "javascript", "typescript", "sql", "error", "script",
             "api", "react", "fastapi", "compile", "class", "regex", "refactor", "debug"],
    "reasoning": ["prove", "calculate", "solve", "logic", "analyze", "analyse", "compare", "why",
                  "plan", "math", "equation", "strategy", "trade-off", "tradeoff", "evaluate", "architecture"],
    "writing": ["write", "story", "poem", "essay", "email", "rewrite", "summarize", "summarise",
                "blog", "draft", "article"],
}
HIGH_EFFORT_HINTS = ["step by step", "in detail", "detailed", "thorough", "in depth", "architecture",
                     "design a", "full ", "complete implementation"]


class DeciderUnavailable(Exception):
    """The Perplexity decider timed out, hit a 429, is offline, rejected the input, or returned something unreadable.

    status is the telemetry status: timeout | rate_limited | offline | error.
    """

    def __init__(self, message: str, status: str = "error"):
        super().__init__(message)
        self.status = status


class NoCandidates(Exception):
    """Stage 1 left no model that can handle this request (for example, a PDF larger than every context window)."""


@dataclass
class Decision:
    category: str
    effort: str
    ranked: list[ModelSpec]
    reason: str
    confidence: float | None = None
    source: str = "rules"  # perplexity | mediator:<model id> | rules | manual
    tier: str = "rules"  # which tier of the decision chain made it, for the timeline
    trail: str = ""  # human-readable decision trail shown in the Agent Activity card
    pool_size: int = 0
    generation: str | None = None  # image | image_edit | video when the request asks for media
    intent: str = "quick_chat"
    strategy: str = "direct"
    needs_web: bool = False


# ---------------------------------------------------------------- generation intent (stage 1)

# Explicit generation verbs win over everything else.
STRONG_GEN = re.compile(r"\b(generate|draw|paint|illustrate|sketch|create (an? |the )?(image|picture|photo|video|clip))\b")
MAKE_VERB = re.compile(r"\b(make|create|produce|design|give me|show me|can (you|u)|could you|i need|need some|suggest|find)\b")
MEDIA_NOUN = re.compile(r"\b(image|picture|photo|pic|illustration|artwork|drawing|painting|logo|wallpaper|poster|mockup|inspiration)\b")
VIDEO_NOUN = re.compile(r"\b(video|clip|animation|animate|animated|movie|footage|gif)\b")
UNDERSTAND = re.compile(r"\b(describe\w*|explain\w*|what|summar\w*|analy[sz]\w*|read|extract\w*|ocr|translat\w*|who|where|why|how)\b")
EDIT_VERB = re.compile(r"\b(edit|change|recolou?r|remove|replace|erase|make (it|this|the)|add)\b")
SIMILAR = re.compile(r"\b(similar|inspiration|like this|like that|same style)\b")


_INSTRUCTION_PREFIX = re.compile(
    r"^\s*(hey\s+|ok\s+|please\s+)?(can|could|would)?\s*(you|u|i)?\s*(please\s+)?"
    r"(generate|create|make|draw|paint|produce|render|illustrate|design|give me|show me|i need|need)\s+"
    r"(me\s+|us\s+)?(an?\s+|the\s+|some\s+)?"
    r"((short\s+|quick\s+|little\s+)?(image|picture|photo|pic|illustration|video|clip|animation|movie|gif)\s+)?"
    r"((of|showing|with|about|for)\s+)?",
    re.IGNORECASE,
)


def clean_media_prompt(text: str) -> str:
    """Strip the instruction wording ("create a video of ...") and keep the subject for the generator."""
    cleaned = _INSTRUCTION_PREFIX.sub("", text.strip(), count=1).strip(" .!?")
    return cleaned[:1000] or text.strip()


def detect_generation(text: str, has_image: bool) -> str | None:
    """Stage 1 intent: does this request ask for new media? Returns image, image_edit, video, or None.

    Only a request for media is treated as generation. Questions about an attached image stay chat.
    """
    t = text.lower()
    if VIDEO_NOUN.search(t) and (STRONG_GEN.search(t) or MAKE_VERB.search(t) or has_image):
        if has_image and not re.search(r"\b(video|clip|animate|animated|animation|movie|gif)\b", t) and not STRONG_GEN.search(t):
            return None
        return "video"
    if STRONG_GEN.search(t):
        return "image"
    if MEDIA_NOUN.search(t) and MAKE_VERB.search(t) and not UNDERSTAND.search(t):
        return "image"
    if has_image and EDIT_VERB.search(t) and not UNDERSTAND.search(t):
        return "image_edit"
    if has_image and SIMILAR.search(t) and not UNDERSTAND.search(t):
        return "image"
    return None


# ---------------------------------------------------------------- shared helpers

def classify(task: str) -> str:
    lowered = task.lower()
    best, best_hits = "chat", 0
    for category, words in CATEGORY_KEYWORDS.items():
        hits = sum(1 for w in words if re.search(rf"\b{re.escape(w)}", lowered))
        if category == "translation" and hits:
            return "translation"  # translation wins over other categories whenever it appears
        if hits > best_hits:
            best, best_hits = category, hits
    return best


def estimate_effort(task: str, category: str) -> str:
    lowered = task.lower()
    words = len(task.split())
    if any(h in lowered for h in HIGH_EFFORT_HINTS) or words > 120:
        return "high"
    if category in ("chat", "translation") and words < 15:
        return "low"
    return "medium"


def rank_models(models: list[ModelSpec], category: str, effort: str) -> list[ModelSpec]:
    def score(m: ModelSpec) -> tuple[int, int, float]:
        # Prefer cloud models over local Ollama when online, and fast/medium models over slow 550B flagships.
        cloud_tier = 0 if m.provider == "ollama" else 1
        speed_tier = 0 if m.speed == "slow" else 1
        match = 3 if category in m.strengths else 0
        if effort == "high":
            quality_part = m.quality * 2
        elif effort == "low":
            quality_part = SPEED_SCORE[m.speed] * 2
        else:
            quality_part = m.quality + SPEED_SCORE[m.speed]
        val = match + quality_part + (1 if m.supports_reasoning_effort and effort == "high" else 0)
        return (cloud_tier, speed_tier, val)

    return sorted(models, key=score, reverse=True)


def rank_for_intent(pool: list[ModelSpec], intent: str, category: str, effort: str,
                    has_image: bool = False, generation: str | None = None,
                    large_prompt: bool = False) -> list[ModelSpec]:
    """Build deterministic specialist chain for an intent, skipping tight-TPM Groq on large prompts and cooled-down models."""
    eff_intent = "vision" if (has_image and not generation) else intent
    preferred_ids = list(LARGE_PROMPT_CHAIN) if (large_prompt and not generation) else list(INTENT_CHAINS.get(eff_intent, []))
    by_id = {m.id: m for m in pool}
    ordered: list[ModelSpec] = []
    seen: set[str] = set()
    for mid in preferred_ids:
        spec = by_id.get(mid)
        if spec is not None and spec.id not in seen:
            ordered.append(spec)
            seen.add(spec.id)
    for spec in rank_models(pool, category, effort):
        if spec.id not in seen:
            if large_prompt and spec.id == "groq-gpt-oss-120b":
                continue  # skip tight-TPM Groq 120B on >12K char prompts
            ordered.append(spec)
            seen.add(spec.id)
    # Circuit breaker: move cooled-down models behind ready models (never pick them first if ready models exist).
    ready = [m for m in ordered if not is_cooled_down(m.id)]
    cooled = [m for m in ordered if is_cooled_down(m.id)]
    return ready + cooled


def _condense_msg(msg: dict, limit: int = 220) -> str:
    content = msg.get("content", "")
    if isinstance(content, list):
        txt = " ".join(p.get("text", "") for p in content if p.get("type") == "text").strip()
    else:
        txt = str(content).strip()
    txt = " ".join(txt.split())
    return txt[:limit] + ("…" if len(txt) > limit else "")


def build_state(prompt: str, has_image: bool, has_pdf: bool, pdf_chars: int,
                generation: str | None = None, history: list[dict] | None = None,
                has_code_file: bool = False) -> str:
    """Build context-aware state for the Decider: last 3 turns, attachment flags, char counts, and current prompt."""
    if generation:
        image_tag = ", Image Attached" if has_image else ""
        instruction = prompt.strip() or "Create media from the attached image."
        return f"[Modality: Generation Request ({generation}){image_tag}] User instruction: {instruction}"

    att_tags = []
    if has_image:
        att_tags.append("image")
    if has_pdf:
        att_tags.append(f"pdf({pdf_chars} chars)")
    if has_code_file:
        att_tags.append("code_file")

    prior = (history or [])[:-1][-3:]
    total_chars = sum(len(_condense_msg(m, 5000)) for m in (history or [])) + len(prompt)
    meta = f"[Context: turns={len(history or [])}, prompt_chars={len(prompt)}, total_chars={total_chars}, attachments={','.join(att_tags) or 'none'}]"

    lines = [meta]
    if prior:
        lines.append("Recent conversation:")
        for m in prior:
            lines.append(f"- {m.get('role', 'user')}: {_condense_msg(m)}")

    prompt = prompt.strip()
    if not prompt:
        if has_image and not has_pdf:
            prompt = "Analyze, describe, and extract key insights from the attached image."
        elif has_pdf and not has_image:
            prompt = "Summarize and extract key insights from the attached document."
        else:
            prompt = "Analyze the attached files and extract key insights."
    lines.append(f"Current user prompt: {prompt}")
    return "\n".join(lines)


def build_pool(registry: Registry, has_image: bool, has_pdf: bool, pdf_chars: int,
               prompt_chars: int, generation: str | None = None) -> tuple[list[ModelSpec], str]:
    """Stage 1: the capability-filtered candidate pool and a label for the trail."""
    if generation:
        # An attached image is turned into a text prompt first (see app/media.py), so text-to-image pools apply.
        pool = registry.media_pool(generation, has_image and generation != "image")
        scope = {"image": "image models", "image_edit": "image-editing models", "video": "video models"}[generation]
        if not pool:
            raise NoCandidates(
                {"image": "No image generator is enabled yet.",
                 "image_edit": "No image-editing model is enabled yet, so this image cannot be edited here.",
                 "video": "No video generator is available for this request."}[generation]
                + " Enable one in backend/models.yaml."
            )
        return pool, scope
    if has_image:
        pool = [registry.get(mid) for mid in IMAGE_CANDIDATES]
        pool = [m for m in pool if m is not None and m.available]
        scope = "vision models"
    else:
        pool = registry.available()
        scope = "models"
    if has_pdf:
        needed = (prompt_chars + pdf_chars) // CHARS_PER_TOKEN + PDF_RESERVED_TOKENS
        pool = [m for m in pool if m.context_window >= needed]
        scope += " with enough context for the document"
    if not pool:
        raise NoCandidates(
            "No available model can handle this request"
            + (" (the document is too large for every model's context window)" if has_pdf else "")
            + ". Check API keys in backend/.env."
        )
    return pool, scope


def make_trail(scope: str, pool_size: int, kind: str, model_name: str, effort: str,
               confidence: float | None = None, via: str = "", why: str = "", effort_from_user: bool = False) -> str:
    """One line for the Agent Activity card, naming the tier that decided."""
    head = f"Filtered to {pool_size} {scope}"
    eff = effort.capitalize() + (" (your choice)" if effort_from_user else "")
    if kind == "perplexity":
        body = f"Perplexity Decider v1.3 (confidence {confidence:.2f}) selected {model_name}"
    elif kind == "groq":
        body = f"Groq decider ({via}) selected {model_name}"
    elif kind == "mediator":
        body = f"Mediator fallback · {via} selected {model_name}"
    else:
        body = f"Mediator fallback · Capability-Aware Rule Router selected {model_name}"
    tail = f" · Effort: {eff}"
    if why and kind != "perplexity":
        tail += f" · after {why}"
    return f"{head} → {body}{tail}"


# ---------------------------------------------------------------- stage 2a: Perplexity decider

# Request/response shapes follow the hosted Perplexity Decider v1.3 API reference:
# questions is a MAP keyed by question name; choice criteria is a map of option id -> description;
# score criteria is an ordered list (index 0 = lowest). Answers come back under the same keys.


def _decider_questions(models: list[ModelSpec]) -> dict:
    return {
        "target_model": {
            "type": "choice",
            "instructions": (
                "Which model should handle this task? Pick the model whose strengths and speed best fit the task, "
                "and prefer faster models for simple tasks."
            ),
            "criteria": {m.id: f"{m.description} Strengths: {', '.join(m.strengths)}. Speed: {m.speed}." for m in models},
        },
        "effort_level": {
            "type": "score",
            "instructions": "How much reasoning effort does this task need?",
            "criteria": EFFORT_CRITERIA,
        },
    }


def _effort_from_score(score: float) -> str:
    """Score is the probability-weighted mean of level indices (0=low, 1=medium, 2=high)."""
    if score < 0.5:
        return "low"
    if score < 1.5:
        return "medium"
    return "high"


async def perplexity_decide(state: str, text: str, pool: list[ModelSpec], effort: str | None,
                            scope: str, has_image: bool) -> Decision:
    key = os.getenv("NVIDIA_DECIDER_API_KEY")
    if not key:
        raise DeciderUnavailable("NVIDIA_DECIDER_API_KEY not set")

    body = {
        "model": DECIDER_MODEL,
        "state": state,
        "questions": _decider_questions(pool),
    }
    try:
        async with httpx.AsyncClient(timeout=DECIDER_TIMEOUT) as client:
            res = await client.post(DECIDER_URL, json=body, headers={"Authorization": f"Bearer {key}"})
    except httpx.TimeoutException as exc:
        raise DeciderUnavailable(f"timeout after {DECIDER_TIMEOUT}s", "timeout") from exc
    except httpx.HTTPError as exc:
        raise DeciderUnavailable(f"offline: {type(exc).__name__}", "offline") from exc

    if res.status_code != 200:
        status = "rate_limited" if res.status_code == 429 else "error"
        raise DeciderUnavailable(f"HTTP {res.status_code}: {res.text[:160]}", status)
    try:
        answers = res.json()["answers"]
        target = answers["target_model"]
        chosen_id = target["choice"]
        confidence = float(target.get("confidence", 0))
        effort_answer = answers.get("effort_level", {})
    except (ValueError, KeyError, TypeError) as exc:
        raise DeciderUnavailable(f"unexpected response shape: {type(exc).__name__}") from exc

    chosen = next((m for m in pool if m.id == chosen_id), None)
    if chosen is None:
        raise DeciderUnavailable(f"decider chose a model outside the candidate pool: {chosen_id}")

    picked_effort = effort
    if picked_effort is None:
        if "score" in effort_answer:
            picked_effort = _effort_from_score(float(effort_answer["score"]))
        else:
            picked_effort = estimate_effort(text, classify(text))

    category = classify(text)
    ranked = [chosen] + [m for m in rank_models(pool, category, picked_effort) if m.id != chosen.id]
    return Decision(
        category=category,
        effort=picked_effort,
        ranked=ranked,
        reason=f"Perplexity Decider v1.3 (confidence {confidence:.2f}) chose {chosen.name}.",
        confidence=round(confidence, 3),
        source="perplexity",
        tier="perplexity",
        trail=make_trail(scope, len(pool), "perplexity", chosen.name, picked_effort,
                         confidence=confidence, effort_from_user=effort is not None),
        pool_size=len(pool),
    )


# ---------------------------------------------------------------- stage 2b: resilience chain

def _registry_brief(models: list[ModelSpec]) -> str:
    return "\n".join(
        f"- id: {m.id}\n  description: {m.description}\n  strengths: {', '.join(m.strengths)}\n"
        f"  speed: {m.speed}, quality: {m.quality}/5"
        for m in models
    )


async def groq_decide(state: str, text: str, pool: list[ModelSpec], effort: str | None,
                      scope: str, spec: ModelSpec, has_image: bool = False,
                      generation: str | None = None, large_prompt: bool = False) -> Decision:
    """Fast context-aware Strategy & Capability Router on Groq (strict JSON, max 200 output tokens)."""
    prompt = f"{GROQ_DECIDER_PROMPT}\n\n{state[:2200]}"
    raw = await call_model(spec, [{"role": "user", "content": prompt}], "low", max_tokens=200)
    match = re.search(r"\{.*?\}", raw, re.S)
    if not match:
        raise RuntimeError("decider returned no JSON")
    data = json.loads(match.group(0))

    intent = str(data.get("intent", "quick_chat")).strip()
    if intent not in VALID_INTENTS:
        intent = "quick_chat"
    if has_image and not generation:
        intent = "vision"
    elif generation in ("image", "image_edit"):
        intent = "image_gen"
    elif generation == "video":
        intent = "video_gen"

    strategy = str(data.get("strategy", "direct")).strip()
    if strategy not in VALID_STRATEGIES:
        strategy = "media" if generation else "direct"
    if generation:
        strategy = "media"

    chosen_effort = effort or str(data.get("effort", "medium")).lower()
    if chosen_effort not in EFFORT_LEVELS:
        chosen_effort = "medium"

    needs_web = bool(data.get("needs_web", False)) or (intent == "web_research")
    reason = str(data.get("reason", "")).strip() or f"Groq router classified as {intent}."
    category = INTENT_TO_CATEGORY.get(intent, classify(text))
    ranked = rank_for_intent(
        pool, intent, category, chosen_effort, has_image=has_image, generation=generation, large_prompt=large_prompt
    )

    return Decision(
        category=category,
        effort=chosen_effort,
        ranked=ranked,
        reason=f"Groq router ({spec.name}): {reason}",
        source=f"groq:{spec.id}",
        tier="groq",
        trail=make_trail(scope, len(pool), "groq", ranked[0].name, chosen_effort, via=spec.name,
                         effort_from_user=effort is not None),
        pool_size=len(pool),
        intent=intent,
        strategy=strategy,
        needs_web=needs_web,
    )


async def llm_route(state: str, text: str, pool: list[ModelSpec], effort: str | None,
                    mediator: ModelSpec, scope: str, why: str) -> Decision:
    prompt = (
        "You route tasks to AI models. Read the model descriptions and choose the single best model "
        "for the task, plus effort (low, medium or high). Prefer fast models for simple tasks and "
        "strong models for hard ones. Reply with JSON only: "
        '{"model": "<id>", "effort": "<low|medium|high>", "reason": "<one sentence>"}\n\n'
        f"Models:\n{_registry_brief(pool)}\n\nTask:\n{state[:2000]}"
    )
    raw = await call_model(mediator, [{"role": "user", "content": prompt}], "low")
    match = re.search(r"\{.*\}", raw, re.S)
    data = json.loads(match.group(0))

    chosen_effort = effort or data.get("effort", "medium")
    if chosen_effort not in EFFORT_LEVELS:
        chosen_effort = "medium"
    chosen = next((m for m in pool if m.id == data.get("model", "")), None)
    if chosen is None:
        raise RuntimeError(f"mediator picked a model outside the candidate pool: {data.get('model')}")

    category = classify(text)
    ranked = [chosen] + [m for m in rank_models(pool, category, chosen_effort) if m.id != chosen.id]
    tier_name = f"Mediator fallback · {mediator.name}"
    return Decision(
        category=category,
        effort=chosen_effort,
        ranked=ranked,
        reason=f"{tier_name}: {data.get('reason', 'chosen by LLM')}",
        source=f"mediator:{mediator.id}",
        tier="mediator",
        trail=make_trail(scope, len(pool), "mediator", chosen.name, chosen_effort,
                         via=mediator.name, why=why, effort_from_user=effort is not None),
        pool_size=len(pool),
    )


def rule_based_decide(text: str, pool: list[ModelSpec], effort: str | None, scope: str,
                      why: str, category: str | None = None, has_image: bool = False,
                      generation: str | None = None, large_prompt: bool = False) -> Decision:
    category = category or classify(text)
    chosen_effort = effort or estimate_effort(text, category)
    if generation in ("image", "image_edit"):
        intent, strategy = "image_gen", "media"
    elif generation == "video":
        intent, strategy = "video_gen", "media"
    elif has_image:
        intent, strategy = "vision", "direct"
    elif category == "translation":
        intent, strategy = "translate", "direct"
    elif category == "code":
        intent = "code_complex" if chosen_effort == "high" else "code_simple"
        strategy = "council" if chosen_effort == "high" else "direct"
    elif category == "reasoning" and chosen_effort == "high":
        intent, strategy = "code_complex", "council"
    elif _needs_web_heuristic(text):
        intent, strategy = "web_research", "direct"
    else:
        intent, strategy = "quick_chat", "direct"

    ranked = rank_for_intent(
        pool, intent, category, chosen_effort, has_image=has_image, generation=generation, large_prompt=large_prompt
    )
    if "offline" in why.lower() and not generation:
        ollama_only = [m for m in ranked if m.provider == "ollama"]
        if ollama_only:
            ranked = ollama_only[:1]  # Single-model offline guard: no multi-model swapping on CPU
    return Decision(
        category=category,
        effort=chosen_effort,
        ranked=ranked,
        reason=f"Capability-Aware Rule Router: task looks like '{intent}' work. Fallback after: {why}.",
        source="rules",
        tier="rules",
        trail=make_trail(scope, len(pool), "rules", ranked[0].name, chosen_effort,
                         why=why, effort_from_user=effort is not None),
        pool_size=len(pool),
        intent=intent,
        strategy=strategy,
        needs_web=(intent == "web_research"),
    )


# ---------------------------------------------------------------- entry point

def prioritize_vision(ranked: list[ModelSpec]) -> list[ModelSpec]:
    """Failover order for image requests: cloud vision first, local Gemma last. Stable sort."""
    return sorted(ranked, key=lambda m: 1 if m.provider == "ollama" else 0)


async def decide(text: str, registry: Registry, effort: str | None = None, has_image: bool = False,
                 has_pdf: bool = False, pdf_chars: int = 0, generation: str | None = None,
                 offline_only: bool = False, history: list[dict] | None = None,
                 has_code_file: bool = False) -> Decision:
    """The one entry point. Every request passes through stage 1 (filter) and stage 2 (Decider, then fallbacks)."""
    # Stage 1: candidate pool (chat models, or media models when the request asks for media)
    pool, scope = build_pool(registry, has_image, has_pdf, pdf_chars, len(text), generation)
    if offline_only and not generation:
        pool = [m for m in pool if m.provider == "ollama"]
        scope = "local Ollama " + scope
        if not pool:
            raise NoCandidates("No local Ollama models are available. Start Ollama or pull a model first.")
    total_chars = sum(len(_condense_msg(m, 50000)) for m in (history or [])) + len(prompt_only := text) + pdf_chars
    large_prompt = (not offline_only) and (total_chars > LARGE_PROMPT_CHARS)
    state = build_state(text, has_image, has_pdf, pdf_chars, generation, history=history, has_code_file=has_code_file)
    rules_category = "long-context" if (has_pdf and classify(text) == "chat") else None
    if generation:
        rules_category = generation
    if offline_only:
        decision = rule_based_decide(text, pool, effort, scope, why="Offline Only mode",
                                     category=rules_category, has_image=has_image, generation=generation)
        decision.generation = generation
        return _finalize(decision, has_image)

    # Stage 2a: the Decider (every request passes through it). Groq by default; Perplexity if DECIDER_BACKEND=perplexity.
    notes: list[str] = []
    if DECIDER_BACKEND == "groq":
        spec = registry.get(DECIDER_MODEL_ID)
        if spec is not None and spec.available and not is_cooled_down(spec.id):
            started = time.monotonic()
            try:
                decision = await groq_decide(state, text, pool, effort, scope, spec,
                                             has_image=has_image, generation=generation, large_prompt=large_prompt)
                db.record_usage(GROQ_DECIDER_USAGE_ID, "ok", round((time.monotonic() - started) * 1000))
                decision.generation = generation
                return _finalize(decision, has_image)
            except Exception as exc:
                status = classify_error(exc)
                db.record_usage(GROQ_DECIDER_USAGE_ID, status, None, str(exc))
                log.warning("Groq decider failed: %s", exc)
                notes.append(f"Groq decider {status} ({type(exc).__name__})")
                if status == "offline":
                    decision = rule_based_decide(text, pool, effort, scope, why="; ".join(notes),
                                                 category=rules_category, has_image=has_image, generation=generation)
                    decision.generation = generation
                    return _finalize(decision, has_image)
        else:
            notes.append("Groq decider not configured or in cooldown")
    elif os.getenv("NVIDIA_DECIDER_API_KEY"):
        started = time.monotonic()
        try:
            decision = await perplexity_decide(state, text, pool, effort, scope, has_image)
            db.record_usage(DECIDER_USAGE_ID, "ok", round((time.monotonic() - started) * 1000))
            decision.generation = generation
            return _finalize(decision, has_image)
        except DeciderUnavailable as exc:
            db.record_usage(DECIDER_USAGE_ID, exc.status, None, str(exc))
            log.warning("Perplexity decider unavailable: %s", exc)
            notes.append(f"Perplexity Decider {exc.status} ({str(exc)[:90]})")
    else:
        notes.append("Perplexity Decider not configured")

    # Stage 2b: resilience chain, each tier logged in its decision
    if USE_LLM_MEDIATOR:
        for mid in MEDIATOR_CHAIN:
            spec = registry.get(mid)
            if spec is None or not spec.available:
                continue
            try:
                decision = await llm_route(state, text, pool, effort, spec, scope, why="; ".join(notes))
                decision.generation = generation
                return _finalize(decision, has_image)
            except Exception as exc:
                log.warning("LLM mediator %s failed: %s", mid, exc)
                notes.append(f"{spec.name} failed ({type(exc).__name__})")

    decision = rule_based_decide(text, pool, effort, scope, why="; ".join(notes),
                                 category=rules_category, has_image=has_image, generation=generation,
                                 large_prompt=large_prompt)
    decision.generation = generation
    return _finalize(decision, has_image)


def _finalize(decision: Decision, has_image: bool) -> Decision:
    """The chosen model always stays first. Failover order after it can prefer cloud vision for images."""
    if has_image and len(decision.ranked) > 1:
        decision.ranked = [decision.ranked[0]] + prioritize_vision(decision.ranked[1:])
    return decision
