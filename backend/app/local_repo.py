"""Scoped Human-in-the-Loop local folder editing (Phase 4B).

Strictly blocks .git, .venv, node_modules, __pycache__, .env*, and any path outside
the user-linked local_folder_path. Never writes to disk until explicitly approved.
"""
from __future__ import annotations

import re
from pathlib import Path

from . import db, workspace

BACKUP_ROOT = Path(__file__).resolve().parent.parent / ".local_backups"

BLOCKED_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".snapshots",
    ".mypy_cache",
}


def is_blocked_component(name: str) -> bool:
    low = name.lower()
    return low in BLOCKED_DIRS or low == ".env" or low.startswith(".env.")


def validate_folder_path(folder_path: str) -> Path:
    if not folder_path or not folder_path.strip():
        raise ValueError("local_folder_path is empty")
    root = Path(folder_path.strip()).expanduser().resolve()
    if not root.exists() or not root.is_dir():
        raise ValueError(f"Folder does not exist: {folder_path}")
    return root


def resolve_safe_path(root: Path, rel_path: str) -> tuple[Path, str]:
    raw = (rel_path or "").strip().replace("\\", "/")
    if not raw or raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise ValueError(f"Blocked absolute or empty path: {rel_path}")
    parts = [p for p in raw.split("/") if p and p != "."]
    if not parts or any(p == ".." for p in parts):
        raise ValueError(f"Blocked path traversal: {rel_path}")
    if any(is_blocked_component(p) for p in parts):
        raise ValueError(f"Blocked protected path: {rel_path}")
    clean_rel = "/".join(parts)
    target = (root / clean_rel).resolve()
    if not target.is_relative_to(root.resolve()):
        raise ValueError(f"Path escapes linked folder: {rel_path}")
    return target, clean_rel


def list_local_files(folder_path: str, max_files: int = 80, max_bytes: int = 200_000) -> list[dict]:
    root = validate_folder_path(folder_path)
    out: list[dict] = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel_parts = p.relative_to(root).parts
        if any(is_blocked_component(part) for part in rel_parts):
            continue
        if p.stat().st_size > max_bytes:
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        rel = p.relative_to(root).as_posix()
        ext = p.suffix.lstrip(".").lower() or "text"
        out.append({"path": rel, "language": ext, "content": text})
        if len(out) >= max_files:
            break
    return out


def build_local_repo_map(folder_path: str, max_chars: int = 4000) -> str:
    files = list_local_files(folder_path)
    if not files:
        return "(empty or no readable text files in linked folder)"
    rows: list[str] = []
    for f in files:
        rel = f["path"]
        text = f["content"]
        ext = ("." + f["language"]).lower()
        if ext == ".py":
            rows.append(f"- {rel} {workspace._py_ast_summary(text)}")
        elif ext in (".js", ".ts", ".jsx", ".tsx"):
            syms = re.findall(r"(?:export\s+)?(?:async\s+)?(?:function|class)\s+([A-Za-z0-9_]+)", text)
            rows.append(f"- {rel} ({len(text.splitlines())} lines)" + (f" — {', '.join(syms[:10])}" if syms else ""))
        else:
            rows.append(f"- {rel} ({len(text.splitlines())} lines)")
    out = "\n".join(rows)
    return out[:max_chars] + ("\n[...truncated]" if len(out) > max_chars else "")


def _apply_blocks_in_memory(content: str, blocks: list[tuple[str, str]]) -> str | None:
    updated = content
    for search, replace in blocks:
        if search in updated:
            updated = updated.replace(search, replace, 1)
            continue
        s_lines = [ln.strip() for ln in search.splitlines() if ln.strip()]
        c_lines = updated.splitlines()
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
            return None
        start_i, end_i = matched_span
        updated = "\n".join([*c_lines[:start_i], replace, *c_lines[end_i:]]) + (
            "\n" if updated.endswith("\n") else ""
        )
    return updated


def preview_search_replace(folder_path: str, rel_path: str, blocks: list[tuple[str, str]]) -> dict:
    root = validate_folder_path(folder_path)
    target, clean_rel = resolve_safe_path(root, rel_path)
    if not target.exists() or not target.is_file():
        return {"ok": False, "path": clean_rel, "error": f"File not found: {clean_rel}"}
    before = target.read_text(encoding="utf-8", errors="replace")
    after = _apply_blocks_in_memory(before, blocks)
    if after is None:
        return {"ok": False, "path": clean_rel, "error": "SEARCH block did not match file content"}
    return {"ok": True, "path": clean_rel, "before_content": before, "after_content": after}


def apply_approved_edit(edit_id: str) -> dict:
    edit = db.get_pending_edit(edit_id)
    if not edit:
        raise ValueError("Pending edit not found")
    if edit["status"] != "pending":
        raise ValueError(f"Edit is already {edit['status']}")
    folder = db.get_local_folder(edit["chat_id"])
    if not folder:
        raise ValueError("Conversation has no linked local_folder_path")
    root = validate_folder_path(folder)
    target, clean_rel = resolve_safe_path(root, edit["rel_path"])

    # Save .bak backup inside backend/.local_backups/{chat_id}/ before writing
    backup_dir = BACKUP_ROOT / edit["chat_id"]
    backup_dir.mkdir(parents=True, exist_ok=True)
    safe_name = clean_rel.replace("/", "__")
    backup_path = backup_dir / f"{edit_id}_{safe_name}.bak"
    if target.exists():
        backup_path.write_text(target.read_text(encoding="utf-8", errors="replace"), encoding="utf-8")
    else:
        backup_path.write_text("", encoding="utf-8")

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(edit["after_content"], encoding="utf-8")
    db.update_pending_edit_status(edit_id, "approved")
    return {
        "ok": True,
        "id": edit_id,
        "status": "approved",
        "rel_path": clean_rel,
        "backup_path": str(backup_path),
    }


def reject_pending_edit(edit_id: str) -> dict:
    edit = db.get_pending_edit(edit_id)
    if not edit:
        raise ValueError("Pending edit not found")
    if edit["status"] != "pending":
        raise ValueError(f"Edit is already {edit['status']}")
    db.update_pending_edit_status(edit_id, "rejected")
    return {"ok": True, "id": edit_id, "status": "rejected", "rel_path": edit["rel_path"]}
