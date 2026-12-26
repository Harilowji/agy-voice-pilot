"""CI-safe unit tests for config layering, phonetic normalization, and reply watcher."""

from __future__ import annotations

import json
import time
from pathlib import Path

from agy_voice_pilot.config import load_config
from agy_voice_pilot.tts_engine import (
    PhoneticNormalizer,
    ReplyFileWatcher,
    sanitize_for_speech,
    split_speech_chunks,
)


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


def test_sanitize_for_speech_vi_and_en() -> None:
    raw_vi = (
        "Mình đã sửa lỗi xong.\n"
        "Traceback (most recent call last):\n"
        '  File "app.py", line 10, in main\n'
        "    run()\n"
        "ValueError: invalid token\n\n"
        "```python\nprint('hello')\n```\n\n"
        "```bash\npytest -q\n```\n"
        "Xem thêm tại https://github.com/example/repo để kiểm tra."
    )
    sanitized_vi = sanitize_for_speech(raw_vi, language="vi")
    assert "Traceback" not in sanitized_vi
    assert "ValueError" not in sanitized_vi
    assert "print('hello')" not in sanitized_vi
    assert "pytest -q" not in sanitized_vi
    assert sanitized_vi.count("đã có đoạn mã trên màn hình") == 1
    assert "https://" not in sanitized_vi
    assert "đường dẫn" in sanitized_vi
    assert "Mình đã sửa lỗi xong." in sanitized_vi

    raw_en = (
        "Build finished.\n"
        "```ts\nconst x = 1;\n```\n"
        "```\necho done\n```\n"
        "Open https://example.com/docs."
    )
    sanitized_en = sanitize_for_speech(raw_en, language="en")
    assert sanitized_en.count("code block shown on screen") == 1
    assert "https://" not in sanitized_en
    assert "link." in sanitized_en


def test_split_speech_chunks_fast_first_chunk_clause_splitting_and_no_dropped_text() -> None:
    text = (
        "Chào bạn. Đây là câu mở đầu vừa đủ dài để thử nghiệm tốc độ phát âm thanh đầu tiên "
        "trong hệ thống trợ lý giọng nói hai chiều.\n"
        "Còn đây là một câu cực kỳ dài có nhiều mệnh đề, mệnh đề thứ nhất giải thích kiến trúc "
        "producer và consumer, mệnh đề thứ hai đảm bảo cắt âm thanh dưới hai mươi mili giây: "
        "mệnh đề thứ ba kiểm tra không rớt bất kỳ từ nào trong toàn bộ đoạn văn bản này; "
        "mệnh đề cuối cùng kết thúc gọn gàng.\n"
        "Xong."
    )
    chunks = split_speech_chunks(text, first_chunk_max=120, max_chars=220, min_merge_chars=35)
    assert len(chunks) >= 2
    assert len(chunks[0]) <= 120
    assert all(len(c) <= 220 for c in chunks[1:])

    original_words = text.split()
    chunk_words = " ".join(chunks).split()
    assert chunk_words == original_words
