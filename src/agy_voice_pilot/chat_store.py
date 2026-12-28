"""SQLite (WAL mode) persistent chat session & message store inside config.temp_dir."""

from __future__ import annotations

import sqlite3
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

VALID_SESSION_MODES = frozenset({"lm_studio", "antigravity"})
VALID_ROLES = frozenset({"user", "assistant", "system"})


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


class ChatStore:
    """Thread-safe SQLite chat history store with WAL journaling and Markdown export."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path.resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self.db_path),
            check_same_thread=False,
            timeout=10.0,
        )
        self._conn.row_factory = sqlite3.Row
        self._closed = False
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA synchronous=NORMAL;")
            cur.execute("PRAGMA busy_timeout=10000;")
            cur.execute("PRAGMA temp_store=MEMORY;")
            cur.execute("PRAGMA foreign_keys=ON;")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    mode TEXT NOT NULL DEFAULT 'lm_studio',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    raw_transcript TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT 'text',
                    elapsed_ms REAL NOT NULL DEFAULT 0.0,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
                )
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_messages_session_id
                ON messages(session_id, id)
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self._conn.close()
            except Exception:
                pass

    def __enter__(self) -> ChatStore:
        return self

    def __exit__(self, *args: Any) -> None:
        del args
        self.close()

    @staticmethod
    def _row_to_session(row: sqlite3.Row) -> dict[str, Any]:
        keys = set(row.keys())
        data: dict[str, Any] = {
            "id": row["id"],
            "title": row["title"],
            "mode": row["mode"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
        if "message_count" in keys:
            data["message_count"] = int(row["message_count"] or 0)
        if "last_preview" in keys:
            data["last_preview"] = str(row["last_preview"] or "")
        return data

    @staticmethod
    def _row_to_message(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "session_id": row["session_id"],
            "role": row["role"],
            "content": row["content"],
            "raw_transcript": row["raw_transcript"],
            "source": row["source"],
            "elapsed_ms": float(row["elapsed_ms"] or 0.0),
            "created_at": row["created_at"],
        }

    def create_session(self, title: str = "New Chat", mode: str = "lm_studio") -> dict[str, Any]:
        clean_title = (title or "New Chat").strip()[:120] or "New Chat"
        clean_mode = mode.strip().lower()
        if clean_mode not in VALID_SESSION_MODES:
            clean_mode = "lm_studio"
        session_id = uuid.uuid4().hex[:12]
        now = _utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO sessions (id, title, mode, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (session_id, clean_title, clean_mode, now, now),
            )
            self._conn.commit()
        return {
            "id": session_id,
            "title": clean_title,
            "mode": clean_mode,
            "created_at": now,
            "updated_at": now,
            "message_count": 0,
            "last_preview": "",
        }

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT s.*,
                       (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.id) AS message_count,
                       COALESCE(
                           (SELECT m2.content FROM messages m2
                            WHERE m2.session_id = s.id ORDER BY m2.id DESC LIMIT 1),
                           ''
                       ) AS last_preview
                FROM sessions s
                WHERE s.id = ?
                """,
                (session_id,),
            ).fetchone()
            return self._row_to_session(row) if row is not None else None

    def list_sessions(self, query: str = "", limit: int = 100) -> list[dict[str, Any]]:
        clean_q = query.strip()
        capped_limit = max(1, min(500, int(limit)))
        with self._lock:
            if not clean_q:
                rows = self._conn.execute(
                    """
                    SELECT s.*,
                           (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.id) AS message_count,
                           COALESCE(
                               (SELECT m2.content FROM messages m2
                                WHERE m2.session_id = s.id ORDER BY m2.id DESC LIMIT 1),
                               ''
                           ) AS last_preview
                    FROM sessions s
                    ORDER BY s.updated_at DESC, s.rowid DESC
                    LIMIT ?
                    """,
                    (capped_limit,),
                ).fetchall()
            else:
                pattern = f"%{clean_q.lower()}%"
                rows = self._conn.execute(
                    """
                    SELECT DISTINCT s.*,
                           (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.id) AS message_count,
                           COALESCE(
                               (SELECT m2.content FROM messages m2
                                WHERE m2.session_id = s.id ORDER BY m2.id DESC LIMIT 1),
                               ''
                           ) AS last_preview
                    FROM sessions s
                    LEFT JOIN messages m_search ON m_search.session_id = s.id
                    WHERE LOWER(s.title) LIKE ?
                       OR LOWER(COALESCE(m_search.content, '')) LIKE ?
                       OR LOWER(COALESCE(m_search.raw_transcript, '')) LIKE ?
                    ORDER BY s.updated_at DESC, s.rowid DESC
                    LIMIT ?
                    """,
                    (pattern, pattern, pattern, capped_limit),
                ).fetchall()
            return [self._row_to_session(r) for r in rows]

    def rename_session(self, session_id: str, title: str) -> dict[str, Any] | None:
        clean_title = title.strip()[:120]
        if not clean_title:
            raise ValueError("Session title cannot be empty")
        now = _utc_now_iso()
        with self._lock:
            cur = self._conn.execute(
                "UPDATE sessions SET title = ?, updated_at = ? WHERE id = ?",
                (clean_title, now, session_id),
            )
            self._conn.commit()
            if cur.rowcount == 0:
                return None
        return self.get_session(session_id)

    def update_session_mode(self, session_id: str, mode: str) -> dict[str, Any] | None:
        clean_mode = mode.strip().lower()
        if clean_mode not in VALID_SESSION_MODES:
            raise ValueError(f"Unsupported session mode: {mode!r}")
        now = _utc_now_iso()
        with self._lock:
            cur = self._conn.execute(
                "UPDATE sessions SET mode = ?, updated_at = ? WHERE id = ?",
                (clean_mode, now, session_id),
            )
            self._conn.commit()
            if cur.rowcount == 0:
                return None
        return self.get_session(session_id)

    def delete_session(self, session_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def add_message(
        self,
        session_id: str,
        role: str,
        content: str,
        raw_transcript: str = "",
        source: str = "text",
        elapsed_ms: float = 0.0,
    ) -> dict[str, Any]:
        clean_role = role.strip().lower()
        if clean_role not in VALID_ROLES:
            raise ValueError(f"Unsupported role: {role!r}")
        now = _utc_now_iso()
        with self._lock:
            sess = self._conn.execute(
                "SELECT id, title FROM sessions WHERE id = ?",
                (session_id,),
            ).fetchone()
            if sess is None:
                raise KeyError(f"Session not found: {session_id}")

            cur = self._conn.execute(
                """
                INSERT INTO messages (
                    session_id, role, content, raw_transcript, source, elapsed_ms, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    clean_role,
                    content,
                    raw_transcript or "",
                    source or "text",
                    float(elapsed_ms or 0.0),
                    now,
                ),
            )
            msg_id = int(cur.lastrowid or 0)

            # Auto-title default "New Chat" session from first user message
            new_title = sess["title"]
            if clean_role == "user" and new_title in {"New Chat", "Cuộc trò chuyện mới"}:
                first_line = content.strip().splitlines()[0] if content.strip() else ""
                if first_line:
                    new_title = first_line[:48] + ("..." if len(first_line) > 48 else "")

            self._conn.execute(
                "UPDATE sessions SET title = ?, updated_at = ? WHERE id = ?",
                (new_title, now, session_id),
            )
            self._conn.commit()

        return {
            "id": msg_id,
            "session_id": session_id,
            "role": clean_role,
            "content": content,
            "raw_transcript": raw_transcript or "",
            "source": source or "text",
            "elapsed_ms": float(elapsed_ms or 0.0),
            "created_at": now,
        }

    def get_messages(self, session_id: str, limit: int = 500) -> list[dict[str, Any]]:
        capped = max(1, min(2000, int(limit)))
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, session_id, role, content, raw_transcript, source, elapsed_ms, created_at
                FROM messages
                WHERE session_id = ?
                ORDER BY id ASC
                LIMIT ?
                """,
                (session_id, capped),
            ).fetchall()
            return [self._row_to_message(r) for r in rows]

    def export_session_markdown(self, session_id: str) -> str | None:
        session = self.get_session(session_id)
        if session is None:
            return None
        messages = self.get_messages(session_id, limit=2000)
        lines: list[str] = [
            f"# {session['title']}",
            "",
            f"- **Session ID:** `{session['id']}`",
            f"- **Engine Mode:** `{session['mode']}`",
            f"- **Created:** {session['created_at']}",
            f"- **Updated:** {session['updated_at']}",
            "",
            "---",
            "",
        ]
        for msg in messages:
            role_label = msg["role"].capitalize()
            meta = f"*{msg['created_at']}* · `{msg['source']}`"
            if msg["elapsed_ms"] > 0:
                meta += f" · `{msg['elapsed_ms']:.0f}ms`"
            lines.append(f"## {role_label}")
            lines.append(meta)
            lines.append("")
            if msg["raw_transcript"] and msg["raw_transcript"].strip() != msg["content"].strip():
                lines.append(f"> **Raw Voice Transcript:** {msg['raw_transcript']}")
                lines.append("")
            lines.append(msg["content"])
            lines.append("")
            lines.append("---")
            lines.append("")
        return "\n".join(lines).strip() + "\n"
