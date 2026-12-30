"""Offline v2 core test suite: config compat, STT/TTS filters, Antigravity CLI, headless Pill UI."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from agy_voice_pilot.antigravity_client import (
    AntigravityClient,
    AntigravityCliInfo,
    build_cli_command,
    format_prompt,
)
from agy_voice_pilot.config import load_config
from agy_voice_pilot.main import _parse_win32_hotkey, ensure_pythonw_safe_stdio
from agy_voice_pilot.quick_launch import FastAppLauncher
from agy_voice_pilot.stt_tts import (
    AudioRecorder,
    TTSEngine,
    WhisperSTTEngine,
    filter_whisper_hallucination,
    sanitize_for_speech,
    split_speech_chunks,
)


def test_config_backward_compat_with_v1_local_json(tmp_path: Path) -> None:
    """v1 config.local.json with nested paths/ui/hotkeys and removed sections loads cleanly."""
    v1_local = tmp_path / "config.local.json"
    v1_local.write_text(
        json.dumps(
            {
                "language": "vi",
                "paths": {
                    "whisper_model_dir": str(tmp_path / "models_d"),
                    "temp_dir": str(tmp_path / "temp_d"),
                    "uv_cache_dir": str(tmp_path / "uv_cache_d"),
                    "reply_file": "reply.txt",
                },
                "ui": {
                    "workspace_dir": str(tmp_path / "ws"),
                    "port": 8765,
                    "auto_open_browser": True,
                },
                "hotkeys": {
                    "push_to_talk": "f8",
                    "emergency_stop": "f12",
                },
                "tts": {
                    "enabled": False,
                    "watch_reply_file": True,
                    "reply_poll_interval_sec": 0.4,
                },
                "post_process": {"enabled": True, "model": "qwen/qwen3-14b"},
                "dispatcher": {"default_mode": "SAFE_PASTE"},
                "desktop_commander": {"enabled": True},
            }
        ),
        encoding="utf-8",
    )

    cfg = load_config(
        project_root=tmp_path,
        example_path=tmp_path / "missing_example.json",
        local_path=v1_local,
        env={},
        create_dirs=False,
    )
    assert cfg.whisper_model_dir == tmp_path / "models_d"
    assert cfg.temp_dir == tmp_path / "temp_d"
    assert cfg.uv_cache_dir == tmp_path / "uv_cache_d"
    assert cfg.workspace_dir == tmp_path / "ws"
    assert cfg.toggle_hotkey == "alt+space"
    assert cfg.ptt_hotkey == "f8"
    assert cfg.default_computer_use is False
    assert cfg.tts.enabled is False


def test_config_v2_flat_and_env_overrides(tmp_path: Path) -> None:
    """v2 flat keys and AGY_VOICE_* env vars take precedence cleanly."""
    v2_local = tmp_path / "config.local.json"
    v2_local.write_text(
        json.dumps(
            {
                "workspace_dir": str(tmp_path / "repo"),
                "temp_dir": str(tmp_path / "tmp"),
                "toggle_hotkey": "ctrl+alt+space",
                "ptt_hotkey": "f10",
                "default_computer_use": False,
            }
        ),
        encoding="utf-8",
    )

    cfg = load_config(
        project_root=tmp_path,
        example_path=tmp_path / "missing.json",
        local_path=v2_local,
        env={
            "AGY_VOICE_LANGUAGE": "en",
            "AGY_VOICE_DEFAULT_COMPUTER_USE": "true",
            "AGY_VOICE_STT_DEVICE": "cpu",
        },
        create_dirs=False,
    )
    assert cfg.language == "en"
    assert cfg.active_voice == cfg.tts.voice_en
    assert cfg.workspace_dir == tmp_path / "repo"
    assert cfg.temp_dir == tmp_path / "tmp"
    assert cfg.toggle_hotkey == "ctrl+alt+space"
    assert cfg.ptt_hotkey == "f10"
    assert cfg.default_computer_use is True
    assert cfg.stt.device == "cpu"


def test_hallucination_filter_and_tts_sanitizer() -> None:
    """Hallucination filter blocks phantom captions, silent noise & loops while keeping speech."""
    assert filter_whisper_hallucination("") == ("", "empty")
    assert filter_whisper_hallucination("... !?") == ("", "punctuation_only")
    assert filter_whisper_hallucination("Cảm ơn các bạn đã xem video!") == ("", "phantom_phrase")
    assert filter_whisper_hallucination("Thank you for watching.") == ("", "phantom_phrase")
    assert filter_whisper_hallucination("Xin chào", no_speech_prob=0.90, audio_rms=0.004) == (
        "",
        "low_energy_no_speech",
    )
    assert filter_whisper_hallucination("ok ok ok ok") == ("", "repetition_loop")
    assert filter_whisper_hallucination("xin chào xin chào xin chào xin chào") == (
        "",
        "repetition_loop",
    )
    assert filter_whisper_hallucination(
        "ừ", avg_logprob=-1.5, no_speech_prob=0.75, audio_rms=0.03
    ) == ("", "low_confidence_stray")

    real_text = "Mở Chrome và kiểm tra GitHub"
    assert filter_whisper_hallucination(
        real_text, avg_logprob=-0.25, no_speech_prob=0.1, audio_rms=0.08
    ) == (real_text, None)

    raw_reply = (
        "Đã xong.\n"
        "Traceback (most recent call last):\n"
        '  File "a.py", line 1\n'
        "ValueError: boom\n"
        "```python\nprint(1)\n```\n"
        "Xem thêm tại https://example.com/docs."
    )
    sanitized = sanitize_for_speech(raw_reply, language="vi")
    assert "Traceback" not in sanitized
    assert "print(1)" not in sanitized
    assert "đã có đoạn mã trên màn hình" in sanitized
    assert "đường dẫn" in sanitized

    chunks = split_speech_chunks(
        "Câu một ngắn thôi. Câu hai dài hơn một chút để kiểm tra bộ tách câu tự nhiên cho TTS. "
        "Câu ba tiếp tục đảm bảo chia nhỏ nhanh.",
        first_chunk_max=40,
        max_chars=70,
    )
    assert len(chunks) >= 2
    assert len(chunks[0]) <= 40


def test_format_prompt_computer_use_and_attachments(tmp_path: Path) -> None:
    """format_prompt handles /computer-use auto-prefix, /cu alias, and deduplicated attachments."""
    text, cu = format_prompt("Open Notepad", computer_use=True)
    assert text == "/computer-use Open Notepad"
    assert cu is True

    text_cu, cu_flag = format_prompt("/cu click Submit", computer_use=False)
    assert text_cu == "/computer-use click Submit"
    assert cu_flag is True

    text_nodup, cu_nodup = format_prompt("/computer-use click OK", computer_use=True)
    assert text_nodup == "/computer-use click OK"
    assert cu_nodup is True

    img = tmp_path / "screen.png"
    doc = tmp_path / "notes.txt"
    text_att, _ = format_prompt(
        "Summarize these",
        computer_use=False,
        attachments=[img, doc, str(img)],
    )
    assert not text_att.startswith("/computer-use")
    assert "Attached files:" in text_att
    assert text_att.count("screen.png") == 1
    assert "notes.txt" in text_att

    att_only, att_cu = format_prompt("", computer_use=True, attachments=[img])
    assert att_only.startswith("/computer-use Inspect the attached file(s).")
    assert att_cu is True

    with pytest.raises(ValueError, match="empty"):
        format_prompt("   ", computer_use=True, attachments=())


def test_antigravity_client_streaming_and_instant_cancel(tmp_path: Path) -> None:
    """AntigravityClient builds proper CLI argv, streams stdout chunks, and kills tree on cancel."""
    cli = AntigravityCliInfo(executable=Path("C:/bin/agy.exe"), name="agy")
    cmd = build_cli_command(cli, "/computer-use hi", workspace_dir=tmp_path, computer_use=True)
    assert cmd[:4] == [str(cli.executable), "-p", "/computer-use hi", "--output-format"]
    assert "--mode" in cmd and "auto" in cmd
    assert "--add-dir" in cmd and str(tmp_path) in cmd

    captured_cmd: list[str] = []
    killed_calls: list[int] = []

    class _FakeStdout:
        def __init__(self, lines: list[str]) -> None:
            self._lines = iter(lines)
            self.closed = False

        def readline(self) -> str:
            try:
                return next(self._lines)
            except StopIteration:
                return ""

        def close(self) -> None:
            self.closed = True

    class _FakeProc:
        pid = 42424

        def __init__(self, lines: list[str]) -> None:
            self.stdout = _FakeStdout(lines)
            self._done = False

        def poll(self) -> int | None:
            return 0 if self._done else None

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            self._done = True
            return 0

        def terminate(self) -> None:
            self._done = True

        def kill(self) -> None:
            self._done = True

    def _fake_popen(argv: list[str], **kwargs: Any) -> _FakeProc:
        del kwargs
        captured_cmd.extend(argv)
        return _FakeProc(["chunk-1\n", "chunk-2\n", "chunk-3\n"])

    def _fake_kill_tree(proc: Any) -> list[int]:
        proc.kill()
        killed_calls.append(proc.pid)
        return [proc.pid]

    client = AntigravityClient(
        which_fn=lambda name: "C:/bin/agy.exe" if name == "agy" else None,
        popen_fn=_fake_popen,
        kill_tree_fn=_fake_kill_tree,
        dry_run=False,
    )
    cancel_ev = threading.Event()
    received: list[str] = []
    for chunk in client.stream_prompt(
        "click menu",
        computer_use=True,
        attachments=[tmp_path / "shot.png"],
        workspace_dir=tmp_path,
        cancel_event=cancel_ev,
    ):
        received.append(chunk)
        client.cancel()

    assert received == ["chunk-1\n"]
    assert killed_calls == [42424]
    assert captured_cmd[2].startswith("/computer-use click menu")
    assert "shot.png" in captured_cmd[2]
    assert client.active_pid is None


def test_pythonw_safe_stdio_and_hotkey_parser(monkeypatch: pytest.MonkeyPatch) -> None:
    """pythonw.exe None stdout/stderr are safely redirected and Alt+Space parses for Win32."""
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    ensure_pythonw_safe_stdio()
    assert sys.stdout is not None
    assert sys.stderr is not None
    sys.stdout.write("safe")
    sys.stderr.write("safe")

    parsed = _parse_win32_hotkey("alt+space")
    assert parsed == (0x0001, 0x20)
    assert _parse_win32_hotkey("f9") == (0x0000, 0x78)


def test_headless_pyside6_pill_smoke(tmp_path: Path) -> None:
    """Headless PySide6 PillWindow smoke test: 3-element bar, chips, image paste, dry-run stream."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QImage
    from PySide6.QtWidgets import QApplication

    from agy_voice_pilot.pill_ui import PillWindow

    app = QApplication.instance() or QApplication([])
    cfg = load_config(
        project_root=tmp_path,
        example_path=tmp_path / "none.json",
        local_path=tmp_path / "none_local.json",
        env={"AGY_VOICE_TEMP_DIR": str(tmp_path / "temp")},
        create_dirs=True,
    )
    pill = PillWindow(
        config=cfg,
        client=AntigravityClient(dry_run=True),
        stt=WhisperSTTEngine(cfg),
        tts=TTSEngine(cfg),
        recorder=AudioRecorder(),
        launcher=FastAppLauncher(search_dirs=[tmp_path], launch_fn=lambda _t: None),
    )
    try:
        # Frameless, translucent, always-on-top flags
        assert pill.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        assert bool(pill.windowFlags() & Qt.WindowType.FramelessWindowHint)
        assert bool(pill.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)

        # Strictly 3 elements on the pill bar
        bar_layout = pill.pill_bar.layout()
        assert bar_layout is not None
        assert bar_layout.count() == 3
        assert bar_layout.itemAt(0).widget() is pill.cu_button
        assert bar_layout.itemAt(1).widget() is pill.prompt_input
        assert bar_layout.itemAt(2).widget() is pill.wave_button

        # Compact response card & chip tray hidden initially; /computer-use OFF by default
        assert pill.response_card.isVisible() is False
        assert pill.chip_tray.isVisible() is False
        assert pill.computer_use_enabled is False

        # Toggle /computer-use syncs pill button & tray menu action
        pill.toggle_computer_use()
        assert pill.computer_use_enabled is True
        assert pill.cu_button.isChecked() is True
        assert pill.cu_action.isChecked() is True

        # Attachment chip add/remove + clipboard PNG image save
        sample_file = tmp_path / "demo.txt"
        sample_file.write_text("hello", encoding="utf-8")
        assert pill.add_attachment(sample_file) is True
        assert len(pill.attachments) == 1
        assert pill.chip_tray.isVisibleTo(pill) is True

        img = QImage(8, 8, QImage.Format.Format_ARGB32)
        img.fill(QColor("#38BDF8"))
        saved_png = pill._save_and_attach_image(img)
        assert saved_png is not None and saved_png.is_file()
        assert len(pill.attachments) == 2

        pill.remove_attachment(sample_file)
        assert len(pill.attachments) == 1

        # Submit prompt in dry-run mode and wait for streamed output in response card
        pill.prompt_input.setText("Summarize this screenshot")
        assert pill.submit_prompt() is True
        assert pill.response_card.isVisibleTo(pill) is True
        assert pill.attachments == []
        assert pill.status_label.text().startswith("Working (/computer-use)...")

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            app.processEvents()
            if (
                "[DRY-RUN Antigravity" in pill.response_text.toPlainText()
                and not pill._is_streaming
            ):
                break
            time.sleep(0.02)

        output = pill.response_text.toPlainText()
        assert "[DRY-RUN Antigravity (computer-use" in output
        assert "/computer-use Summarize this screenshot" in output
        assert saved_png.name in output
        assert pill.status_label.text() == "Done"

        # Fast App Launcher intercepts single-step open without invoking agy
        pill.prompt_input.setText("open notepad")
        assert pill.submit_prompt() is True
        assert pill.response_text.toPlainText().startswith("Opened Notepad (")
        assert pill.status_label.text() == "Done"
    finally:
        pill.shutdown()
        app.processEvents()


def test_fast_app_launcher_instant_and_exclusions(tmp_path: Path) -> None:
    """FastAppLauncher launches simple open/bật requests in <50ms and passes complex ones to agy."""
    (tmp_path / "VALORANT.lnk").write_bytes(b"")
    (tmp_path / "Discord.lnk").write_bytes(b"")
    (tmp_path / "Google Chrome.lnk").write_bytes(b"")

    launched: list[str] = []
    launcher = FastAppLauncher(search_dirs=[tmp_path], launch_fn=launched.append)

    for prompt, expected_name in [
        ("bật valorant", "VALORANT"),
        ("mở discord", "Discord"),
        ("mở chrome", "Google Chrome"),
        ("open notepad", "Notepad"),
    ]:
        hit = launcher.try_launch(prompt)
        assert hit is not None, f"Expected fast launch for {prompt!r}"
        name, ms = hit
        assert name == expected_name
        assert ms < 50.0

    assert len(launched) == 4
    assert launched[0].endswith("VALORANT.lnk")
    assert launched[3] == "notepad.exe"

    # Must strictly pass coding prompts, multi-step commands, and slash commands to agy
    for pass_through in [
        "viết code mở valorant",
        "mở notepad rồi gõ hello",
        "mở chrome và tìm youtube",
        "mở discord nhắn bạn tôi",
        "/cu mở notepad",
        "tạo script mở chrome",
    ]:
        assert launcher.try_launch(pass_through) is None, f"Should pass to agy: {pass_through!r}"


def test_cli_non_interactive_flags_and_timeout_message(tmp_path: Path) -> None:
    """CLI passes --dangerously-skip-permissions and formats print_timeout / non-zero exit cleanly."""
    cli = AntigravityCliInfo(executable=Path("C:/bin/agy.exe"), name="agy")
    cmd = build_cli_command(cli, "hello", workspace_dir=tmp_path, computer_use=False)
    assert "--output-format" in cmd and "text" in cmd
    assert "--mode" in cmd and "auto" in cmd
    assert "--dangerously-skip-permissions" in cmd
    assert "--print-timeout" in cmd

    class _FakeStdout:
        def __init__(self, lines: list[str]) -> None:
            self._it = iter(lines)

        def readline(self) -> str:
            return next(self._it, "")

        def close(self) -> None:
            pass

    class _FakeProc:
        pid = 111

        def __init__(self, lines: list[str], rc: int) -> None:
            self.stdout = _FakeStdout(lines)
            self._rc = rc

        def poll(self) -> int | None:
            return self._rc

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            return self._rc

    client_to = AntigravityClient(
        which_fn=lambda n: "C:/bin/agy.exe" if n == "agy" else None,
        popen_fn=lambda _a, **_kw: _FakeProc(
            ['AGY_ERROR: {"status":"DEADLINE_EXCEEDED","reason":"print_timeout"}\n'], rc=1
        ),
        dry_run=False,
    )
    out_to = "".join(client_to.stream_prompt("slow prompt"))
    assert "[Timeout]" in out_to
    assert "AGY_ERROR" not in out_to

    client_err = AntigravityClient(
        which_fn=lambda n: "C:/bin/agy.exe" if n == "agy" else None,
        popen_fn=lambda _a, **_kw: _FakeProc(["partial\n"], rc=2),
        dry_run=False,
    )
    out_err = "".join(client_err.stream_prompt("bad prompt"))
    assert "partial" in out_err
    assert "exited with code 2" in out_err
