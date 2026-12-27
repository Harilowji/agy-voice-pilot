"""Offline unit tests for SQLite WAL ChatStore (CRUD, search, persistence, Markdown export)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from agy_voice_pilot.chat_store import ChatStore


def test_chat_store_wal_crud_search_persistence_and_markdown_export(tmp_path: Path) -> None:
    db_path = tmp_path / "chat_history.db"
    store = ChatStore(db_path)

    # Confirm WAL journal mode active
    with sqlite3.connect(str(db_path)) as conn:
        mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        assert str(mode).lower() == "wal"

    # Create sessions
    s1 = store.create_session(title="New Chat", mode="lm_studio")
    s2 = store.create_session(title="Antigravity Automation", mode="antigravity")
    assert s1["mode"] == "lm_studio"
    assert s2["mode"] == "antigravity"

    # First user message auto-titles "New Chat"
    m1 = store.add_message(
        session_id=s1["id"],
        role="user",
        content="Chạy pytest cho module dispatcher",
        raw_transcript="chạy pai tét cho module dispatcher",
        source="voice",
    )
    m2 = store.add_message(
        session_id=s1["id"],
        role="assistant",
        content="Đã chạy xong:\n```bash\nuv run pytest -q\n```",
        source="lm_studio:qwen3-14b",
        elapsed_ms=420.5,
    )
    assert m1["id"] < m2["id"]

    updated_s1 = store.get_session(s1["id"])
    assert updated_s1 is not None
    assert updated_s1["title"] == "Chạy pytest cho module dispatcher"
    assert updated_s1["message_count"] == 2

    # Rename & mode switch
    renamed = store.rename_session(s1["id"], "Pytest Debugging")
    assert renamed is not None and renamed["title"] == "Pytest Debugging"
    switched = store.update_session_mode(s1["id"], "antigravity")
    assert switched is not None and switched["mode"] == "antigravity"

    # Search across title, content, and raw_transcript
    assert [s["id"] for s in store.list_sessions(query="Pytest")] == [s1["id"]]
    assert [s["id"] for s in store.list_sessions(query="pai tét")] == [s1["id"]]
    assert [s["id"] for s in store.list_sessions(query="Automation")] == [s2["id"]]

    # Clean Markdown export preserves raw transcript note & code blocks
    md = store.export_session_markdown(s1["id"])
    assert md is not None
    assert "# Pytest Debugging" in md
    assert "Raw Voice Transcript" in md
    assert "chạy pai tét cho module dispatcher" in md
    assert "```bash" in md

    # Close and reopen to verify WAL persistence
    store.close()
    reopened = ChatStore(db_path)
    msgs = reopened.get_messages(s1["id"])
    assert len(msgs) == 2
    assert msgs[0]["content"] == "Chạy pytest cho module dispatcher"

    # Delete cascades messages
    assert reopened.delete_session(s1["id"]) is True
    assert reopened.get_session(s1["id"]) is None
    assert reopened.get_messages(s1["id"]) == []
    reopened.close()


def test_chat_store_validation_errors(tmp_path: Path) -> None:
    store = ChatStore(tmp_path / "chat.db")
    sess = store.create_session("Demo")
    with pytest.raises(ValueError):
        store.rename_session(sess["id"], "   ")
    with pytest.raises(ValueError):
        store.update_session_mode(sess["id"], "invalid_mode")
    with pytest.raises(KeyError):
        store.add_message("nonexistent", "user", "hello")
    store.close()
