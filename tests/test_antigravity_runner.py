"""Offline unit tests for Direct Antigravity CLI runner, window auto-focus, Whisper sync & macros."""

from __future__ import annotations

import json
import queue
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agy_voice_pilot.antigravity_runner import (
    AntigravityCliRunner,
    build_cli_command,
    detect_antigravity_cli,
)
from agy_voice_pilot.chat_store import ChatStore
from agy_voice_pilot.config import load_config
from agy_voice_pilot.dispatcher import DispatchResult, WindowInfo, focus_target_window
from agy_voice_pilot.emergency_stop import EmergencyStopController
from agy_voice_pilot.main import VoicePilotApp
from agy_voice_pilot.web_server import VoiceChatbotController, create_app


class _FakePipe:
    def __init__(self, chunks: list[str], gate: threading.Event | None = None) -> None:
        self._q: queue.Queue[str] = queue.Queue()
        for c in chunks:
            self._q.put(c)
        self._gate = gate
        self._closed = False

    def readline(self) -> str:
        if self._closed:
            return ""
        try:
            item = self._q.get_nowait()
        except queue.Empty:
            if self._gate is not None:
                self._gate.wait(timeout=2.0)
            return ""
        return item

    def close(self) -> None:
        self._closed = True
        if self._gate is not None:
            self._gate.set()


class _FakePopenProc:
    def __init__(self, pid: int, chunks: list[str], gate: threading.Event | None = None) -> None:
        self.pid = pid
        self.stdout = _FakePipe(chunks, gate=gate)
        self.terminated = False
        self.killed = False
        self._gate = gate

    def terminate(self) -> None:
        self.terminated = True
        self.stdout.close()

    def kill(self) -> None:
        self.killed = True
        self.stdout.close()

    def wait(self, timeout: float | None = None) -> int:
        del timeout
        if self._gate is not None:
            self._gate.wait(timeout=0.5)
        return 0


def _build_antigravity_stack(
    repo_root: Path,
    tmp_path: Path,
    runner: AntigravityCliRunner | None = None,
    focus_window_fn: Any = None,
) -> tuple[TestClient, VoiceChatbotController, ChatStore, Path, str]:
    local_cfg = tmp_path / "config.local.json"
    local_cfg.write_text(
        json.dumps(
            {
                "paths": {
                    "whisper_model_dir": str(tmp_path / "models"),
                    "temp_dir": str(tmp_path / "temp"),
                }
            }
        ),
        encoding="utf-8",
    )
    cfg = load_config(
        project_root=repo_root,
        example_path=repo_root / "config.example.json",
        local_path=local_cfg,
        env={},
        create_dirs=True,
    )
    cfg.tts.enabled = True
    cfg.emergency_stop.beep_on_stop = False

    pilot = VoicePilotApp(cfg, use_hud=False)
    spoken: list[str] = []
    pilot.tts.speak = lambda text, voice=None, blocking=False: spoken.append(text) or True  # type: ignore[method-assign]
    pilot.tts.stop_immediately = lambda: None  # type: ignore[method-assign]
    pilot._spoken_log = spoken  # type: ignore[attr-defined]

    store = ChatStore(cfg.paths.temp_dir / "chat_history.db")
    token = "agy-runner-token-456"
    controller = VoiceChatbotController(
        pilot_app=pilot,
        chat_store=store,
        config_local_path=local_cfg,
        auth_token=token,
        antigravity_runner=runner,
        focus_window_fn=focus_window_fn,
    )
    app = create_app(controller)
    return TestClient(app), controller, store, local_cfg, token


def test_detect_and_build_cli_command(tmp_path: Path) -> None:
    info = detect_antigravity_cli(
        which_fn=lambda name: r"C:\bin\agy.exe" if name == "agy" else None
    )
    assert info is not None
    assert info.name == "agy"
    assert info.supports_print is True

    cmd = build_cli_command(info, prompt="Fix bug", workspace_dir=tmp_path)
    assert cmd == [
        str(Path(r"C:\bin\agy.exe")),
        "-p",
        "Fix bug",
        "--output-format",
        "text",
        "--add-dir",
        str(tmp_path),
    ]

    gemini_info = detect_antigravity_cli(
        which_fn=lambda name: r"C:\bin\gemini.cmd" if name == "gemini" else None
    )
    assert gemini_info is not None
    assert gemini_info.name == "gemini"
    assert build_cli_command(gemini_info, prompt="Hello") == [
        str(Path(r"C:\bin\gemini.cmd")),
        "-p",
        "Hello",
    ]

    assert detect_antigravity_cli(which_fn=lambda _name: None) is None


def test_antigravity_cli_streaming_and_progressive_tts(repo_root: Path, tmp_path: Path) -> None:
    captured_cmds: list[list[str]] = []
    captured_cwds: list[str | None] = []

    def _fake_popen(cmd: list[str], **kwargs: Any) -> _FakePopenProc:
        captured_cmds.append(cmd)
        captured_cwds.append(kwargs.get("cwd"))
        return _FakePopenProc(
            pid=4242,
            chunks=[
                "Đã kiểm tra dự án xong. ",
                "Tất cả test đều xanh!\n",
            ],
        )

    runner = AntigravityCliRunner(
        which_fn=lambda name: r"C:\tools\agy.exe" if name == "agy" else None,
        popen_fn=_fake_popen,
        kill_tree_fn=lambda proc: [proc.pid],
    )
    client, controller, store, local_cfg, token = _build_antigravity_stack(
        repo_root, tmp_path, runner=runner
    )
    headers = {"X-Agy-Token": token}

    with client:
        # Default engine & initial session must be Antigravity
        st = client.get("/api/state", headers=headers).json()
        assert st["engine"] == "antigravity"
        assert st["antigravity_mode"] == "cli"
        assert st["antigravity_cli_available"] is True
        assert st["antigravity_cli_name"] == "agy"

        # Update workspace_dir in config.local.json via PATCH /api/config
        workspace = tmp_path / "my_workspace"
        workspace.mkdir()
        r_patch = client.patch(
            "/api/config",
            headers=headers,
            json={"patch": {"ui": {"workspace_dir": str(workspace)}}},
        )
        assert r_patch.status_code == 200
        assert json.loads(local_cfg.read_text(encoding="utf-8"))["ui"]["workspace_dir"] == str(
            workspace
        )

        sess = client.post(
            "/api/sessions",
            headers=headers,
            json={"title": "Direct Agy"},
        ).json()["session"]
        assert sess["mode"] == "antigravity"

        with client.websocket_connect(f"/ws?token={token}") as ws:
            assert ws.receive_json()["type"] == "state"
            r_send = client.post(
                f"/api/sessions/{sess['id']}/messages",
                headers=headers,
                json={"content": "Chạy kiểm tra nhanh"},
            )
            assert r_send.status_code == 200

            events: list[dict[str, Any]] = []
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                ev = ws.receive_json()
                events.append(ev)
                if ev.get("type") == "chat_stream_done":
                    break

        event_types = [e["type"] for e in events]
        assert "chat_stream_start" in event_types
        assert "chat_stream_delta" in event_types
        assert "chat_stream_done" in event_types

        assert captured_cwds == [str(workspace.resolve())]
        assert "--add-dir" in captured_cmds[0]

        msgs = client.get(f"/api/sessions/{sess['id']}/messages", headers=headers).json()[
            "messages"
        ]
        assert len(msgs) == 2
        assert msgs[1]["role"] == "assistant"
        assert msgs[1]["source"] == "antigravity_cli:agy"
        assert "Tất cả test đều xanh!" in msgs[1]["content"]

        time.sleep(0.15)
        spoken_log: list[str] = controller.pilot._spoken_log  # type: ignore[attr-defined]
        assert any("kiểm tra dự án" in s for s in spoken_log)

    controller.shutdown()
    store.close()


def test_estop_kills_active_antigravity_cli_subprocess_immediately(
    repo_root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = threading.Event()
    started = threading.Event()
    killed_pids: list[int] = []
    proc_holder: list[_FakePopenProc] = []

    def _fake_popen(cmd: list[str], **kwargs: Any) -> _FakePopenProc:
        del cmd, kwargs
        proc = _FakePopenProc(pid=9876, chunks=["Starting long run...\n"], gate=gate)
        proc_holder.append(proc)
        started.set()
        return proc

    def _fake_kill_tree(proc: _FakePopenProc) -> list[int]:
        proc.terminate()
        killed_pids.append(proc.pid)
        return [proc.pid]

    runner = AntigravityCliRunner(
        which_fn=lambda name: r"C:\tools\agy.exe" if name == "agy" else None,
        popen_fn=_fake_popen,
        kill_tree_fn=_fake_kill_tree,
    )

    cfg = load_config(
        project_root=repo_root, local_path=tmp_path / "missing.json", env={}, create_dirs=False
    )
    cfg.emergency_stop.beep_on_stop = False
    cfg.emergency_stop.send_ctrl_c_on_stop = False

    monkeypatch.setattr(
        "agy_voice_pilot.emergency_stop.terminate_windows_mcp_processes",
        lambda *args, **kwargs: [],
    )
    estop = EmergencyStopController(
        config=cfg.emergency_stop,
        on_cancel_dispatch=runner.kill_active,
    )

    streamed: list[str] = []
    worker = threading.Thread(
        target=lambda: streamed.extend(runner.stream_prompt("Long task", workspace_dir=tmp_path)),
        daemon=True,
    )
    worker.start()
    assert started.wait(timeout=1.5)
    time.sleep(0.05)

    res = estop.trigger(source="f12")
    worker.join(timeout=1.5)

    assert res.source == "f12"
    assert killed_pids == [9876]
    assert proc_holder[0].terminated is True
    assert runner.active_pid is None
    assert streamed == ["Starting long run...\n"]


def test_focus_target_window_excludes_voice_pilot_and_prioritizes_antigravity() -> None:
    activated: list[int] = []
    windows = [
        WindowInfo(
            pid=1001,
            process_name="msedge.exe",
            title="agy-voice-pilot — Antigravity Voice Chatbot",
            hwnd=101,
        ),
        WindowInfo(
            pid=1002,
            process_name="chrome.exe",
            title="agy-voice-pilot - Google Chrome",
            hwnd=102,
        ),
        WindowInfo(
            pid=1003,
            process_name="Code.exe",
            title="agy-voice-pilot - Visual Studio Code",
            hwnd=103,
        ),
        WindowInfo(
            pid=1004,
            process_name="Antigravity.exe",
            title="agy-voice-pilot - Antigravity",
            hwnd=104,
        ),
    ]

    picked = focus_target_window(
        enum_windows_fn=lambda: windows,
        activate_hwnd_fn=lambda hwnd: activated.append(hwnd) or True,
    )
    assert picked is not None
    assert picked.hwnd == 104
    assert picked.process_name == "Antigravity.exe"
    assert activated == [104]

    # When only browser voice-pilot windows exist, never focus them
    activated.clear()
    only_browser = windows[:2]
    picked_none = focus_target_window(
        enum_windows_fn=lambda: only_browser,
        activate_hwnd_fn=lambda hwnd: activated.append(hwnd) or True,
    )
    assert picked_none is None
    assert activated == []


def test_window_bridge_focuses_target_and_whisper_pill_and_macro_filtering(
    repo_root: Path,
    tmp_path: Path,
) -> None:
    focused_calls: list[str] = []
    dispatched: list[str] = []

    def _fake_focus() -> WindowInfo:
        focused_calls.append("focused")
        return WindowInfo(pid=2000, process_name="Antigravity.exe", title="Antigravity", hwnd=200)

    client, controller, store, _local_cfg, token = _build_antigravity_stack(
        repo_root,
        tmp_path,
        runner=None,
        focus_window_fn=_fake_focus,
    )
    headers = {"X-Agy-Token": token}
    controller.pilot.dispatcher.dispatch = lambda text: (  # type: ignore[method-assign]
        dispatched.append(text),
        DispatchResult(
            status="PASTED",
            reason="ALLOWED:Antigravity",
            window=WindowInfo(pid=2000, process_name="Antigravity.exe", title="Antigravity"),
        ),
    )[1]

    with client:
        # 1. Whisper pill starts standby/unloaded, then updates live via WS stt_state broadcast
        initial_state = client.get("/api/state", headers=headers).json()
        assert initial_state["stt_loaded"] is False
        assert initial_state["stt_device"] == "unloaded"

        with client.websocket_connect(f"/ws?token={token}") as ws:
            snap = ws.receive_json()
            assert snap["type"] == "state"
            assert snap["stt_loaded"] is False

            controller.pilot.stt.active_device = "cuda"
            controller.pilot.stt.active_compute_type = "float16"
            controller.on_pilot_stt_loaded("cuda", "float16")

            ev = ws.receive_json()
            assert ev["type"] == "stt_state"
            assert ev["stt_device"] == "cuda"
            assert ev["stt_compute_type"] == "float16"
            assert ev["stt_loaded"] is True

        loaded_state = client.get("/api/state", headers=headers).json()
        assert loaded_state["stt_loaded"] is True
        assert loaded_state["stt_device"] == "cuda"
        assert loaded_state["stt_compute_type"] == "float16"

        # 2. Prompt macros exclude *_rules*.md system files and strip .md extensions
        prompts = client.get("/api/prompts", headers=headers).json()["items"]
        labels = [p["label"] for p in prompts]
        assert not any("rules" in lbl.lower() for lbl in labels)
        assert not any(lbl.lower().endswith(".md") for lbl in labels)

        # 3. Window Bridge mode auto-focuses Antigravity window before dispatch
        sess = client.post("/api/sessions", headers=headers, json={"title": "Bridge Focus"}).json()[
            "session"
        ]
        r_send = client.post(
            f"/api/sessions/{sess['id']}/messages",
            headers=headers,
            json={"content": "Run tests", "engine": "antigravity"},
        )
        assert r_send.status_code == 200
        time.sleep(0.18)
        assert focused_calls == ["focused"]
        assert dispatched == ["Run tests"]

    controller.shutdown()
    store.close()
