"""Regression unit tests for v1.0.1 live-integration hotfixes and safe auto-execution."""

from __future__ import annotations

import ctypes
import inspect
import io
import json
import sys
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from agy_voice_pilot import __version__
from agy_voice_pilot.config import (
    DesktopCommanderConfig,
    PostProcessConfig,
    ensure_utf8_stdio,
    load_config,
)
from agy_voice_pilot.desktop_commander import DesktopCommander
from agy_voice_pilot.emergency_stop import _get_private_user32, get_cursor_position
from agy_voice_pilot.main import _ensure_non_null_stdio, _run_desktop_chatbot_app
from agy_voice_pilot.post_processor import LocalLLMPostProcessor


def test_version_bumped_to_1_0_1() -> None:
    assert __version__ == "1.0.1"


def test_pythonw_non_null_stdio_and_uvicorn_log_config_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Redirect None stdio streams safely and ensure uvicorn.Config uses log_config=None."""
    import uvicorn
    from fastapi import FastAPI

    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    try:
        _ensure_non_null_stdio()
        assert sys.stdout is not None
        assert sys.stderr is not None
        ensure_utf8_stdio()

        # Verify uvicorn.Config with log_config=None succeeds even if stdout/stderr are None
        monkeypatch.setattr(sys, "stdout", None)
        monkeypatch.setattr(sys, "stderr", None)
        uv_cfg = uvicorn.Config(
            app=FastAPI(),
            host="127.0.0.1",
            port=0,
            log_level="warning",
            access_log=False,
            log_config=None,
        )
        uv_cfg.load()
    finally:
        # Close redirected devnull streams if created before monkeypatch restores originals
        for stream in (sys.stdout, sys.stderr):
            if stream is not None and getattr(stream, "name", "") in {"nul", "/dev/null"}:
                try:
                    stream.close()
                except Exception:
                    pass

    src = inspect.getsource(_run_desktop_chatbot_app)
    assert "log_config=None" in src


@pytest.mark.parametrize(
    "prompt",
    [
        "viết dòng PowerShell mở Notepad nhưng đừng mở thật",
        "viết dòng lệnh mở Chrome nhưng đừng chạy",
        "don't open notepad just show the command",
        "do not open calculator, explain how calc works",
    ],
)
def test_desktop_commander_anti_hijack_v101_hints(prompt: str) -> None:
    cfg = DesktopCommanderConfig(enabled=True, scan_start_menu=False, use_llm_intent_parser=True)
    dc = DesktopCommander(config=cfg, post_process_config=PostProcessConfig(enabled=True))
    res = dc.route(prompt, execute_fast=False)
    assert res.route == "chat"
    assert res.reason == "coding_or_analytical_prompt"


def test_desktop_commander_urlopen_passes_timeout_as_keyword(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ensure parse_with_local_llm passes timeout= as keyword (never positionally as data)."""
    captured: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    class _FakeResp:
        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def read(self) -> bytes:
            body = {
                "choices": [
                    {
                        "message": {
                            "content": '[{"action":"launch_app","target":"notepad"}]',
                        }
                    }
                ]
            }
            return json.dumps(body).encode("utf-8")

    def _fake_urlopen(*args: Any, **kwargs: Any) -> _FakeResp:
        captured.append((args, kwargs))
        assert len(args) == 1, f"Expected only req positionally, got {args!r}"
        assert isinstance(args[0], urllib.request.Request)
        assert "timeout" in kwargs and isinstance(kwargs["timeout"], float)
        return _FakeResp()

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)

    cfg = DesktopCommanderConfig(
        enabled=True,
        scan_start_menu=False,
        use_llm_intent_parser=True,
        llm_timeout_sec=1.25,
        apps={"notepad": "notepad"},
    )
    dc = DesktopCommander(config=cfg, post_process_config=PostProcessConfig(enabled=True))
    actions = dc.parse_with_local_llm("mở notepad rồi tăng âm lượng")
    assert captured, "urllib.request.urlopen was not called"
    assert actions is not None
    assert actions[0].action == "launch_app"
    assert actions[0].target == "notepad"


def test_desktop_commander_confirm_destructive_only_flag() -> None:
    """Non-destructive commands execute directly when confirm_destructive_only=True."""
    default_cfg = DesktopCommanderConfig(
        enabled=True, scan_start_menu=False, apps={"notepad": "notepad"}
    )
    assert default_cfg.confirm_destructive_only is True

    dc_fast = DesktopCommander(config=default_cfg)
    r_open = dc_fast.route("mở notepad cho tui", execute_fast=False)
    assert r_open.route == "fast_path"

    r_lock = dc_fast.route("khóa màn hình", execute_fast=False)
    assert r_lock.route == "confirm_required"
    assert r_lock.reason == "destructive_action"

    strict_cfg = DesktopCommanderConfig(
        enabled=True,
        scan_start_menu=False,
        confirm_destructive_only=False,
        apps={"notepad": "notepad"},
    )
    dc_strict = DesktopCommander(config=strict_cfg)
    r_strict_open = dc_strict.route("mở notepad cho tui", execute_fast=False)
    assert r_strict_open.route == "confirm_required"
    assert r_strict_open.reason == "confirm_all_actions"


def test_post_processor_default_ip_transcript_wrap_and_single_line_strip(tmp_path: Path) -> None:
    """Default base_url uses 127.0.0.1, wraps <transcript>, sets stop=['\\n\\n'], strips extras."""
    assert PostProcessConfig().base_url == "http://127.0.0.1:1234/v1"
    loaded = load_config(local_path=tmp_path / "missing.local.json", create_dirs=False)
    assert loaded.post_process.base_url == "http://127.0.0.1:1234/v1"

    raw = "ờm kiểu như giải thích pyproject.toml và pytest trong agy-voice-pilot"
    msgs = LocalLLMPostProcessor.build_messages(raw, language="vi", mode="clean")
    assert msgs[1]["role"] == "user"
    assert msgs[1]["content"] == f"<transcript>{raw}</transcript>"
    assert "<transcript>" in msgs[0]["content"]

    seen_payload: dict[str, Any] = {}

    def _fake_opener(req: urllib.request.Request, timeout: float) -> io.BytesIO:
        del timeout
        assert req.data is not None
        seen_payload.update(json.loads(req.data.decode("utf-8")))
        reply = {
            "choices": [
                {
                    "message": {
                        "content": (
                            "<transcript>Giải thích pyproject.toml và pytest trong agy-voice-pilot.</transcript>\n"
                            "Okay, pyproject.toml là file cấu hình dự án Python."
                        )
                    }
                }
            ]
        }
        return io.BytesIO(json.dumps(reply, ensure_ascii=False).encode("utf-8"))

    pp = LocalLLMPostProcessor(PostProcessConfig(enabled=True), opener_fn=_fake_opener)
    res = pp.process(raw, language="vi")
    assert seen_payload.get("stop") == ["\n\n"]
    assert res.fallback_reason is None
    assert res.changed is True
    assert res.text == "Giải thích pyproject.toml và pytest trong agy-voice-pilot."


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only WinDLL isolation check")
def test_emergency_stop_private_windll_isolated_from_shared_windll() -> None:
    """Mutating ctypes.windll.user32.GetCursorPos.argtypes must not break get_cursor_position."""

    class _OtherPoint(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

    private_dll = _get_private_user32()
    assert private_dll is not ctypes.windll.user32

    orig_argtypes = ctypes.windll.user32.GetCursorPos.argtypes
    try:
        ctypes.windll.user32.GetCursorPos.argtypes = [ctypes.POINTER(_OtherPoint)]
        x, y = get_cursor_position()
        assert isinstance(x, int) and isinstance(y, int)
    finally:
        ctypes.windll.user32.GetCursorPos.argtypes = orig_argtypes
