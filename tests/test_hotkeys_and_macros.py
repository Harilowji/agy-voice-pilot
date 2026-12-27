"""Offline unit tests for HotkeyMatcher, SingleInstanceGuard, setup_logging, and VoiceMacroRouter."""

from __future__ import annotations

import logging
import types
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from agy_voice_pilot.config import VoiceMacrosConfig, load_config
from agy_voice_pilot.hotkeys import HotkeyMatcher, parse_hotkey_spec
from agy_voice_pilot.instance_guard import ERROR_ALREADY_EXISTS, SingleInstanceGuard
from agy_voice_pilot.main import VoicePilotApp, setup_logging
from agy_voice_pilot.voice_macros import VoiceMacroRouter


def _key(name: str | None = None, char: str | None = None, vk: int | None = None) -> Any:
    return types.SimpleNamespace(name=name, char=char, vk=vk)


def test_parse_hotkey_spec_variants_and_validation() -> None:
    assert parse_hotkey_spec("ctrl+alt+r") == (frozenset({"ctrl", "alt"}), "r")
    assert parse_hotkey_spec("CTRL + Shift + V") == (frozenset({"ctrl", "shift"}), "v")
    assert parse_hotkey_spec("f9") == (frozenset(), "f9")
    assert parse_hotkey_spec("f12") == (frozenset(), "f12")
    assert parse_hotkey_spec("win+shift+k") == (frozenset({"win", "shift"}), "k")

    with pytest.raises(ValueError):
        parse_hotkey_spec("")
    with pytest.raises(ValueError):
        parse_hotkey_spec("ctrl+")
    with pytest.raises(ValueError):
        parse_hotkey_spec("a+b")


def test_hotkey_matcher_custom_combo_debounce_and_anti_stuck_modifiers() -> None:
    now = [10.0]
    down_vks: set[int] = set()

    matcher = HotkeyMatcher(
        bindings={
            "emergency_stop": "f12",
            "push_to_talk": "f9",
            "read_clipboard": "ctrl+shift+v",
        },
        default_debounce_sec=0.35,
        is_vk_down_fn=lambda vk: vk in down_vks,
        clock_fn=lambda: now[0],
    )

    # Custom combo ctrl+shift+v fires when OS confirms modifiers down
    down_vks.update({0x11, 0x10})
    assert matcher.on_press(_key(name="ctrl_l")) is None
    assert matcher.on_press(_key(name="shift_l")) is None
    # Simulate Windows KeyCode where ctrl+v produces control char '\x16' and vk=0x56
    assert matcher.on_press(_key(char="\x16", vk=0x56)) == "read_clipboard"

    # Debounce blocks rapid repeat within 0.35s
    now[0] = 10.10
    assert matcher.on_press(_key(char="v", vk=0x56)) is None

    # After cooldown expires -> fires again
    now[0] = 10.40
    assert matcher.on_press(_key(char="v", vk=0x56)) == "read_clipboard"

    # Anti-stuck modifier test: drop on_release for ctrl & shift, OS reports keys UP
    down_vks.clear()
    now[0] = 11.00
    assert matcher.on_press(_key(char="v", vk=0x56)) is None
    assert matcher.pressed_modifiers == frozenset()

    # Emergency stop debounce test
    assert matcher.on_press(_key(name="f12")) == "emergency_stop"
    now[0] = 11.20
    assert matcher.on_press(_key(name="f12")) is None
    now[0] = 11.40
    assert matcher.on_press(_key(name="f12")) == "emergency_stop"

    # Push-to-talk press and release
    assert matcher.on_press(_key(name="f9")) == "push_to_talk"
    assert matcher.on_release(_key(name="f9")) == "push_to_talk"


def test_single_instance_guard_acquire_conflict_and_release() -> None:
    closed_handles: list[int] = []

    # 1. Normal acquire & release
    guard_ok = SingleInstanceGuard(
        name=r"Local\TestGuard",
        create_mutex_fn=lambda _sa, _own, _name: 12345,
        get_last_error_fn=lambda: 0,
        close_handle_fn=lambda h: closed_handles.append(h),
    )
    assert guard_ok.acquire() is True
    assert guard_ok.acquired is True
    guard_ok.release()
    assert guard_ok.acquired is False
    assert closed_handles == [12345]

    # 2. ERROR_ALREADY_EXISTS (183) closes duplicate handle and returns False
    closed_handles.clear()
    guard_dup = SingleInstanceGuard(
        name=r"Local\TestGuard",
        create_mutex_fn=lambda _sa, _own, _name: 99999,
        get_last_error_fn=lambda: ERROR_ALREADY_EXISTS,
        close_handle_fn=lambda h: closed_handles.append(h),
    )
    assert guard_dup.acquire() is False
    assert guard_dup.acquired is False
    assert closed_handles == [99999]


def test_setup_logging_creates_rotating_file_without_duplicates(tmp_path: Path) -> None:
    root_logger = setup_logging(tmp_path, verbose=True)
    setup_logging(tmp_path, verbose=False)

    file_handlers = [
        h for h in root_logger.handlers if getattr(h, "_agy_handler_kind", None) == "rotating_file"
    ]
    console_handlers = [
        h for h in root_logger.handlers if getattr(h, "_agy_handler_kind", None) == "console"
    ]
    assert len(file_handlers) == 1
    assert len(console_handlers) == 1

    logging.getLogger("agy_voice_pilot.test").info("Phase 3 rotating log verification")
    for h in file_handlers:
        h.flush()

    log_file = tmp_path / "agy-voice-pilot.log"
    assert log_file.is_file()
    content = log_file.read_text(encoding="utf-8")
    assert "Phase 3 rotating log verification" in content

    # Clean up file handler so tmp_path unlocks cleanly on Windows
    for h in file_handlers:
        root_logger.removeHandler(h)
        h.close()


def test_voice_macro_router_control_intents_prompt_expansion_and_path_traversal(
    tmp_path: Path,
) -> None:
    prompt_dir = tmp_path / "prompts"
    prompt_dir.mkdir()
    (prompt_dir / "review.md").write_text("Review diff carefully and list risks.", encoding="utf-8")

    # Put a secret file outside tmp_path base_dir (simulate sibling dir)
    base_dir = tmp_path / "workspace"
    base_dir.mkdir()
    (base_dir / "local_prompt.txt").write_text("Run ruff and pytest.", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("TOP SECRET", encoding="utf-8")

    router = VoiceMacroRouter(
        VoiceMacrosConfig(
            enabled=True,
            prompts={
                "review diff": "Inspect git diff for bugs.",
                "local check": "file:local_prompt.txt",
                "escape test": "file:../secret.txt",
                "deep escape": "file:../../secret.txt",
            },
        ),
        base_dir=base_dir,
    )

    # Built-in VI/EN short control intents
    assert router.match("Im lặng!") is not None
    assert router.match("Im lặng!").action == "mute_tts"  # type: ignore[union-attr]
    assert router.match("ngưng đọc").action == "mute_tts"  # type: ignore[union-attr]
    assert router.match("be quiet").action == "mute_tts"  # type: ignore[union-attr]
    assert router.match("mute tts").action == "mute_tts"  # type: ignore[union-attr]
    assert router.match("đọc clipboard").action == "read_clipboard"  # type: ignore[union-attr]
    assert router.match("đọc lại").action == "read_clipboard"  # type: ignore[union-attr]
    assert router.match("read clipboard").action == "read_clipboard"  # type: ignore[union-attr]
    assert router.match("chế độ an toàn").action == "set_mode_safe"  # type: ignore[union-attr]
    assert router.match("safe mode").action == "set_mode_safe"  # type: ignore[union-attr]
    assert router.match("safe paste").action == "set_mode_safe"  # type: ignore[union-attr]
    assert router.match("bật auto send").action == "set_mode_auto"  # type: ignore[union-attr]
    assert router.match("auto send").action == "set_mode_auto"  # type: ignore[union-attr]
    assert router.match("tự động gửi").action == "set_mode_auto"  # type: ignore[union-attr]

    # Long technical sentences containing intent keywords MUST NOT false-trigger
    assert router.match("sửa hàm safe mode giúp tôi") is None
    assert router.match("hãy sửa hàm safe mode trong dispatcher ngay nhé") is None
    assert router.match("viết unit test cho nút auto send trên thanh hud") is None

    # Inline prompt macro
    inline = router.match("Review Diff!")
    assert inline is not None
    assert inline.action == "expand_prompt"
    assert inline.payload == "Inspect git diff for bugs."

    # Valid relative file: macro
    file_match = router.match("local check")
    assert file_match is not None
    assert file_match.action == "expand_prompt"
    assert file_match.payload == "Run ruff and pytest."

    # Path traversal file:../../secret.txt MUST be rejected
    assert router.match("escape test") is None
    assert router.match("deep escape") is None


def test_app_pipeline_orders_estop_then_macro_bypassing_llm(repo_root: Path) -> None:
    cfg = load_config(
        project_root=repo_root,
        local_path=repo_root / "nonexistent_local.json",
        env={},
        create_dirs=False,
    )
    cfg.post_process.enabled = True
    cfg.voice_macros.prompts["quick check"] = "Expanded macro prompt"

    app = VoicePilotApp(cfg, use_hud=False)
    dispatched: list[str] = []
    llm_called = False

    def _fail_if_llm_called(_text: str, language: str = "vi") -> Any:
        nonlocal llm_called
        del language
        llm_called = True
        raise AssertionError("LLM must be bypassed for matched voice macros")

    app.post_processor.process = _fail_if_llm_called  # type: ignore[method-assign]
    app.dispatcher.dispatch = lambda text: (
        dispatched.append(text) or types.SimpleNamespace(status="PASTED")
    )  # type: ignore[method-assign]

    # 1. Control intent switches mode without invoking LLM or dispatcher
    app.stt.transcribe = lambda _audio: "bật auto send"  # type: ignore[method-assign]
    app._process_recorded_audio(np.zeros(1600, dtype=np.float32))
    assert app.dispatcher.mode == "AUTO_SEND"
    assert dispatched == []
    assert llm_called is False

    # 2. Expand prompt macro dispatches expanded text directly without LLM
    app.stt.transcribe = lambda _audio: "quick check"  # type: ignore[method-assign]
    app._process_recorded_audio(np.zeros(1600, dtype=np.float32))
    assert dispatched == ["Expanded macro prompt"]
    assert llm_called is False
