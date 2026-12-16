"""Persistent per-chat project workspace on disk, with path sanitization, repo map, diff editing, snapshots, and verification runners."""
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import time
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
        if any(part in ("__pycache__", ".pytest_cache", "node_modules", ".git", ".snapshots") for part in p.parts):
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


def verify_cross_file_contracts(cid: str) -> list[dict]:
    """Fast deterministic check (<50ms): 0-byte stubs, HTML<->JS DOM IDs, local asset links, and API routes."""
    files = list_files(cid)
    if not files:
        return []
    by_path = {f["path"]: f["content"] for f in files}
    html_files = [f for f in files if f["path"].lower().endswith((".html", ".htm"))]
    js_files = [f for f in files if f["path"].lower().endswith((".js", ".mjs"))]
    py_files = [f for f in files if f["path"].lower().endswith(".py")]
    failures: list[dict] = []

    # 1. Catch 0-byte files or tiny vendor .min.js/.min.css stubs
    for f in files:
        p = f["path"].lower()
        if not f["content"].strip():
            failures.append({"path": f["path"], "error": "File is empty (0 bytes)"})
        elif (p.endswith(".min.js") or p.endswith(".min.css")) and len(f["content"].strip()) < 800:
            failures.append({"path": f["path"], "error": "Vendor .min stub detected; use a CDN URL or native JS instead"})

    # 2. Collect HTML DOM IDs and check local <script src> / <link href>
    html_ids: set[str] = set()
    for hf in html_files:
        html_ids.update(re.findall(r'id=["\']([A-Za-z0-9_-]+)["\']', hf["content"]))
        for asset in re.findall(r'(?:src|href)=["\']([^"\']+)["\']', hf["content"]):
            if asset.startswith(("http://", "https://", "//", "data:", "#")):
                continue
            clean = asset.split("?", 1)[0].lstrip("/")
            candidates = {clean, f"static/{clean}", clean.removeprefix("static/")}
            if not any(c in by_path or any(p.endswith("/" + c) for p in by_path) for c in candidates):
                failures.append({"path": hf["path"], "error": f"Referenced local asset `{asset}` does not exist in workspace"})

    # 3. Check JS getElementById / querySelector('#id') against HTML IDs (skip React root-only shells)
    is_spa_mount = len(html_ids) <= 2 and any(x in html_ids for x in ("root", "app"))
    if html_files and html_ids and not is_spa_mount:
        for jf in js_files:
            if jf["path"].lower().endswith(".min.js"):
                continue
            referenced = set(re.findall(r"getElementById\(\s*['\"]([A-Za-z0-9_-]+)['\"]\s*\)", jf["content"]))
            referenced.update(re.findall(r"querySelector\(\s*['\"]#([A-Za-z0-9_-]+)['\"]\s*\)", jf["content"]))
            missing = sorted(i for i in referenced if i not in html_ids)
            if missing:
                failures.append({
                    "path": jf["path"],
                    "error": f"DOM IDs {missing} referenced in JS do not exist in HTML (available: {sorted(html_ids)[:18]})",
                })

    # 4. Check JS fetch('/api/...') against Python backend routes (when backend routes exist)
    py_routes: set[str] = set()
    for pf in py_files:
        for r in re.findall(r'@(?:app|router)\.(?:get|post|put|delete|patch|route)\(\s*["\']([^"\']+)["\']', pf["content"]):
            py_routes.add(r.split("<", 1)[0].rstrip("/") or "/")
    if py_routes:
        for jf in js_files:
            for url in re.findall(r'fetch\(\s*["\'](/api/[^"\'?]+)', jf["content"]):
                norm = url.rstrip("/")
                if not any(norm == pr or norm.startswith(pr + "/") for pr in py_routes):
                    failures.append({
                        "path": jf["path"],
                        "error": f"API endpoint `{url}` called in JS is not defined in backend routes ({sorted(py_routes)[:12]})",
                    })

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
        if not p.is_file() or any(part in ("__pycache__", ".pytest_cache", "node_modules", ".git", ".snapshots") for part in p.parts):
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


# ---------------------------------------------------------------- auto-snapshots & rollback

MAX_SNAPSHOTS = 10


def create_snapshot(cid: str, changed_count: int = 0) -> str | None:
    """Copy current workspace files into .snapshots/turn_{n}, keeping the last 10."""
    files = list_files(cid)
    if not files:
        return None
    root = workspace_dir(cid)
    snap_root = root / ".snapshots"
    snap_root.mkdir(parents=True, exist_ok=True)

    existing_nums = []
    for d in snap_root.iterdir():
        if d.is_dir() and d.name.startswith("turn_"):
            try:
                existing_nums.append(int(d.name.split("_", 1)[1]))
            except ValueError:
                pass
    next_num = (max(existing_nums) + 1) if existing_nums else 1
    snap_id = f"turn_{next_num}"
    dest = snap_root / snap_id
    dest.mkdir(parents=True, exist_ok=True)

    for f in files:
        target = dest / f["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f["content"], encoding="utf-8")

    meta = {
        "id": snap_id,
        "created_at": time.time(),
        "files_count": len(files),
        "changed_count": changed_count,
    }
    (dest / ".meta.json").write_text(json.dumps(meta), encoding="utf-8")

    # Prune oldest beyond MAX_SNAPSHOTS
    all_snaps = sorted(
        [d for d in snap_root.iterdir() if d.is_dir() and d.name.startswith("turn_")],
        key=lambda d: int(d.name.split("_", 1)[1]) if d.name.split("_", 1)[1].isdigit() else 0,
    )
    for old in all_snaps[:-MAX_SNAPSHOTS]:
        shutil.rmtree(old, ignore_errors=True)
    return snap_id


def list_snapshots(cid: str) -> list[dict]:
    """List available snapshots newest-first."""
    snap_root = workspace_dir(cid) / ".snapshots"
    if not snap_root.exists():
        return []
    out: list[dict] = []
    for d in snap_root.iterdir():
        if not d.is_dir() or not d.name.startswith("turn_"):
            continue
        meta_file = d / ".meta.json"
        if meta_file.exists():
            try:
                out.append(json.loads(meta_file.read_text(encoding="utf-8")))
                continue
            except Exception:
                pass
        out.append({"id": d.name, "created_at": d.stat().st_mtime, "files_count": 0, "changed_count": 0})
    out.sort(key=lambda x: int(x["id"].split("_", 1)[1]) if x["id"].split("_", 1)[1].isdigit() else 0, reverse=True)
    return out


def revert_snapshot(cid: str, snapshot_id: str) -> list[dict]:
    """Restore workspace files from .snapshots/{snapshot_id} and return restored files."""
    if not re.match(r"^turn_\d+$", snapshot_id or ""):
        raise ValueError(f"Invalid snapshot id: {snapshot_id}")
    root = workspace_dir(cid)
    snap_dir = root / ".snapshots" / snapshot_id
    if not snap_dir.exists() or not snap_dir.is_dir():
        raise FileNotFoundError(f"Snapshot not found: {snapshot_id}")

    # Remove current workspace files (preserve .snapshots)
    for item in list(root.iterdir()):
        if item.name == ".snapshots":
            continue
        if item.is_dir():
            shutil.rmtree(item, ignore_errors=True)
        else:
            item.unlink(missing_ok=True)

    # Restore files from snapshot
    for p in snap_dir.rglob("*"):
        if not p.is_file() or p.name == ".meta.json":
            continue
        rel = p.relative_to(snap_dir)
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, target)

    return list_files(cid)
