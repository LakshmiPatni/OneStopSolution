"""SQLite persistence: conversations, messages, and per-attempt model usage (for telemetry).

The database file is backend/chat_history.db. Standard library only, no ORM.
"""
import json
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "chat_history.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    local_folder_path TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pending_local_edits (
    id TEXT PRIMARY KEY,
    chat_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    rel_path TEXT NOT NULL,
    before_content TEXT NOT NULL,
    after_content TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pending_edits_chat ON pending_local_edits(chat_id, created_at);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    meta TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, id);
CREATE TABLE IF NOT EXISTS usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    model_id TEXT NOT NULL,
    status TEXT NOT NULL,
    latency_ms INTEGER,
    error TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_usage_model ON usage(model_id, id);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    with closing(_connect()) as conn, conn:
        conn.executescript(SCHEMA)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(conversations)").fetchall()}
        if "local_folder_path" not in cols:
            conn.execute("ALTER TABLE conversations ADD COLUMN local_folder_path TEXT")


# ---------------------------------------------------------------- conversations

def create_conversation(title: str = "New chat") -> str:
    cid = uuid.uuid4().hex
    ts = now()
    with closing(_connect()) as conn, conn:
        conn.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (cid, title[:80] or "New chat", ts, ts),
        )
    return cid


def conversation_exists(cid: str) -> bool:
    with closing(_connect()) as conn:
        return conn.execute("SELECT 1 FROM conversations WHERE id = ?", (cid,)).fetchone() is not None


def list_conversations(query: str = "") -> list[dict]:
    with closing(_connect()) as conn:
        if query.strip():
            like = f"%{query.strip()}%"
            rows = conn.execute(
                """SELECT c.* FROM conversations c
                   WHERE c.title LIKE ? OR c.id IN (SELECT conversation_id FROM messages WHERE content LIKE ?)
                   ORDER BY c.updated_at DESC""",
                (like, like),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM conversations ORDER BY updated_at DESC").fetchall()
        return [dict(r) for r in rows]


def get_conversation(cid: str) -> dict | None:
    with closing(_connect()) as conn:
        row = conn.execute("SELECT * FROM conversations WHERE id = ?", (cid,)).fetchone()
        if row is None:
            return None
        msgs = conn.execute(
            "SELECT role, content, meta, created_at FROM messages WHERE conversation_id = ? ORDER BY id",
            (cid,),
        ).fetchall()
        data = dict(row)
        data["messages"] = [
            {**dict(m), "meta": json.loads(m["meta"]) if m["meta"] else None} for m in msgs
        ]
        return data


def rename_conversation(cid: str, title: str) -> bool:
    with closing(_connect()) as conn, conn:
        cur = conn.execute("UPDATE conversations SET title = ? WHERE id = ?", (title.strip()[:80], cid))
        return cur.rowcount > 0


def set_local_folder(cid: str, folder_path: str | None) -> bool:
    val = folder_path.strip() if folder_path and folder_path.strip() else None
    with closing(_connect()) as conn, conn:
        cur = conn.execute("UPDATE conversations SET local_folder_path = ? WHERE id = ?", (val, cid))
        return cur.rowcount > 0


def get_local_folder(cid: str) -> str | None:
    with closing(_connect()) as conn:
        row = conn.execute("SELECT local_folder_path FROM conversations WHERE id = ?", (cid,)).fetchone()
        return row["local_folder_path"] if row else None


def create_pending_edit(chat_id: str, rel_path: str, before_content: str, after_content: str) -> dict:
    eid = uuid.uuid4().hex[:12]
    ts = now()
    with closing(_connect()) as conn, conn:
        conn.execute(
            """INSERT INTO pending_local_edits
               (id, chat_id, rel_path, before_content, after_content, status, created_at)
               VALUES (?, ?, ?, ?, ?, 'pending', ?)""",
            (eid, chat_id, rel_path, before_content, after_content, ts),
        )
    return {
        "id": eid,
        "chat_id": chat_id,
        "rel_path": rel_path,
        "before_content": before_content,
        "after_content": after_content,
        "status": "pending",
        "created_at": ts,
    }


def get_pending_edit(edit_id: str) -> dict | None:
    with closing(_connect()) as conn:
        row = conn.execute("SELECT * FROM pending_local_edits WHERE id = ?", (edit_id,)).fetchone()
        return dict(row) if row else None


def list_pending_edits(chat_id: str) -> list[dict]:
    with closing(_connect()) as conn:
        rows = conn.execute(
            "SELECT * FROM pending_local_edits WHERE chat_id = ? ORDER BY created_at ASC",
            (chat_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def update_pending_edit_status(edit_id: str, status: str) -> bool:
    with closing(_connect()) as conn, conn:
        cur = conn.execute("UPDATE pending_local_edits SET status = ? WHERE id = ?", (status, edit_id))
        return cur.rowcount > 0


def delete_conversation(cid: str) -> bool:
    with closing(_connect()) as conn, conn:
        cur = conn.execute("DELETE FROM conversations WHERE id = ?", (cid,))
        return cur.rowcount > 0


def add_message(cid: str, role: str, content: str, meta: dict | None = None) -> None:
    ts = now()
    with closing(_connect()) as conn, conn:
        conn.execute(
            "INSERT INTO messages (conversation_id, role, content, meta, created_at) VALUES (?, ?, ?, ?, ?)",
            (cid, role, content, json.dumps(meta) if meta else None, ts),
        )
        conn.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (ts, cid))


def truncate_messages(cid: str, keep: int) -> None:
    """Keep only the first `keep` messages of a conversation (used for edit and regenerate)."""
    with closing(_connect()) as conn, conn:
        conn.execute(
            """DELETE FROM messages WHERE conversation_id = ? AND id NOT IN (
                   SELECT id FROM messages WHERE conversation_id = ? ORDER BY id LIMIT ?)""",
            (cid, cid, max(keep, 0)),
        )


# ---------------------------------------------------------------- usage telemetry

def record_usage(model_id: str, status: str, latency_ms: int | None = None, error: str | None = None) -> None:
    """status: ok | rate_limited | timeout | offline | error"""
    with closing(_connect()) as conn, conn:
        conn.execute(
            "INSERT INTO usage (model_id, status, latency_ms, error, created_at) VALUES (?, ?, ?, ?, ?)",
            (model_id, status, latency_ms, (error or "")[:300] or None, now()),
        )


def usage_stats() -> dict[str, dict]:
    """Per-model totals and averages across all recorded attempts."""
    with closing(_connect()) as conn:
        rows = conn.execute(
            """SELECT model_id,
                      COUNT(*) AS requests,
                      SUM(status = 'ok') AS ok,
                      SUM(status = 'rate_limited') AS rate_limited,
                      SUM(status IN ('timeout', 'offline', 'error')) AS failed,
                      AVG(CASE WHEN status = 'ok' THEN latency_ms END) AS avg_latency_ms
               FROM usage GROUP BY model_id"""
        ).fetchall()
        out = {}
        for r in rows:
            d = dict(r)
            d["ok"] = d["ok"] or 0
            d["rate_limited"] = d["rate_limited"] or 0
            d["failed"] = d["failed"] or 0
            d["avg_latency_ms"] = round(d["avg_latency_ms"]) if d["avg_latency_ms"] else None
            out[d["model_id"]] = d
        return out


def last_usage(model_id: str, within_minutes: int = 15) -> dict | None:
    """Most recent attempt for a model, if it happened within the window."""
    since = (datetime.now(timezone.utc) - timedelta(minutes=within_minutes)).isoformat(timespec="seconds")
    with closing(_connect()) as conn:
        row = conn.execute(
            "SELECT status, error, created_at FROM usage WHERE model_id = ? AND created_at >= ? ORDER BY id DESC LIMIT 1",
            (model_id, since),
        ).fetchone()
        return dict(row) if row else None
