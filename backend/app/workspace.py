"""Persistent per-chat project workspace on disk, with path sanitization, repo map, diff editing, and verification runners."""
import ast
import os
import re
import subprocess
import sys
from pathlib import Path

from app.config import BACKEND_DIR

WORKSPACES_ROOT = BACKEND_DIR / ".workspaces"


def workspace_dir(cid: str) -> Path:
    safe_cid = re.sub(r"[^a-zA-Z0-9_-]", "", cid) or "default"
    d = WORKSPACES_ROOT / safe_cid
    d.mkdir(parents=True, exist_ok=True)
    return d


def sanitize_rel_path(raw: str) -> str:
    norm = (raw or "").strip().replace("\\", "/")
    if not norm or norm.startswith("/") or re.match(r"^[a-zA-Z]:", norm):
        raise ValueError(f"Invalid path: {raw}")
    parts = [p for p in norm.split("/") if p and p != "."]
    if not parts or any(p == ".." for p in parts):
        raise ValueError(f"Path traversal blocked: {raw}")
    return "/".join(parts)


def write_files(cid: str, files: list[dict]) -> list[str]:
    """Write or update [{path, content}] inside the conversation's workspace."""
    root = workspace_dir(cid).resolve()
    written: list[str] = []
    for f in files:
        rel = sanitize_rel_path(f["path"])
        target = (root / rel).resolve()
        if not target.is_relative_to(root):
            raise ValueError(f"Path escapes workspace: {f['path']}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f["content"], encoding="utf-8")
        written.append(rel)
    return written


def list_files(cid: str) -> list[dict]:
    """Return all non-cache files currently in the conversation's workspace."""
    root = workspace_dir(cid)
    out: list[dict] = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        if any(part in ("__pycache__", ".pytest_cache", "node_modules", ".git") for part in p.parts):
            continue
        ext = p.suffix.lstrip(".").lower() or "text"
        out.append({"path": rel, "language": ext, "content": p.read_text(encoding="utf-8", errors="replace")})
    return out


def verify_python_files(cid: str) -> list[dict]:
    """Run `python -m py_compile` on every .py file in the workspace. Returns list of failures."""
    root = workspace_dir(cid)
    failures: list[dict] = []
    for p in sorted(root.rglob("*.py")):
        if "__pycache__" in p.parts:
            continue
        rel = p.relative_to(root).as_posix()
        proc = subprocess.run(
            [sys.executable, "-m", "py_compile", str(p)],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "SyntaxError").strip()[:500]
            failures.append({"path": rel, "error": err})
    return failures


def verify_js_files(cid: str) -> list[dict]:
    """Run `node --check` on .js files if Node.js is available. Returns list of failures."""
    root = workspace_dir(cid)
    failures: list[dict] = []
    for p in sorted(root.rglob("*.js")):
        if "node_modules" in p.parts:
            continue
        rel = p.relative_to(root).as_posix()
        try:
            proc = subprocess.run(
                ["node", "--check", str(p)],
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=8,
            )
            if proc.returncode != 0:
                err = (proc.stderr or proc.stdout or "JS SyntaxError").strip()[:500]
                failures.append({"path": rel, "error": err})
        except FileNotFoundError:
            break  # node not on PATH
    return failures


def run_python_tests(cid: str) -> dict:
    """Run unittest (or pytest if available) on tests in the workspace."""
    root = workspace_dir(cid)
    test_files = [
        p for p in root.rglob("*.py")
        if "__pycache__" not in p.parts and (p.name.startswith("test_") or p.name.endswith("_test.py"))
    ]
    if not test_files:
        return {"ran": False, "passed": True, "output": "No Python test files"}

    rels = [p.relative_to(root).as_posix() for p in test_files]
    cmd = [sys.executable, "-m", "unittest", *rels]
    try:
        import pytest  # noqa: F401
        cmd = [sys.executable, "-m", "pytest", "-q", *rels]
    except ImportError:
        pass

    env = {**os.environ, "PYTHONPATH": str(root)}
    try:
        proc = subprocess.run(cmd, cwd=str(root), env=env, capture_output=True, text=True, timeout=20)
        out = ((proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")).strip()[-1000:]
        return {"ran": True, "passed": proc.returncode == 0, "output": out}
    except subprocess.TimeoutExpired:
        return {"ran": True, "passed": False, "output": "Tests timed out after 20s"}


def _py_ast_summary(text: str) -> str:
    lines = text.splitlines()
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return f"({len(lines)} lines, syntax error)"

    items: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            methods = [m.name for m in node.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))][:6]
            items.append(f"class {node.name}({', '.join(methods)})")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            decs = []
            for d in node.decorator_list:
                seg = ast.get_source_segment(text, d)
                if seg and ("." in seg or "route" in seg):
                    decs.append("@" + seg.splitlines()[0][:50])
            args = [a.arg for a in node.args.args][:5]
            sig = f"def {node.name}({', '.join(args)})"
            items.append((" ".join(decs) + " " + sig).strip())
    summary = "; ".join(items[:12])
    return f"({len(lines)} lines) — {summary}" if summary else f"({len(lines)} lines)"


def build_repo_map(cid_or_dir: str | Path, max_chars: int = 4000) -> str:
    """Build a compact AST/regex repo map of all files in the workspace."""
    root = cid_or_dir if isinstance(cid_or_dir, Path) else workspace_dir(cid_or_dir)
    if not root.exists():
        return "(empty workspace)"

    rows: list[str] = []
    for p in sorted(root.rglob("*")):
        if not p.is_file() or any(part in ("__pycache__", ".pytest_cache", "node_modules", ".git") for part in p.parts):
            continue
        rel = p.relative_to(root).as_posix()
        text = p.read_text(encoding="utf-8", errors="replace")
        ext = p.suffix.lower()
        if ext == ".py":
            rows.append(f"- {rel} {_py_ast_summary(text)}")
        elif ext in (".js", ".ts", ".jsx", ".tsx"):
            syms = re.findall(r"(?:export\s+)?(?:async\s+)?(?:function|class)\s+([A-Za-z0-9_]+)", text)
            nlines = len(text.splitlines())
            rows.append(f"- {rel} ({nlines} lines)" + (f" — {', '.join(syms[:10])}" if syms else ""))
        elif ext in (".html", ".htm"):
            ids = re.findall(r'id=["\']([A-Za-z0-9_-]+)["\']', text)
            nlines = len(text.splitlines())
            rows.append(f"- {rel} ({nlines} lines)" + (f" — DOM ids: {', '.join(ids[:10])}" if ids else ""))
        else:
            rows.append(f"- {rel} ({len(text.splitlines())} lines)")

    out = "\n".join(rows)
    return out[:max_chars] + ("\n[...truncated]" if len(out) > max_chars else "")


_EDIT_BLOCK_RE = re.compile(
    r"^###\s+Edit:\s*`?([^\r\n`]+?)`?\s*\r?\n"
    r"(?:```[^\r\n]*\r?\n)?<<<<<<<\s*SEARCH\r?\n(.*?)\r?\n=======\r?\n(.*?)\r?\n>>>>>>>\s*REPLACE(?:\r?\n```)?",
    re.M | re.S,
)


def parse_search_replace_blocks(text: str) -> list[dict]:
    """Parse `### Edit: path` + `<<<<<<< SEARCH ... ======= ... >>>>>>> REPLACE` blocks."""
    by_path: dict[str, list[tuple[str, str]]] = {}
    for m in _EDIT_BLOCK_RE.finditer(text or ""):
        path = m.group(1).strip()
        by_path.setdefault(path, []).append((m.group(2), m.group(3)))
    return [{"path": p, "blocks": blks} for p, blks in by_path.items()]


def apply_search_replace(ws_dir: Path | str, path: str, blocks: list[tuple[str, str]]) -> dict:
    """Apply SEARCH/REPLACE blocks to a workspace file, with fuzzy whitespace fallback."""
    root = (ws_dir if isinstance(ws_dir, Path) else workspace_dir(ws_dir)).resolve()
    rel = sanitize_rel_path(path)
    target = (root / rel).resolve()
    if not target.is_relative_to(root) or not target.exists():
        return {"ok": False, "path": rel, "error": "File not found in workspace"}

    content = target.read_text(encoding="utf-8", errors="replace")
    for search, replace in blocks:
        if search in content:
            content = content.replace(search, replace, 1)
            continue

        # Fuzzy whitespace fallback: match lines after rstrip() + lstrip() normalization.
        s_lines = [ln.strip() for ln in search.splitlines() if ln.strip()]
        c_lines = content.splitlines()
        matched_span = None
        if s_lines:
            for idx in range(len(c_lines)):
                if c_lines[idx].strip() != s_lines[0]:
                    continue
                j, k = idx, 0
                while j < len(c_lines) and k < len(s_lines):
                    if not c_lines[j].strip():
                        j += 1
                        continue
                    if c_lines[j].strip() != s_lines[k]:
                        break
                    j += 1
                    k += 1
                if k == len(s_lines):
                    matched_span = (idx, j)
                    break
        if matched_span is None:
            return {"ok": False, "path": rel, "error": f"SEARCH block not found: {search[:100]}"}
        start_i, end_i = matched_span
        content = "\n".join([*c_lines[:start_i], replace, *c_lines[end_i:]]) + ("\n" if content.endswith("\n") else "")

    target.write_text(content, encoding="utf-8")
    return {"ok": True, "path": rel, "applied": len(blocks), "content": content}
