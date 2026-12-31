"""Offline v2 core test suite: config compat, STT/TTS filters, Antigravity CLI, headless Pill UI."""

from __future__ import annotations

import base64
import io
import json
import os
import sys
import threading
import time
import urllib.error
from pathlib import Path
from typing import Any

import pytest

from agy_voice_pilot.antigravity_client import (
    AntigravityClient,
    AntigravityCliInfo,
    LocalLLMClient,
    build_cli_command,
    format_prompt,
    resolve_backend_prompt,
)
from agy_voice_pilot.config import load_config
from agy_voice_pilot.local_commands import (
    VK_MEDIA_NEXT_TRACK,
    VK_MEDIA_PLAY_PAUSE,
    VK_MEDIA_PREV_TRACK,
    VK_VOLUME_DOWN,
    VK_VOLUME_MUTE,
    VK_VOLUME_UP,
    LocalCommandRouter,
    is_excluded_from_local,
    parse_hotkey_combo,
)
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

        # Compact 4-element bar: /computer-use + Local toggle + prompt input + waveform voice
        bar_layout = pill.pill_bar.layout()
        assert bar_layout is not None
        assert bar_layout.count() == 4
        assert bar_layout.itemAt(0).widget() is pill.cu_button
        assert bar_layout.itemAt(1).widget() is pill.local_button
        assert bar_layout.itemAt(2).widget() is pill.prompt_input
        assert bar_layout.itemAt(3).widget() is pill.wave_button

        # Compact response card & chip tray hidden initially; /computer-use & Local OFF by default
        assert pill.response_card.isVisible() is False
        assert pill.chip_tray.isVisible() is False
        assert pill.computer_use_enabled is False
        assert pill.is_local_backend is False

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


def test_config_v21_local_backend_fields_and_env(tmp_path: Path) -> None:
    """v2.1 local LM Studio config keys load from JSON and AGY_VOICE_* env vars."""
    local_cfg = tmp_path / "config.local.json"
    local_cfg.write_text(
        json.dumps(
            {
                "default_backend": "local",
                "local_api_base": "http://127.0.0.1:1234/v1/",
                "local_model": "qwen/qwen3-14b",
            }
        ),
        encoding="utf-8",
    )
    cfg = load_config(
        project_root=tmp_path,
        example_path=tmp_path / "missing.json",
        local_path=local_cfg,
        env={},
        create_dirs=False,
    )
    assert cfg.default_backend == "local"
    assert cfg.local_api_base == "http://127.0.0.1:1234/v1"
    assert cfg.local_model == "qwen/qwen3-14b"

    cfg_env = load_config(
        project_root=tmp_path,
        example_path=tmp_path / "missing.json",
        local_path=local_cfg,
        env={
            "AGY_VOICE_DEFAULT_BACKEND": "antigravity",
            "AGY_VOICE_LOCAL_API_BASE": "http://127.0.0.1:9999/v1/",
            "AGY_VOICE_LOCAL_MODEL": "qwen-vl",
        },
        create_dirs=False,
    )
    assert cfg_env.default_backend == "antigravity"
    assert cfg_env.local_api_base == "http://127.0.0.1:9999/v1"
    assert cfg_env.local_model == "qwen-vl"


def test_local_command_router_matches_and_exclusions(tmp_path: Path) -> None:
    """LocalCommandRouter executes VN/EN folders, media, scroll, hotkeys, screenshot, apps <25ms."""
    (tmp_path / "Downloads").mkdir()
    (tmp_path / "Documents").mkdir()
    (tmp_path / "Pictures").mkdir()
    (tmp_path / "VALORANT.lnk").write_bytes(b"")

    opened_folders: list[Path] = []
    vk_calls: list[tuple[int, int]] = []
    scroll_calls: list[tuple[str, int]] = []
    hotkey_calls: list[list[int]] = []
    screenshot_dirs: list[Path] = []
    launched_apps: list[str] = []
    before_hits: list[int] = []

    def _fake_screenshot(save_dir: Path) -> Path:
        screenshot_dirs.append(save_dir)
        save_dir.mkdir(parents=True, exist_ok=True)
        out = save_dir / "screenshot_test.png"
        out.write_bytes(b"\x89PNG\r\n\x1a\n")
        return out

    router = LocalCommandRouter(
        launcher=FastAppLauncher(search_dirs=[tmp_path], launch_fn=launched_apps.append),
        home_dir=tmp_path,
        open_folder_fn=opened_folders.append,
        send_vk_fn=lambda vk, count: vk_calls.append((vk, count)),
        scroll_fn=lambda direction, ticks: scroll_calls.append((direction, ticks)),
        hotkey_fn=hotkey_calls.append,
        screenshot_fn=_fake_screenshot,
    )

    # Quick folders (EN + VN)
    r_dl = router.try_execute("open downloads")
    r_doc = router.try_execute("mở documents")
    r_pic = router.try_execute("mở thư mục pictures")
    assert r_dl is not None and r_dl.kind == "folder" and r_dl.elapsed_ms < 25.0
    assert r_doc is not None and r_doc.kind == "folder"
    assert r_pic is not None and r_pic.kind == "folder"
    assert opened_folders == [tmp_path / "Downloads", tmp_path / "Documents", tmp_path / "Pictures"]

    # Volume & media controls (EN + VN)
    for cmd in [
        "volume up",
        "tăng âm lượng 3",
        "giảm âm lượng",
        "mute",
        "tắt tiếng",
        "play/pause",
        "next track",
        "prev track",
    ]:
        res = router.try_execute(cmd)
        assert res is not None and res.kind in {"volume", "media"}
    assert vk_calls == [
        (VK_VOLUME_UP, 2),
        (VK_VOLUME_UP, 3),
        (VK_VOLUME_DOWN, 2),
        (VK_VOLUME_MUTE, 1),
        (VK_VOLUME_MUTE, 1),
        (VK_MEDIA_PLAY_PAUSE, 1),
        (VK_MEDIA_NEXT_TRACK, 1),
        (VK_MEDIA_PREV_TRACK, 1),
    ]

    # Scroll & hotkeys invoke before_input hook so underlying window receives input
    r_sc1 = router.try_execute("scroll down 5", before_input=lambda: before_hits.append(1))
    r_sc2 = router.try_execute("cuộn lên 2", before_input=lambda: before_hits.append(2))
    assert r_sc1 is not None and r_sc1.kind == "scroll" and r_sc1.keep_hidden_after is True
    assert r_sc2 is not None and r_sc2.kind == "scroll"
    assert scroll_calls == [("down", 5), ("up", 2)]

    for hk_cmd in ["press ctrl+c", "bấm alt+tab", "bấm win+d", "press enter"]:
        res = router.try_execute(hk_cmd, before_input=lambda: before_hits.append(3))
        assert res is not None and res.kind == "hotkey"
    assert len(hotkey_calls) == 4
    assert hotkey_calls[0] == [0x11, 0x43]
    assert hotkey_calls[3] == [0x0D]

    # Unsafe combos are blocked and not executed
    assert parse_hotkey_combo("alt+f4") is None
    assert parse_hotkey_combo("ctrl+alt+delete") is None
    assert router.try_execute("press alt+f4") is None
    assert router.try_execute("press ctrl+alt+delete") is None

    # Screenshot (EN + VN)
    r_ss1 = router.try_execute("screenshot", before_input=lambda: before_hits.append(4))
    r_ss2 = router.try_execute("chụp màn hình")
    assert (
        r_ss1 is not None and r_ss1.kind == "screenshot" and "screenshot_test.png" in r_ss1.message
    )
    assert r_ss1.keep_hidden_after is False
    assert r_ss2 is not None and r_ss2.kind == "screenshot"
    assert screenshot_dirs == [
        tmp_path / "Pictures" / "Screenshots",
        tmp_path / "Pictures" / "Screenshots",
    ]
    assert len(before_hits) == 7

    # Delegated FastAppLauncher
    r_app = router.try_execute("bật valorant")
    assert (
        r_app is not None and r_app.kind == "app" and r_app.message.startswith("Opened VALORANT (")
    )
    assert launched_apps and launched_apps[0].endswith("VALORANT.lnk")

    # Strict exclusion guard: multi-step, questions, coding, and slash prefixes fall through to AI
    for excluded in [
        "open downloads rồi mở chrome",
        "scroll down and then click",
        "volume up?",
        "chụp màn hình là gì",
        "how to press ctrl+c",
        "/local open notepad",
        "/agy open downloads",
        "/cu open downloads",
    ]:
        assert is_excluded_from_local(excluded) is True
        assert router.try_execute(excluded) is None


def test_local_llm_client_vision_payload_streaming_and_cancel(tmp_path: Path) -> None:
    """LocalLLMClient auto-detects model, encodes base64 vision payload, streams SSE & cancels."""
    assert resolve_backend_prompt("/local hello", default_backend="antigravity") == (
        "local",
        "hello",
    )
    assert resolve_backend_prompt("/agy fix bug", default_backend="local") == (
        "antigravity",
        "fix bug",
    )
    assert resolve_backend_prompt("/cu click ok", default_backend="local") == (
        "antigravity",
        "/cu click ok",
    )
    assert resolve_backend_prompt("plain text", default_backend="local") == ("local", "plain text")

    # Vision payload with base64 image_url data URI
    png_bytes = b"\x89PNG\r\n\x1a\nfake-png-data"
    img_path = tmp_path / "snap.png"
    img_path.write_bytes(png_bytes)
    payload = LocalLLMClient.build_payload("describe this", "qwen-vl", attachments=[img_path])
    assert payload["model"] == "qwen-vl"
    assert payload["stream"] is True
    content_parts = payload["messages"][0]["content"]
    assert isinstance(content_parts, list) and len(content_parts) == 2
    assert content_parts[0] == {"type": "text", "text": "describe this"}
    expected_uri = f"data:image/png;base64,{base64.b64encode(png_bytes).decode('ascii')}"
    assert content_parts[1] == {"type": "image_url", "image_url": {"url": expected_uri}}

    # Model auto-query skips embedding models + SSE streaming + cancel()
    seen_urls: list[str] = []
    seen_bodies: list[dict[str, Any]] = []

    class _FakeHttpResp:
        def __init__(self, lines: list[bytes]) -> None:
            self._lines = lines
            self.closed = False

        def read(self) -> bytes:
            return b"".join(self._lines)

        def __iter__(self) -> Any:
            for item in self._lines:
                if self.closed:
                    break
                yield item

        def close(self) -> None:
            self.closed = True

        def __enter__(self) -> _FakeHttpResp:
            return self

        def __exit__(self, *args: Any) -> None:
            self.close()

    def _fake_urlopen(req: Any, timeout: float = 10.0) -> _FakeHttpResp:
        del timeout
        seen_urls.append(req.full_url)
        if req.full_url.endswith("/models"):
            body = json.dumps(
                {
                    "data": [
                        {"id": "text-embedding-nomic-embed-text-v1.5"},
                        {"id": "qwen/qwen3-14b"},
                    ]
                }
            ).encode("utf-8")
            return _FakeHttpResp([body])
        seen_bodies.append(json.loads(req.data.decode("utf-8")))
        return _FakeHttpResp(
            [
                b'data: {"choices":[{"delta":{"content":"Hello "}}]}\n',
                b'data: {"choices":[{"delta":{"content":"local!"}}]}\n',
                b"data: [DONE]\n",
            ]
        )

    local_client = LocalLLMClient(
        api_base="http://127.0.0.1:1234/v1",
        model="",
        urlopen_fn=_fake_urlopen,
    )
    out = "".join(local_client.stream_prompt("hi", attachments=[img_path]))
    assert out == "Hello local!"
    assert seen_urls == [
        "http://127.0.0.1:1234/v1/models",
        "http://127.0.0.1:1234/v1/chat/completions",
    ]
    assert seen_bodies[0]["model"] == "qwen/qwen3-14b"

    # Cancellation during in-flight SSE stream aborts cleanly without error
    received: list[str] = []
    for chunk in local_client.stream_prompt("hi again"):
        received.append(chunk)
        assert local_client.cancel() is True
    assert received == ["Hello "]
    assert local_client.was_cancelled is True

    # Unreachable LM Studio returns clear human-readable message
    def _offline_urlopen(_req: Any, timeout: float = 5.0) -> Any:
        del timeout
        raise urllib.error.URLError("Connection refused")

    offline_client = LocalLLMClient(
        api_base="http://127.0.0.1:1234/v1",
        model="",
        urlopen_fn=_offline_urlopen,
    )
    offline_out = "".join(offline_client.stream_prompt("hello"))
    assert "LM Studio is not running" in offline_out


def test_antigravity_client_cancel_pipe_close_no_traceback(tmp_path: Path) -> None:
    """AntigravityClient.cancel() sets was_cancelled and exits cleanly on pipe close."""

    class _AbortingStdout:
        def __init__(self) -> None:
            self._calls = 0

        def readline(self) -> str:
            self._calls += 1
            if self._calls == 1:
                return "first-line\n"
            raise OSError("pipe closed during cancel")

        def close(self) -> None:
            pass

    class _FakeProc:
        pid = 55555

        def __init__(self) -> None:
            self.stdout = _AbortingStdout()
            self.killed = False

        def poll(self) -> int | None:
            return 1 if self.killed else None

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            return 1

        def terminate(self) -> None:
            self.killed = True

        def kill(self) -> None:
            self.killed = True

    proc = _FakeProc()
    client = AntigravityClient(
        which_fn=lambda name: "C:/bin/agy.exe" if name == "agy" else None,
        popen_fn=lambda _argv, **_kw: proc,
        kill_tree_fn=lambda p: (p.kill(), [p.pid])[1],
        dry_run=False,
    )
    chunks: list[str] = []
    for chunk in client.stream_prompt("long task", workspace_dir=tmp_path):
        chunks.append(chunk)
        client.cancel()
    assert chunks == ["first-line\n"]
    assert proc.killed is True
    assert client.was_cancelled is True


def test_headless_pill_local_toggle_prefixes_and_emergency_stop(tmp_path: Path) -> None:
    """PillWindow supports Local toggle, /local & /agy prefixes, and Esc -> Stopped (X.Xs)."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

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

    gate = threading.Event()
    started = threading.Event()

    class _ControlledLocalClient(LocalLLMClient):
        def stream_prompt(
            self,
            prompt: str,
            *,
            attachments: Any = (),
            workspace_dir: Path | None = None,
            computer_use: bool = False,
            cancel_event: threading.Event | None = None,
        ) -> Any:
            del attachments, workspace_dir, computer_use
            if prompt == "hang":
                started.set()
                yield "partial..."
                gate.wait(timeout=3.0)
                if cancel_event is not None and cancel_event.is_set():
                    return
                yield "never"
                return
            yield f"[LOCAL-MOCK] {prompt}"

        def cancel(self) -> bool:
            gate.set()
            return super().cancel()

    local_client = _ControlledLocalClient(api_base="http://127.0.0.1:1234/v1", model="mock-local")
    pill = PillWindow(
        config=cfg,
        client=AntigravityClient(dry_run=True),
        local_client=local_client,
        stt=WhisperSTTEngine(cfg),
        tts=TTSEngine(cfg),
        recorder=AudioRecorder(),
        launcher=FastAppLauncher(search_dirs=[tmp_path], launch_fn=lambda _t: None),
    )
    try:
        # Local toggle syncs pill button + tray action
        pill.toggle_backend()
        assert pill.is_local_backend is True
        assert pill.local_button.isChecked() is True
        assert pill.local_action.isChecked() is True

        # With Local active, plain prompt routes to LocalLLMClient
        pill.prompt_input.setText("hello local")
        assert pill.submit_prompt() is True
        assert pill.status_label.text().startswith("Working (Local)...")
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            app.processEvents()
            if not pill._is_streaming and "[LOCAL-MOCK]" in pill.response_text.toPlainText():
                break
            time.sleep(0.02)
        assert pill.response_text.toPlainText() == "[LOCAL-MOCK] hello local"

        # /agy one-off prefix routes to Antigravity even while Local toggle is ON
        pill.prompt_input.setText("/agy check repo")
        assert pill.submit_prompt() is True
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            app.processEvents()
            if (
                not pill._is_streaming
                and "[DRY-RUN Antigravity" in pill.response_text.toPlainText()
            ):
                break
            time.sleep(0.02)
        assert "[DRY-RUN Antigravity" in pill.response_text.toPlainText()
        assert "check repo" in pill.response_text.toPlainText()

        # Switch back to Antigravity default; /local prefix routes one-off to LocalLLMClient
        pill.toggle_backend()
        assert pill.is_local_backend is False
        pill.prompt_input.setText("/local summarize offline")
        assert pill.submit_prompt() is True
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            app.processEvents()
            if not pill._is_streaming and "[LOCAL-MOCK]" in pill.response_text.toPlainText():
                break
            time.sleep(0.02)
        assert pill.response_text.toPlainText() == "[LOCAL-MOCK] summarize offline"

        # Emergency Stop via Esc while running displays "Stopped (<X.Xs>)"
        gate.clear()
        started.clear()
        pill.prompt_input.setText("/local hang")
        assert pill.submit_prompt() is True
        assert started.wait(timeout=2.0) is True
        app.processEvents()
        assert pill.stop_button.isVisibleTo(pill) is True

        pill._handle_escape()
        app.processEvents()
        status = pill.status_label.text()
        assert status.startswith("Stopped (") and status.endswith("s)")
        assert pill.stop_button.isVisibleTo(pill) is False
    finally:
        gate.set()
        pill.shutdown()
        app.processEvents()


def test_local_llm_client_non_streaming_json_fallback() -> None:
    """LocalLLMClient cleanly parses non-streaming JSON responses as fallback."""
    body = json.dumps({"choices": [{"message": {"content": "fallback ok"}}]}).encode("utf-8")

    def _json_urlopen(_req: Any, timeout: float = 10.0) -> Any:
        del timeout
        return io.BytesIO(body)

    client = LocalLLMClient(
        api_base="http://127.0.0.1:1234/v1",
        model="local-test",
        urlopen_fn=_json_urlopen,
    )
    assert "".join(client.stream_prompt("ping")) == "fallback ok"


def test_ui_inspector_bfs_dedupe_fuzzy_and_click() -> None:
    """inspect_window filters/dedupes/sorts UIA tree; fuzzy match handles VN accents; click_element works."""
    from types import SimpleNamespace

    from agy_voice_pilot.ui_inspector import (
        UIElement,
        click_element,
        find_element_by_name,
        inspect_window,
        normalize_text,
    )

    class _FakeCtrl:
        def __init__(
            self,
            ctrl_type: str,
            name: str,
            rect: tuple[int, int, int, int],
            *,
            enabled: bool = True,
            offscreen: bool = False,
            children: list[_FakeCtrl] | None = None,
        ) -> None:
            self.ControlTypeName = ctrl_type
            self.Name = name
            self.IsEnabled = enabled
            self.IsOffscreen = offscreen
            self.BoundingRectangle = SimpleNamespace(
                left=rect[0], top=rect[1], right=rect[2], bottom=rect[3]
            )
            self._children = children or []

        def GetChildren(self) -> list[_FakeCtrl]:
            return list(self._children)

    root = _FakeCtrl(
        "WindowControl",
        "App",
        (0, 0, 2560, 1440),
        children=[
            _FakeCtrl("ButtonControl", "Đăng nhập", (400, 300, 520, 340)),
            _FakeCtrl("ButtonControl", "DuplicateNear", (402, 302, 522, 342)),  # center < 12px
            _FakeCtrl("ButtonControl", "Cài đặt", (100, 80, 200, 120)),
            _FakeCtrl("EditControl", "Search", (220, 80, 420, 120)),
            _FakeCtrl("ButtonControl", "DisabledBtn", (50, 200, 150, 240), enabled=False),
            _FakeCtrl("ButtonControl", "OffscreenBtn", (50, 260, 150, 300), offscreen=True),
            _FakeCtrl("ButtonControl", "ZeroArea", (50, 320, 50, 320)),
            _FakeCtrl("ButtonControl", "OutOfBounds", (3000, 100, 3100, 140)),
            _FakeCtrl("TextControl", "NonInteractiveLabel", (10, 10, 100, 40)),
        ],
    )

    elements = inspect_window(
        12345,
        max_items=60,
        max_depth=5,
        timeout_ms=350,
        control_from_handle_fn=lambda _h: root,
        virtual_bounds=(0, 0, 2560, 1440),
    )
    assert [el.index for el in elements] == [1, 2, 3]
    assert [el.name for el in elements] == ["Cài đặt", "Search", "Đăng nhập"]
    assert elements[0].width == 100 and elements[0].height == 40
    assert elements[0].center == (150, 100)

    # Accent-insensitive Vietnamese & fuzzy matching
    assert normalize_text("Đăng nhập — Cài đặt") == "dang nhap — cai dat"
    assert find_element_by_name(elements, "cai dat") == elements[0]
    assert find_element_by_name(elements, "dang nhap") == elements[2]
    assert find_element_by_name(elements, "sear") == elements[1]
    assert find_element_by_name(elements, "serch") == elements[1]  # SequenceMatcher >= 0.6
    assert find_element_by_name(elements, "zzzzzz") is None

    # DPI-safe click helper invokes set_cursor at center + send_mouse
    moved: list[tuple[int, int]] = []
    clicks: list[tuple[str, bool]] = []
    target = UIElement(1, "Save", "ButtonControl", 100, 200, 200, 240)
    click_element(
        target,
        button="right",
        double=True,
        set_cursor_fn=lambda x, y: moved.append((x, y)),
        send_mouse_fn=lambda btn, dbl: clicks.append((btn, dbl)),
    )
    assert moved == [(150, 220)]
    assert clicks == [("right", True)]


def test_overlay_dpi_mapping_and_headless_widget() -> None:
    """overlay_ui maps 2K 150% and mixed-DPI dual-monitor coords accurately and renders offscreen."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from agy_voice_pilot.overlay_ui import (
        ScreenMapping,
        ScreenOverlay,
        physical_rect_to_logical,
        physical_to_logical,
    )
    from agy_voice_pilot.ui_inspector import UIElement

    # Monitor 1: 1920x1080 @ 100% (0..1920); Monitor 2: 2K 2560x1440 @ 150% (phys 1920..4480)
    screens = [
        ScreenMapping(0.0, 0.0, 1920.0, 1080.0, 0.0, 0.0, 1.0),
        ScreenMapping(1920.0, 0.0, 4480.0, 1440.0, 1920.0, 0.0, 1.5),
    ]
    assert physical_to_logical(960, 540, screens) == (960.0, 540.0)
    lx, ly = physical_to_logical(1920 + 300, 150, screens)
    assert lx == pytest.approx(2120.0)
    assert ly == pytest.approx(100.0)

    rx, ry, rw, rh = physical_rect_to_logical(1920 + 150, 300, 1920 + 450, 450, screens)
    assert (rx, ry, rw, rh) == pytest.approx((2020.0, 200.0, 200.0, 100.0))

    # Headless ScreenOverlay widget flags and modes
    app = QApplication.instance() or QApplication([])
    ov = ScreenOverlay()
    try:
        assert bool(ov.windowFlags() & Qt.WindowType.WindowTransparentForInput)
        assert bool(ov.windowFlags() & Qt.WindowType.FramelessWindowHint)
        assert ov.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        els = [UIElement(1, "OK", "ButtonControl", 100, 100, 180, 140)]
        ov.show_numbers(els)
        app.processEvents()
        assert ov.mode == "numbers"
        assert ov.is_active is True

        ov.show_highlight(els[0], duration_ms=4000)
        app.processEvents()
        assert ov.mode == "highlight"
        assert ov.is_active is True

        ov.clear()
        app.processEvents()
        assert ov.mode == ""
        assert ov.is_active is False
    finally:
        ov.clear()
        ov.close()
        app.processEvents()


def test_local_command_router_uia_and_pill_escape(tmp_path: Path) -> None:
    """UIA VN/EN commands route locally with 0 tokens, respect exclusions, and clear overlay on Esc."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    from PySide6.QtWidgets import QApplication

    from agy_voice_pilot.pill_ui import PillWindow
    from agy_voice_pilot.ui_inspector import UIElement

    sample_els = [
        UIElement(1, "Lưu", "ButtonControl", 10, 10, 90, 40),
        UIElement(2, "Settings", "ButtonControl", 120, 10, 220, 40),
    ]

    class _FakeOverlay:
        def __init__(self) -> None:
            self.shown_numbers: list[UIElement] = []
            self.highlighted: list[tuple[UIElement, int]] = []
            self.clears = 0
            self.is_active = False

        def show_numbers(self, els: list[UIElement]) -> None:
            self.shown_numbers = list(els)
            self.is_active = True

        def show_highlight(self, el: UIElement, duration_ms: int = 4000) -> None:
            self.highlighted.append((el, duration_ms))
            self.is_active = True

        def clear(self) -> None:
            self.clears += 1
            self.is_active = False

        def close(self) -> None:
            self.is_active = False

    fake_ov = _FakeOverlay()
    clicked_calls: list[tuple[int, str, bool]] = []

    router = LocalCommandRouter(
        launcher=FastAppLauncher(search_dirs=[tmp_path], launch_fn=lambda _t: None),
        inspect_fn=lambda _hwnd: sample_els,
        click_fn=lambda el, button="left", double=False: clicked_calls.append(
            (el.index, button, double)
        ),
        overlay=fake_ov,
        get_target_hwnd_fn=lambda: 9999,
    )

    # show numbers / hiện số / đánh số
    for cmd in ["show numbers", "hiện số", "đánh số"]:
        res = router.try_execute(cmd)
        assert res is not None and res.kind == "uia_numbers"
        assert "Showing 2 numbered controls" in res.message
    assert len(fake_ov.shown_numbers) == 2

    # click / bấm / double click / right click
    r1 = router.try_execute("bấm 2")
    r2 = router.try_execute("nhấp đúp 1")
    r3 = router.try_execute("chuột phải 2")
    assert r1 is not None and r1.message.startswith("Clicked #2 (Settings)")
    assert r2 is not None and r2.message.startswith("Double-clicked #1 (Lưu)")
    assert r3 is not None and r3.message.startswith("Right-clicked #2 (Settings)")
    assert clicked_calls == [(2, "left", False), (1, "left", True), (2, "right", False)]

    # hide numbers / ẩn số / tắt số
    for cmd in ["hide numbers", "ẩn số", "tắt số"]:
        res = router.try_execute(cmd)
        assert res is not None and res.kind == "uia_hide"
    assert fake_ov.is_active is False

    # highlight / chỉ / tìm nút without clicking
    prev_clicks = len(clicked_calls)
    r_hl1 = router.try_execute("chỉ luu")
    r_hl2 = router.try_execute("tìm nút settings")
    assert r_hl1 is not None and r_hl1.kind == "uia_highlight" and "Lưu" in r_hl1.message
    assert r_hl2 is not None and r_hl2.kind == "uia_highlight" and "Settings" in r_hl2.message
    assert len(clicked_calls) == prev_clicks
    assert len(fake_ov.highlighted) == 2 and fake_ov.highlighted[0][1] == 4000

    # Strict exclusion guard still lets multi-step / questions pass through to AI
    for excluded in ["show numbers rồi bấm 1", "highlight save?", "click 2 and then type"]:
        assert router.try_execute(excluded) is None

    # PillWindow captures target HWND before show_and_focus and clears active overlay on Esc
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
        overlay=fake_ov,  # type: ignore[arg-type]
        command_router=router,
        get_foreground_hwnd_fn=lambda: 77777,
    )
    try:
        pill.show_and_focus()
        assert pill.last_target_hwnd == 77777
        fake_ov.show_numbers(sample_els)
        assert fake_ov.is_active is True
        pill._handle_escape()
        assert fake_ov.is_active is False
    finally:
        pill.shutdown()
        app.processEvents()
