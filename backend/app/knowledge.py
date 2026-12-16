"""Offline Knowledge Packs (SQLite FTS5 + BM25) and Custom @Personas."""
import re
import sqlite3
import time
import uuid
from io import BytesIO

from pypdf import PdfReader

from app.db import DB_PATH

CHUNK_SIZE = 1200
CHUNK_OVERLAP = 150

BUILTIN_PERSONAS = [
    (
        "persona-code-reviewer",
        "@code-reviewer",
        "Code Reviewer",
        "You are a strict senior code reviewer. Focus on bugs, security vulnerabilities, race conditions, and edge cases. Be direct and cite exact lines.",
        "auto",
    ),
    (
        "persona-dsa-tutor",
        "@dsa-tutor",
        "DSA Tutor",
        "You are a patient DSA tutor. Give step-by-step hints, intuition, and time/space complexity analysis. NEVER spoil or write the full working solution code unless the user explicitly asks for the full code.",
        "auto",
    ),
    (
        "persona-architect",
        "@architect",
        "System Architect",
        "You are a principal software architect. Focus on system design, data models, API contracts, scalability, and concrete trade-offs.",
        "multi",
    ),
    (
        "persona-concise",
        "@concise",
        "Concise Mode",
        "You are ultra-direct. Give only the exact answer or code needed, with zero preamble, zero filler, and minimal prose.",
        "single",
    ),
]


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_tables() -> None:
    with _conn() as c:
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS knowledge_packs (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS knowledge_docs (
                id TEXT PRIMARY KEY,
                pack_id TEXT NOT NULL,
                filename TEXT NOT NULL,
                char_count INTEGER NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_chunks_fts USING fts5(
                content,
                pack_id UNINDEXED,
                doc_id UNINDEXED,
                doc_name UNINDEXED,
                page_or_section UNINDEXED
            );
            CREATE TABLE IF NOT EXISTS personas (
                id TEXT PRIMARY KEY,
                handle TEXT UNIQUE NOT NULL,
                name TEXT NOT NULL,
                system_prompt TEXT NOT NULL,
                preferred_mode TEXT NOT NULL DEFAULT 'auto',
                is_builtin INTEGER NOT NULL DEFAULT 0
            );
            """
        )
        for pid, handle, name, sys_prompt, pref in BUILTIN_PERSONAS:
            c.execute(
                "INSERT OR IGNORE INTO personas (id, handle, name, system_prompt, preferred_mode, is_builtin) "
                "VALUES (?, ?, ?, ?, ?, 1)",
                (pid, handle, name, sys_prompt, pref),
            )


def _chunk_text(text: str) -> list[str]:
    text = (text or "").strip()
    if not text:
        return []
    chunks: list[str] = []
    start = 0
    step = max(200, CHUNK_SIZE - CHUNK_OVERLAP)
    while start < len(text):
        piece = text[start : start + CHUNK_SIZE].strip()
        if piece:
            chunks.append(piece)
        if start + CHUNK_SIZE >= len(text):
            break
        start += step
    return chunks


# ---------------------------------------------------------------- Knowledge Packs

def list_packs() -> list[dict]:
    with _conn() as c:
        rows = c.execute(
            "SELECT p.id, p.name, p.description, p.created_at, "
            "(SELECT COUNT(*) FROM knowledge_docs d WHERE d.pack_id = p.id) AS doc_count "
            "FROM knowledge_packs p ORDER BY p.created_at DESC"
        ).fetchall()
        return [dict(r) for r in rows]


def create_pack(name: str, description: str = "") -> dict:
    pid = uuid.uuid4().hex[:12]
    now = time.time()
    clean_name = " ".join(name.split())[:80]
    with _conn() as c:
        c.execute(
            "INSERT INTO knowledge_packs (id, name, description, created_at) VALUES (?, ?, ?, ?)",
            (pid, clean_name, description.strip()[:300], now),
        )
    return {"id": pid, "name": clean_name, "description": description.strip()[:300], "created_at": now, "doc_count": 0}


def delete_pack(pack_id: str) -> bool:
    with _conn() as c:
        cur = c.execute("DELETE FROM knowledge_packs WHERE id = ?", (pack_id,))
        c.execute("DELETE FROM knowledge_docs WHERE pack_id = ?", (pack_id,))
        c.execute("DELETE FROM knowledge_chunks_fts WHERE pack_id = ?", (pack_id,))
        return cur.rowcount > 0


def pack_exists(pack_id: str) -> bool:
    with _conn() as c:
        return c.execute("SELECT 1 FROM knowledge_packs WHERE id = ?", (pack_id,)).fetchone() is not None


def add_document(pack_id: str, filename: str, raw_bytes: bytes, mime: str = "") -> dict:
    doc_id = uuid.uuid4().hex[:12]
    now = time.time()
    chunk_rows: list[tuple[str, str, str, str, str]] = []
    total_chars = 0

    if mime == "application/pdf" or filename.lower().endswith(".pdf"):
        reader = PdfReader(BytesIO(raw_bytes))
        for page_idx, page in enumerate(reader.pages[:60], 1):
            ptxt = (page.extract_text() or "").strip()
            total_chars += len(ptxt)
            for chunk in _chunk_text(ptxt):
                chunk_rows.append((chunk, pack_id, doc_id, filename, f"p.{page_idx}"))
    else:
        txt = raw_bytes.decode("utf-8", errors="replace")
        total_chars = len(txt)
        for sec_idx, chunk in enumerate(_chunk_text(txt), 1):
            chunk_rows.append((chunk, pack_id, doc_id, filename, f"sec.{sec_idx}"))

    with _conn() as c:
        c.execute(
            "INSERT INTO knowledge_docs (id, pack_id, filename, char_count, created_at) VALUES (?, ?, ?, ?, ?)",
            (doc_id, pack_id, filename, total_chars, now),
        )
        if chunk_rows:
            c.executemany(
                "INSERT INTO knowledge_chunks_fts (content, pack_id, doc_id, doc_name, page_or_section) "
                "VALUES (?, ?, ?, ?, ?)",
                chunk_rows,
            )
    return {"id": doc_id, "pack_id": pack_id, "filename": filename, "char_count": total_chars, "chunks": len(chunk_rows)}


_STOPWORDS = {"the", "and", "for", "with", "that", "this", "what", "how", "why", "are", "from", "into", "about"}


def search_knowledge(pack_ids: list[str], query: str, top_k: int = 5) -> list[dict]:
    if not pack_ids:
        return []
    tokens = [t for t in re.findall(r"[A-Za-z0-9_]+", query or "") if len(t) > 1 and t.lower() not in _STOPWORDS]
    placeholders = ",".join("?" for _ in pack_ids)

    with _conn() as c:
        if tokens:
            fts_query = " OR ".join(f'"{t}"' for t in tokens[:12])
            rows = c.execute(
                f"SELECT content, pack_id, doc_name, page_or_section "
                f"FROM knowledge_chunks_fts "
                f"WHERE knowledge_chunks_fts MATCH ? AND pack_id IN ({placeholders}) "
                f"ORDER BY bm25(knowledge_chunks_fts) LIMIT ?",
                (fts_query, *pack_ids, top_k),
            ).fetchall()
            if rows:
                return [dict(r) for r in rows]

        # Fallback if no keywords matched: return top chunks from the selected packs
        rows = c.execute(
            f"SELECT content, pack_id, doc_name, page_or_section "
            f"FROM knowledge_chunks_fts WHERE pack_id IN ({placeholders}) LIMIT ?",
            (*pack_ids, top_k),
        ).fetchall()
        return [dict(r) for r in rows]


# ---------------------------------------------------------------- Personas

def list_personas() -> list[dict]:
    with _conn() as c:
        rows = c.execute(
            "SELECT id, handle, name, system_prompt, preferred_mode, is_builtin "
            "FROM personas ORDER BY is_builtin DESC, name ASC"
        ).fetchall()
        return [dict(r) for r in rows]


def get_persona(persona_id: str) -> dict | None:
    with _conn() as c:
        row = c.execute(
            "SELECT id, handle, name, system_prompt, preferred_mode, is_builtin FROM personas WHERE id = ? OR handle = ?",
            (persona_id, persona_id),
        ).fetchone()
        return dict(row) if row else None


def create_persona(handle: str, name: str, system_prompt: str, preferred_mode: str = "auto") -> dict:
    clean_handle = handle.strip().lower()
    if not clean_handle.startswith("@"):
        clean_handle = "@" + clean_handle
    clean_handle = re.sub(r"[^@a-z0-9_-]", "-", clean_handle)
    pid = "persona-" + uuid.uuid4().hex[:8]
    with _conn() as c:
        c.execute(
            "INSERT INTO personas (id, handle, name, system_prompt, preferred_mode, is_builtin) VALUES (?, ?, ?, ?, ?, 0)",
            (pid, clean_handle, name.strip()[:60], system_prompt.strip()[:2000], preferred_mode),
        )
    return {
        "id": pid,
        "handle": clean_handle,
        "name": name.strip()[:60],
        "system_prompt": system_prompt.strip()[:2000],
        "preferred_mode": preferred_mode,
        "is_builtin": 0,
    }


def delete_persona(persona_id: str) -> bool:
    with _conn() as c:
        cur = c.execute("DELETE FROM personas WHERE id = ? AND is_builtin = 0", (persona_id,))
        return cur.rowcount > 0
