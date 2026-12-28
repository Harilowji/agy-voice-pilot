"""Transparent local SQLite (WAL) Companion Memory store inside config.temp_dir/chat_history.db."""

from __future__ import annotations

import re
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

VALID_MEMORY_CATEGORIES: frozenset[str] = frozenset(
    {"preference", "project", "pronunciation", "workflow"}
)
_TOKEN_RE = re.compile(r"[\wÀ-ỹ]{2,}", re.UNICODE)


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


class MemoryStore:
    """Thread-safe local memory table co-located in chat_history.db (WAL mode)."""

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
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category TEXT NOT NULL DEFAULT 'preference',
                    content TEXT NOT NULL,
                    pinned INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_memories_pinned_updated
                ON memories(pinned DESC, updated_at DESC)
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

    def __enter__(self) -> MemoryStore:
        return self

    def __exit__(self, *args: Any) -> None:
        del args
        self.close()

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "category": str(row["category"]),
            "content": str(row["content"]),
            "pinned": bool(row["pinned"]),
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
        }

    def list_memories(
        self,
        category: str = "",
        query: str = "",
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        capped = max(1, min(500, int(limit)))
        clean_cat = category.strip().lower()
        clean_q = query.strip().lower()
        clauses: list[str] = []
        params: list[Any] = []
        if clean_cat in VALID_MEMORY_CATEGORIES:
            clauses.append("category = ?")
            params.append(clean_cat)
        if clean_q:
            clauses.append("LOWER(content) LIKE ?")
            params.append(f"%{clean_q}%")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(capped)

        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT id, category, content, pinned, created_at, updated_at
                FROM memories
                {where}
                ORDER BY pinned DESC, updated_at DESC, id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
            return [self._row_to_dict(r) for r in rows]

    def add_memory(
        self,
        content: str,
        category: str = "preference",
        pinned: bool = False,
    ) -> dict[str, Any]:
        clean_content = content.strip()[:400]
        if not clean_content:
            raise ValueError("Memory content cannot be empty")
        clean_cat = category.strip().lower()
        if clean_cat not in VALID_MEMORY_CATEGORIES:
            raise ValueError(f"Invalid memory category: {category!r}")
        now = _utc_now_iso()
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO memories (category, content, pinned, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (clean_cat, clean_content, 1 if pinned else 0, now, now),
            )
            mem_id = int(cur.lastrowid or 0)
            self._conn.commit()
        return {
            "id": mem_id,
            "category": clean_cat,
            "content": clean_content,
            "pinned": bool(pinned),
            "created_at": now,
            "updated_at": now,
        }

    def update_memory(
        self,
        memory_id: int,
        content: str | None = None,
        category: str | None = None,
        pinned: bool | None = None,
    ) -> dict[str, Any] | None:
        updates: list[str] = []
        params: list[Any] = []
        if content is not None:
            clean = content.strip()[:400]
            if not clean:
                raise ValueError("Memory content cannot be empty")
            updates.append("content = ?")
            params.append(clean)
        if category is not None:
            clean_cat = category.strip().lower()
            if clean_cat not in VALID_MEMORY_CATEGORIES:
                raise ValueError(f"Invalid memory category: {category!r}")
            updates.append("category = ?")
            params.append(clean_cat)
        if pinned is not None:
            updates.append("pinned = ?")
            params.append(1 if pinned else 0)
        if not updates:
            return self.get_memory(memory_id)

        now = _utc_now_iso()
        updates.append("updated_at = ?")
        params.append(now)
        params.append(int(memory_id))
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE memories SET {', '.join(updates)} WHERE id = ?",
                params,
            )
            self._conn.commit()
            if cur.rowcount == 0:
                return None
        return self.get_memory(memory_id)

    def get_memory(self, memory_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT id, category, content, pinned, created_at, updated_at FROM memories WHERE id = ?",
                (int(memory_id),),
            ).fetchone()
            return self._row_to_dict(row) if row is not None else None

    def delete_memory(self, memory_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM memories WHERE id = ?", (int(memory_id),))
            self._conn.commit()
            return cur.rowcount > 0

    def clear_memories(self) -> int:
        """Delete all companion memory entries and return the number of rows removed."""
        with self._lock:
            cur = self._conn.execute("DELETE FROM memories")
            self._conn.commit()
            return int(cur.rowcount or 0)

    def export_memories_payload(self) -> dict[str, Any]:
        """Export all saved memories as a portable versioned JSON backup structure."""
        items = self.list_memories(limit=500)
        return {
            "schema": "agy-voice-pilot.memories.v1",
            "exported_at": _utc_now_iso(),
            "count": len(items),
            "memories": items,
        }

    def select_relevant_memories(
        self,
        query_text: str = "",
        max_chars: int = 600,
        max_items: int = 5,
    ) -> list[dict[str, Any]]:
        """Select pinned memories plus top relevant memories within the strict character budget."""
        all_items = self.list_memories(limit=200)
        if not all_items:
            return []

        q_tokens = {t.lower() for t in _TOKEN_RE.findall(query_text or "")}
        pinned = [m for m in all_items if m["pinned"]]
        others = [m for m in all_items if not m["pinned"]]

        def _score(item: dict[str, Any]) -> tuple[int, str]:
            if not q_tokens:
                return (0, item["updated_at"])
            m_tokens = {t.lower() for t in _TOKEN_RE.findall(item["content"])}
            overlap = len(q_tokens & m_tokens)
            return (overlap, item["updated_at"])

        others.sort(key=_score, reverse=True)
        ordered = pinned + others[: max(0, int(max_items))]

        selected: list[dict[str, Any]] = []
        used_chars = 0
        budget = max(80, int(max_chars))
        for item in ordered:
            line = f"- [{item['category']}] {item['content']}"
            projected = used_chars + len(line) + (1 if selected else 0)
            if projected > budget:
                if not selected:
                    # Keep truncated single pinned item inside budget
                    selected.append(dict(item, content=item["content"][: max(20, budget - 24)]))
                break
            selected.append(item)
            used_chars = projected
        return selected

    def format_memory_context(self, query_text: str = "", max_chars: int = 600) -> str:
        """Render a compact read-only memory block guaranteed <= max_chars."""
        header = "User Companion Memory:\n"
        budget = max(40, int(max_chars) - len(header))
        items = self.select_relevant_memories(query_text=query_text, max_chars=budget)
        if not items:
            return ""
        lines = [f"- [{m['category']}] {m['content']}" for m in items]
        rendered = header + "\n".join(lines)
        return rendered[: int(max_chars)]
