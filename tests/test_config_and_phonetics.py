"""CI-safe unit tests for config layering, phonetic normalization, and reply watcher."""

from __future__ import annotations

import json
import time
from pathlib import Path

from agy_voice_pilot.config import load_config
from agy_voice_pilot.tts_engine import PhoneticNormalizer, ReplyFileWatcher


def test_config_merges_example_local_and_env(repo_root: Path, tmp_path: Path) -> None:
    local_override = tmp_path / "config.local.json"
    local_override.write_text(
        json.dumps(
            {
                "whisper_model_dir": str(tmp_path / "models"),
                "temp_dir": str(tmp_path / "temp"),
                "tts": {"voice_vi": "vi-VN-NamMinhNeural"},
            }
        ),
        encoding="utf-8",
    )

    cfg = load_config(
        project_root=repo_root,
        example_path=repo_root / "config.example.json",
        local_path=local_override,
        env={"AGY_VOICE_DISPATCH_MODE": "AUTO_SEND", "AGY_VOICE_LANGUAGE": "vi"},
        create_dirs=True,
    )

    assert cfg.paths.whisper_model_dir == (tmp_path / "models")
    assert cfg.paths.temp_dir == (tmp_path / "temp")
    assert cfg.paths.whisper_model_dir.is_dir()
    assert cfg.paths.temp_dir.is_dir()
    assert cfg.paths.reply_file_path == (tmp_path / "temp" / "reply.txt")
    assert cfg.tts.voice_vi == "vi-VN-NamMinhNeural"
    assert cfg.active_voice == "vi-VN-NamMinhNeural"
    assert cfg.dispatcher.default_mode == "AUTO_SEND"


def test_config_example_has_portable_defaults(repo_root: Path) -> None:
    cfg = load_config(
        project_root=repo_root,
        example_path=repo_root / "config.example.json",
        local_path=repo_root / "nonexistent_local.json",
        env={},
        create_dirs=False,
    )
    assert cfg.paths.whisper_model_dir == (repo_root / ".runtime" / "models").resolve()
    assert cfg.paths.temp_dir == (repo_root / ".runtime" / "temp").resolve()
    assert cfg.dispatcher.default_mode == "SAFE_PASTE"
    assert cfg.emergency_stop.mouse_corner_failsafe is True
    assert cfg.emergency_stop.voice_guard_default_enabled is False


def test_tts_phonetics_normalizer_vi_and_en() -> None:
    normalizer = PhoneticNormalizer()

    vi_out = normalizer.normalize(
        "**AI** trên `GitHub` dùng MCP và CLI với VS Code & pytest",
        language="vi",
    )
    assert "ây ai" in vi_out
    assert "gít hắp" in vi_out
    assert "em xi pi" in vi_out
    assert "xi eo ai" in vi_out
    assert "vi ét cốt" in vi_out
    assert "pai tét" in vi_out
    assert "**" not in vi_out
    assert "`" not in vi_out

    # Ensure acronyms inside unrelated words are not mangled
    safe_word = normalizer.normalize("email và MAINframe", language="vi")
    assert "email" in safe_word
    assert "MAINframe" in safe_word

    en_out = normalizer.normalize("Run CLI and MCP tests with pytest", language="en")
    assert "C L I" in en_out
    assert "M C P" in en_out
    assert "pie test" in en_out


def test_reply_file_watcher_detects_new_and_updated_content(tmp_path: Path) -> None:
    reply_path = tmp_path / "reply.txt"
    watcher = ReplyFileWatcher(reply_path=reply_path, on_new_reply=lambda _: None)

    # Prime while file does not exist yet
    watcher.prime()
    assert watcher.poll_once() is None

    # Create file -> should trigger
    reply_path.write_text("Đã hoàn tất kiểm thử.", encoding="utf-8")
    assert watcher.poll_once() == "Đã hoàn tất kiểm thử."

    # Same content -> should not re-trigger
    assert watcher.poll_once() is None

    # Update content -> should trigger again
    time.sleep(0.02)
    reply_path.write_text("Đã bật windows-mcp thành công.", encoding="utf-8")
    assert watcher.poll_once() == "Đã bật windows-mcp thành công."
