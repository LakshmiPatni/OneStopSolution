"""Safe tools for the ReAct Agentic Tool Loop: web_search, read_url, run_python, workspace_write, workspace_read."""
import html
import re
from pathlib import Path

import httpx

from app import sandbox

MAX_READ_CHARS = 6000
READ_TIMEOUT_S = 10.0

_TAG_STRIP = re.compile(r"<(script|style|noscript)[^>]*>.*?</\1>|<[^>]+>", re.S | re.I)
_WS_COLLAPSE = re.compile(r"\s+")


def _safe_workspace_path(workspace_dir: Path, raw_path: str) -> Path:
    """Resolve a relative path strictly inside workspace_dir; block '..' and absolute paths."""
    norm = (raw_path or "").strip().replace("\\", "/")
    if not norm or norm.startswith("/") or re.match(r"^[a-zA-Z]:", norm):
        raise ValueError(f"Invalid workspace path: {raw_path}")
    parts = [p for p in norm.split("/") if p and p != "."]
    if not parts or any(p == ".." for p in parts):
        raise ValueError(f"Path traversal blocked: {raw_path}")
    workspace_dir.mkdir(parents=True, exist_ok=True)
    root = workspace_dir.resolve()
    target = (root / "/".join(parts)).resolve()
    if not target.is_relative_to(root):
        raise ValueError(f"Path escapes workspace: {raw_path}")
    return target


def tool_web_search(query: str) -> dict:
    from app.agents import web_search  # avoid circular import at module load

    results = web_search(query, max_results=5)
    if not results:
        return {"ok": False, "results": [], "error": "No web search results found"}
    return {
        "ok": True,
        "results": [
            {"title": r["title"], "url": r["href"], "snippet": r["body"]}
            for r in results
        ],
    }


def tool_read_url(url: str) -> dict:
    url = (url or "").strip()
    if not url.startswith(("http://", "https://")):
        return {"ok": False, "url": url, "error": "Only http:// and https:// URLs are allowed"}
    try:
        with httpx.Client(timeout=READ_TIMEOUT_S, follow_redirects=True, headers={"User-Agent": "my-own-ai/0.4"}) as client:
            res = client.get(url)
            res.raise_for_status()
            raw = res.text
    except Exception as exc:
        return {"ok": False, "url": url, "error": f"{type(exc).__name__}: {str(exc)[:180]}"}

    cleaned = _TAG_STRIP.sub(" ", raw)
    cleaned = html.unescape(cleaned)
    cleaned = _WS_COLLAPSE.sub(" ", cleaned).strip()
    if len(cleaned) > MAX_READ_CHARS:
        cleaned = cleaned[:MAX_READ_CHARS] + " [...truncated]"
    return {"ok": True, "url": str(res.url), "text": cleaned}


def tool_run_python(code: str) -> dict:
    res = sandbox.run_python(code)
    return {
        "ok": res["status"] == "pass",
        "status": res["status"],
        "output": res["output"],
        "reason": res["reason"],
    }


def tool_workspace_write(workspace_dir: Path, path: str, content: str) -> dict:
    try:
        target = _safe_workspace_path(workspace_dir, path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return {"ok": True, "path": path, "bytes": len(content.encode("utf-8"))}
    except Exception as exc:
        return {"ok": False, "path": path, "error": str(exc)}


def tool_workspace_read(workspace_dir: Path, path: str) -> dict:
    try:
        target = _safe_workspace_path(workspace_dir, path)
        if not target.exists():
            return {"ok": False, "path": path, "error": "File not found"}
        text = target.read_text(encoding="utf-8", errors="replace")
        if len(text) > MAX_READ_CHARS:
            text = text[:MAX_READ_CHARS] + "\n[...truncated]"
        return {"ok": True, "path": path, "content": text}
    except Exception as exc:
        return {"ok": False, "path": path, "error": str(exc)}
