"""Perplexity-style Deep Research Mode: query decomposition, parallel ddgs + cached read_url, and cited synthesis."""
import asyncio
import html
import json
import re
import sqlite3
import time
from urllib.parse import urlparse

import httpx

from app import agents
from app.db import DB_PATH
from app.providers import filter_ready, run_with_failover
from app.registry import ModelSpec, Registry

URL_CACHE_TTL_S = 900  # 15 minutes
FETCH_TIMEOUT_S = 8.0
MAX_PAGE_CHARS = 4500

DECOMPOSE_IDS = ["groq-qwen3.8-27b", "nim-minimax-m3.1-flash", "gemini-3.5-flash-lite"]
RESEARCH_SYNTH_IDS = ["gemini-3.5-flash-lite", "nim-minimax-m3.1-flash", "groq-gpt-oss-120b", "gemini-3.8-flash"]

_TAG_STRIP = re.compile(r"<(script|style|noscript)[^>]*>.*?</\1>|<[^>]+>", re.S | re.I)
_WS_COLLAPSE = re.compile(r"\s+")


def init_cache() -> None:
    with sqlite3.connect(DB_PATH) as c:
        c.execute(
            "CREATE TABLE IF NOT EXISTS url_cache ("
            "url TEXT PRIMARY KEY, "
            "text TEXT NOT NULL, "
            "fetched_at REAL NOT NULL)"
        )


def _get_cached_url(url: str) -> str | None:
    now = time.time()
    with sqlite3.connect(DB_PATH) as c:
        row = c.execute("SELECT text, fetched_at FROM url_cache WHERE url = ?", (url,)).fetchone()
        if row and (now - float(row[1])) < URL_CACHE_TTL_S:
            return str(row[0])
    return None


def _set_cached_url(url: str, text: str) -> None:
    with sqlite3.connect(DB_PATH) as c:
        c.execute(
            "INSERT OR REPLACE INTO url_cache (url, text, fetched_at) VALUES (?, ?, ?)",
            (url, text, time.time()),
        )


async def decompose_queries(registry: Registry, question: str) -> tuple[ModelSpec | None, list[str], list[dict]]:
    """Break a question into 3-4 focused, non-overlapping search queries (strict JSON list)."""
    specs = filter_ready([s for mid in DECOMPOSE_IDS if (s := registry.get(mid)) and s.available])
    if not specs:
        return None, [question], []

    prompt = (
        "Break the user's question into 3-4 focused, non-overlapping web search queries. "
        'Reply with ONLY a JSON array of strings and nothing else, e.g. ["query 1", "query 2", "query 3"].\n\n'
        f"Question: {question[:1000]}"
    )
    try:
        spec, raw, atts = await run_with_failover(specs, [{"role": "user", "content": prompt}], "low")
        m = re.search(r"\[.*\]", raw, re.S)
        if m:
            arr = json.loads(m.group(0))
            queries = [str(q).strip() for q in arr if str(q).strip()][:4]
            if queries:
                return spec, queries, atts
    except Exception:
        pass
    return None, [question], []


async def _fetch_one(client: httpx.AsyncClient, url: str) -> tuple[str, bool]:
    cached = _get_cached_url(url)
    if cached is not None:
        return cached, True
    try:
        res = await client.get(url)
        res.raise_for_status()
        cleaned = _TAG_STRIP.sub(" ", res.text)
        cleaned = html.unescape(cleaned)
        cleaned = _WS_COLLAPSE.sub(" ", cleaned).strip()[:MAX_PAGE_CHARS]
        if cleaned:
            _set_cached_url(url, cleaned)
        return cleaned, False
    except Exception:
        return "", False


async def parallel_search_and_fetch(queries: list[str], max_sources: int = 6) -> list[dict]:
    """Run ddgs for all sub-queries in parallel, deduplicate/diversify URLs, and fetch top 5-6 in parallel."""
    search_lists = await asyncio.gather(*[asyncio.to_thread(agents.web_search, q, 4) for q in queries])

    seen_urls: set[str] = set()
    domain_counts: dict[str, int] = {}
    diverse: list[dict] = []
    overflow: list[dict] = []

    for results in search_lists:
        for r in results:
            u = r.get("href", "")
            if not u or u in seen_urls:
                continue
            seen_urls.add(u)
            host = urlparse(u).hostname or ""
            if domain_counts.get(host, 0) < 2:
                domain_counts[host] = domain_counts.get(host, 0) + 1
                diverse.append(r)
            else:
                overflow.append(r)

    chosen = (diverse + overflow)[:max_sources]
    if not chosen:
        return []

    async with httpx.AsyncClient(
        timeout=FETCH_TIMEOUT_S, follow_redirects=True, headers={"User-Agent": "my-own-ai/0.4"}
    ) as client:
        fetched = await asyncio.gather(*[_fetch_one(client, item["href"]) for item in chosen])

    sources: list[dict] = []
    for idx, (item, (page_text, was_cached)) in enumerate(zip(chosen, fetched), 1):
        sources.append({
            "index": idx,
            "title": item.get("title") or item["href"],
            "url": item["href"],
            "href": item["href"],
            "snippet": item.get("body", ""),
            "text": page_text or item.get("body", ""),
            "cached": was_cached,
        })
    return sources


async def synthesize_research(
    registry: Registry, question: str, sources: list[dict]
) -> tuple[ModelSpec, str, list[dict]]:
    """Synthesize a cited Markdown report from fetched sources using high-context models."""
    specs = filter_ready([s for mid in RESEARCH_SYNTH_IDS if (s := registry.get(mid)) and s.available])
    if not specs:
        specs = filter_ready(registry.available()) or registry.available()

    source_blocks = "\n\n".join(
        f"[{s['index']}] {s['title']} ({s['url']})\n{s['text'][:4500]}"
        for s in sources
    )
    prompt = (
        "You are a Deep Research analyst. Write a clear, structured, well-organized Markdown report answering the user's question.\n"
        "Rules:\n"
        "- Cite every factual claim inline using numbered brackets like [1], [2], matching the sources below.\n"
        "- Do not invent facts outside the sources; note any gaps if sources disagree.\n"
        "- Use concise headings, bullet points, and comparison tables where helpful.\n\n"
        f"Question: {question}\n\n"
        f"Sources:\n{source_blocks}"
    )
    return await run_with_failover(specs, [{"role": "user", "content": prompt}], "high")
