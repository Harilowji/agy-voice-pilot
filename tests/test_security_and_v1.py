"""Security audit & v1.0.0 feature unit tests (100% offline, no mic/GPU/network)."""

from __future__ import annotations

import json
import os
import struct
import time
import urllib.error
import urllib.request
import wave
from io import BytesIO
from pathlib import Path
from typing import Any

import numpy as np
from fastapi.testclient import TestClient

from agy_voice_pilot.antigravity_runner import (
    AntigravityCliRunner,
    build_cli_command,
    detect_antigravity_cli,
)
from agy_voice_pilot.chat_store import ChatStore
from agy_voice_pilot.config import DesktopCommanderConfig, VoiceMacrosConfig, load_config
from agy_voice_pilot.desktop_commander import DesktopCommander
from agy_voice_pilot.dispatcher import WindowInfo
from agy_voice_pilot.main import VoicePilotApp
from agy_voice_pilot.memory_store import MemoryStore
from agy_voice_pilot.screen_vision import (
    MAX_UPLOAD_IMAGE_BYTES,
    capture_screen_png,
    cleanup_old_captures,
    downscale_rgba,
    encode_image_data_url,
    encode_rgba_to_png,
    find_vision_capture_file,
)
from agy_voice_pilot.tray_icon import (
    MENU_EMERGENCY_STOP,
    MENU_OPEN_APP,
    MENU_QUIT,
    MENU_TOGGLE_CALL,
    MENU_TOGGLE_HANDS_FREE,
    MENU_TOGGLE_MCP,
    TrayCallbacks,
    WindowsTrayIcon,
)
from agy_voice_pilot.voice_macros import VoiceMacroRouter
from agy_voice_pilot.web_server import (
    AudioReplayRingBuffer,
    VoiceChatbotController,
    create_app,
)


class _FakeResponse:
    def __init__(self, lines: list[bytes]) -> None:
        self._lines = lines

    def read(self) -> bytes:
        return b"".join(self._lines)

    def __iter__(self) -> Any:
        return iter(self._lines)

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *args: Any) -> None:
        del args


def _make_sample_png(width: int = 8, height: int = 6) -> bytes:
    rgba = np.zeros((height, width, 4), dtype=np.uint8)
    rgba[..., 0] = 168
    rgba[..., 1] = 85
    rgba[..., 2] = 247
    rgba[..., 3] = 255
    return encode_rgba_to_png(rgba)


def _build_v1_stack(
    repo_root: Path,
    tmp_path: Path,
    llm_opener_fn: Any = None,
) -> tuple[TestClient, VoiceChatbotController, ChatStore, Path, str]:
    tmp_path.mkdir(parents=True, exist_ok=True)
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
    cfg.emergency_stop.beep_on_stop = False
    pilot = VoicePilotApp(cfg, use_hud=False)
    pilot.tts.speak = lambda text, voice=None, blocking=False: True  # type: ignore[method-assign]
    pilot.tts.stop_immediately = lambda: None  # type: ignore[method-assign]

    store = ChatStore(cfg.paths.temp_dir / "chat_history.db")
    token = "v1-audit-secret-token"
    controller = VoiceChatbotController(
        pilot_app=pilot,
        chat_store=store,
        config_local_path=local_cfg,
        auth_token=token,
        llm_opener_fn=llm_opener_fn,
        mcp_runner_fn=lambda args: (0, "STATUS: ENABLED\n", ""),
        shutdown_delay_sec=0.0,
    )
    client = TestClient(create_app(controller))
    return client, controller, store, local_cfg, token


def test_security_auth_and_cors_audit_across_all_sensitive_endpoints(
    repo_root: Path, tmp_path: Path
) -> None:
    client, controller, store, _local_cfg, token = _build_v1_stack(repo_root, tmp_path)
    evil_headers = {"X-Agy-Token": token, "Origin": "https://evil.example"}

    endpoints: list[tuple[str, str, dict[str, Any] | None]] = [
        ("GET", "/api/config", None),
        ("PATCH", "/api/config", {"patch": {"language": "en"}}),
        ("POST", "/api/shutdown", None),
        ("POST", "/api/mcp/toggle", {"enable": True}),
        ("POST", "/api/vision/capture", {"mode": "active_window"}),
        ("POST", "/api/vision/upload", None),
        ("GET", "/api/memories", None),
        ("POST", "/api/memories", {"content": "hello", "category": "preference"}),
        ("GET", "/api/audio/replay/turn_abcd", None),
        ("POST", "/api/avatar/idle", None),
        ("POST", "/api/workspace/profile", {"profile": "main"}),
        ("GET", "/api/desktop/apps", None),
    ]

    with client:
        for method, path, payload in endpoints:
            # Missing token -> 401
            r_unauth = (
                client.request(method, path, json=payload)
                if payload is not None
                else client.request(method, path)
            )
            assert r_unauth.status_code == 401, (
                f"{method} {path} expected 401, got {r_unauth.status_code}"
            )

            # Cross-origin even with valid token -> 403
            r_cors = (
                client.request(method, path, headers=evil_headers, json=payload)
                if payload is not None
                else client.request(method, path, headers=evil_headers)
            )
            assert r_cors.status_code == 403, (
                f"{method} {path} expected 403, got {r_cors.status_code}"
            )

    controller.shutdown()
    store.close()


def test_security_path_traversal_and_malicious_upload_rejection(
    repo_root: Path, tmp_path: Path
) -> None:
    client, controller, store, _local_cfg, token = _build_v1_stack(repo_root, tmp_path)
    headers = {"X-Agy-Token": token}

    # Direct capture ID traversal check
    for bad_id in ("../secret", "..\\secret", "C:/Windows/win.ini", "bad id!", ""):
        try:
            find_vision_capture_file(tmp_path, bad_id)
            raise AssertionError(f"Expected ValueError for bad_id={bad_id!r}")
        except ValueError:
            pass

    # Voice macro file: path traversal check
    macro_router = VoiceMacroRouter(
        VoiceMacrosConfig(enabled=True, prompts={"leak": "file:../../secret.txt"}),
        base_dir=tmp_path,
    )
    assert macro_router.match("leak") is None

    with client:
        # Vision traversal & invalid avatar state rejected
        assert client.get("/api/vision/..%2Fsecret", headers=headers).status_code in {400, 404}
        assert client.post("/api/avatar/..%2Fevil", headers=headers, content=b"x").status_code in {
            400,
            404,
        }
        assert (
            client.post("/api/avatar/invalid_state", headers=headers, content=b"x").status_code
            == 400
        )

        # Non-image magic bytes rejected with 400
        r_bad_magic = client.post(
            "/api/vision/upload",
            headers=headers,
            content=b"<html>not an image</html>",
        )
        assert r_bad_magic.status_code == 400

        # Oversized (> 8 MB) rejected with 400
        png_header = b"\x89PNG\r\n\x1a\n" + (b"\x00" * (MAX_UPLOAD_IMAGE_BYTES + 16))
        r_big = client.post("/api/vision/upload", headers=headers, content=png_header)
        assert r_big.status_code == 400

        # Valid PNG upload succeeds and serves cleanly
        sample_png = _make_sample_png(16, 12)
        r_up = client.post("/api/vision/upload", headers=headers, content=sample_png)
        assert r_up.status_code == 200
        cid = r_up.json()["capture_id"]

        r_get = client.get(f"/api/vision/{cid}", headers=headers)
        assert r_get.status_code == 200
        assert r_get.headers["content-type"].startswith("image/png")
        assert r_get.content == sample_png

    controller.shutdown()
    store.close()


def test_screen_vision_downscale_pilot_exclusion_ttl_and_multimodal_payload(
    repo_root: Path, tmp_path: Path
) -> None:
    # 1. Downscale oversized 2560x1440 frame to max_edge=1280
    big_rgba = np.zeros((1440, 2560, 4), dtype=np.uint8)
    big_rgba[..., 3] = 255
    scaled = downscale_rgba(big_rgba, max_edge=1280)
    assert scaled.shape == (720, 1280, 4)

    png_bytes = encode_rgba_to_png(scaled[:20, :40])
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    w, h = struct.unpack(">II", png_bytes[16:24])
    assert (w, h) == (40, 20)

    # 2. Capture excludes agy-voice-pilot window and captures real target app
    captures_dir = tmp_path / "captures"
    captures_dir.mkdir(parents=True, exist_ok=True)
    stale_file = captures_dir / "cap_old123.png"
    stale_file.write_bytes(png_bytes)
    old_ts = time.time() - 90_000
    os.utime(stale_file, (old_ts, old_ts))

    fake_windows = [
        WindowInfo(
            pid=1, process_name="msedge.exe", title="agy-voice-pilot — Desktop App", hwnd=11
        ),
        WindowInfo(pid=2, process_name="Code.exe", title="main.py - Visual Studio Code", hwnd=22),
    ]
    grabbed_rects: list[tuple[int, int, int, int]] = []

    def _fake_grab(left: int, top: int, width: int, height: int) -> np.ndarray:
        grabbed_rects.append((left, top, width, height))
        arr = np.full((600, 1600, 4), 200, dtype=np.uint8)
        arr[..., 3] = 255
        return arr

    captured = capture_screen_png(
        captures_dir=captures_dir,
        mode="active_window",
        max_edge=800,
        get_window_fn=lambda: fake_windows[0],
        enum_windows_fn=lambda: fake_windows,
        get_window_rect_fn=lambda hwnd: (10, 20, 800, 600) if hwnd == 22 else None,
        capture_rgba_fn=_fake_grab,
    )
    assert captured.window_title == "main.py - Visual Studio Code"
    assert captured.width == 800
    assert captured.height == 300
    assert grabbed_rects == [(10, 20, 800, 600)]
    # 24h TTL cleanup removed the stale file while preserving fresh capture
    assert not stale_file.exists()
    assert captured.path.is_file()
    assert cleanup_old_captures(captures_dir, max_age_hours=24.0) == 0

    # 3. Verify LM Studio receives OpenAI multimodal image_url payload
    sent_payloads: list[dict[str, Any]] = []

    def _fake_opener(req: urllib.request.Request, timeout: float) -> _FakeResponse:
        del timeout
        sent_payloads.append(json.loads((req.data or b"{}").decode("utf-8")))
        return _FakeResponse(
            [
                b'data: {"choices":[{"delta":{"content":"I see a purple square."}}]}\n',
                b"data: [DONE]\n",
            ]
        )

    client, controller, store, _local_cfg, token = _build_v1_stack(
        repo_root, tmp_path / "srv", llm_opener_fn=_fake_opener
    )
    headers = {"X-Agy-Token": token}
    with client:
        r_up = client.post("/api/vision/upload", headers=headers, content=_make_sample_png(10, 10))
        cid = r_up.json()["capture_id"]
        sess = client.post(
            "/api/sessions",
            headers=headers,
            json={"title": "Vision Test", "mode": "lm_studio"},
        ).json()["session"]
        client.post(
            f"/api/sessions/{sess['id']}/messages",
            headers=headers,
            json={"content": "What color is this?", "engine": "lm_studio", "image_ids": [cid]},
        )
        deadline = time.monotonic() + 3.0
        while not sent_payloads and time.monotonic() < deadline:
            time.sleep(0.05)

    assert len(sent_payloads) >= 1
    user_msg = sent_payloads[-1]["messages"][-1]
    assert user_msg["role"] == "user"
    assert isinstance(user_msg["content"], list)
    assert user_msg["content"][0]["type"] == "text"
    assert user_msg["content"][1]["type"] == "image_url"
    assert user_msg["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert encode_image_data_url(_make_sample_png(4, 4), "image/png").startswith(
        "data:image/png;base64,"
    )
    controller.shutdown()
    store.close()


def test_companion_memory_crud_cap_and_workspace_profile_glossary_invalidation(
    repo_root: Path, tmp_path: Path
) -> None:
    # 1. Direct MemoryStore pinning & strict <=600 char budget
    mem_store = MemoryStore(tmp_path / "chat_history.db")
    pinned = mem_store.add_memory(
        "Always run pytest -q before finishing", category="workflow", pinned=True
    )
    for idx in range(15):
        mem_store.add_memory(
            f"Background note number {idx}: " + ("x" * 95),
            category="project",
            pinned=False,
        )
    ctx = mem_store.format_memory_context(query_text="run pytest", max_chars=600)
    assert len(ctx) <= 600
    assert pinned["content"] in ctx
    assert mem_store.update_memory(pinned["id"], pinned=False)["pinned"] is False  # type: ignore[index]
    assert mem_store.delete_memory(pinned["id"]) is True
    mem_store.close()

    # 2. REST API CRUD + workspace profile switch invalidating WorkspaceGlossaryCache
    ws_a = tmp_path / "proj_alpha"
    ws_b = tmp_path / "proj_beta"
    (ws_a / "src").mkdir(parents=True)
    (ws_b / "src").mkdir(parents=True)
    (ws_a / "src" / "alpha_router.py").write_text("# alpha\n", encoding="utf-8")
    (ws_b / "src" / "beta_pipeline.py").write_text("# beta\n", encoding="utf-8")

    client, controller, store, _local_cfg, token = _build_v1_stack(repo_root, tmp_path / "web")
    headers = {"X-Agy-Token": token}
    with client:
        # Memory CRUD via REST
        r_create = client.post(
            "/api/memories",
            headers=headers,
            json={"content": "Use Vietnamese concisely", "category": "preference", "pinned": True},
        )
        assert r_create.status_code == 200
        mid = r_create.json()["memory"]["id"]

        r_list = client.get("/api/memories", headers=headers)
        assert any(m["id"] == mid for m in r_list.json()["memories"])

        r_patch = client.patch(
            f"/api/memories/{mid}",
            headers=headers,
            json={"content": "Use Vietnamese & English concisely", "pinned": False},
        )
        assert r_patch.status_code == 200
        assert r_patch.json()["memory"]["pinned"] is False

        r_del = client.delete(f"/api/memories/{mid}", headers=headers)
        assert r_del.status_code == 200
        assert r_del.json()["deleted"] is True

        # Configure workspace profiles and switch between Alpha & Beta
        r_cfg = client.patch(
            "/api/config",
            headers=headers,
            json={"patch": {"ui": {"workspace_profiles": {"alpha": str(ws_a), "beta": str(ws_b)}}}},
        )
        assert r_cfg.status_code == 200

        r_sw_a = client.post("/api/workspace/profile", headers=headers, json={"profile": "alpha"})
        assert r_sw_a.status_code == 200
        glossary_a = controller.pilot.stt.get_merged_glossary()
        assert "alpha_router" in glossary_a

        r_sw_b = client.post("/api/workspace/profile", headers=headers, json={"profile": "beta"})
        assert r_sw_b.status_code == 200
        glossary_b = controller.pilot.stt.get_merged_glossary()
        assert "beta_pipeline" in glossary_b
        assert "alpha_router" not in glossary_b

    controller.shutdown()
    store.close()


def test_windows_tray_icon_headless_noop_and_mocked_callbacks() -> None:
    events: list[str] = []
    tray = WindowsTrayIcon(
        callbacks=TrayCallbacks(
            on_open_app=lambda: events.append("open"),
            on_toggle_call_mode=lambda: events.append("call"),
            on_toggle_hands_free=lambda: events.append("hf"),
            on_toggle_mcp=lambda: events.append("mcp"),
            on_emergency_stop=lambda: events.append("estop"),
            on_quit=lambda: events.append("quit"),
            get_mcp_enabled=lambda: True,
            get_hands_free=lambda: False,
        ),
        headless=True,
    )
    assert tray.start() is False
    assert tray.is_running is False

    tip = tray.update_tooltip(status="LISTENING", mcp_enabled=True, update_mcp=True)
    assert tip == "AGY Voice Pilot — LISTENING | MCP: ON"
    assert len(tip) <= 127

    tray.handle_double_click()
    for cmd_id in (
        MENU_OPEN_APP,
        MENU_TOGGLE_CALL,
        MENU_TOGGLE_HANDS_FREE,
        MENU_TOGGLE_MCP,
        MENU_EMERGENCY_STOP,
        MENU_QUIT,
    ):
        assert tray.handle_menu_command(cmd_id) is True
    assert tray.handle_menu_command(9999) is False
    assert events == ["open", "open", "call", "hf", "mcp", "estop", "quit"]
    tray.stop()


def test_audio_replay_ring_buffer_eviction_cap_and_api_endpoint(
    repo_root: Path, tmp_path: Path
) -> None:
    # 1. Ring buffer keeps at most 5 items & respects RAM cap
    ring = AudioReplayRingBuffer(max_items=5, max_total_bytes=64 * 1024)
    sample = np.zeros(800, dtype=np.float32)  # ~1.6 KB WAV
    ids = [ring.store(sample, sample_rate=16000) for _ in range(7)]
    assert len(ring.list_ids()) == 5
    assert ring.get(ids[0]) is None
    assert ring.get(ids[1]) is None
    assert ring.get(ids[-1]) is not None
    assert ring.total_bytes <= 64 * 1024

    # 2. Authenticated WAV serving via /api/audio/replay/{turn_id}
    client, controller, store, _local_cfg, token = _build_v1_stack(repo_root, tmp_path)
    headers = {"X-Agy-Token": token}
    tid = controller.store_voice_audio(np.linspace(-0.3, 0.3, 1600, dtype=np.float32), 16000)
    with client:
        r_ok = client.get(f"/api/audio/replay/{tid}", headers=headers)
        assert r_ok.status_code == 200
        assert r_ok.headers["content-type"].startswith("audio/wav")
        with wave.open(BytesIO(r_ok.content), "rb") as wf:
            assert wf.getnchannels() == 1
            assert wf.getsampwidth() == 2
            assert wf.getframerate() == 16000
            assert wf.getnframes() == 1600

        assert client.get("/api/audio/replay/nonexistent_id", headers=headers).status_code == 404
        assert client.get("/api/audio/replay/..%2Fbad", headers=headers).status_code in {400, 404}

    controller.shutdown()
    store.close()


def test_screen_gestures_and_lm_studio_offline_auto_failover_to_antigravity(
    repo_root: Path, tmp_path: Path
) -> None:
    # 1. On-screen gestures route deterministically to Antigravity + windows-mcp WITHOUT Local AI
    commander = DesktopCommander(
        config=DesktopCommanderConfig(
            enabled=True,
            use_llm_intent_parser=False,
            scan_start_menu=False,
        ),
        enum_windows_fn=lambda: [
            WindowInfo(pid=20, process_name="chrome.exe", title="Docs - Chrome", hwnd=20)
        ],
        get_window_fn=lambda: WindowInfo(
            pid=20, process_name="chrome.exe", title="Docs - Chrome", hwnd=20
        ),
    )
    for gesture in (
        "cuộn xuống giúp tôi",
        "bấm vào nút lưu",
        "nhấn chuột phải vào màn hình",
        "di chuột sang góc trên bên phải",
        "scroll down",
        "double click on the folder",
    ):
        decision = commander.route(gesture, mcp_enabled=True, execute_fast=False)
        assert decision.tier == "gui_handoff", f"{gesture!r} routed to {decision.tier}"
        assert "windows-mcp" in decision.handoff_prompt
        assert "Click" in decision.handoff_prompt and "Scroll" in decision.handoff_prompt

    # Coding questions mentioning scroll/click MUST NOT be hijacked
    for coding in (
        "viết script scroll down bằng Playwright",
        "giải thích click event trong JavaScript",
    ):
        assert commander.route(coding, execute_fast=False).tier == "chat"

    # 2. build_cli_command passes --mode auto for GUI handoffs
    cli_info = detect_antigravity_cli(
        which_fn=lambda name: r"C:\bin\agy.exe" if name == "agy" else None
    )
    assert cli_info is not None
    auto_cmd = build_cli_command(
        cli_info, prompt="Scroll down", workspace_dir=tmp_path, auto_mode=True
    )
    assert "--mode" in auto_cmd and "auto" in auto_cmd
    assert "--settings" in auto_cmd
    assert "--dangerously-skip-permissions" not in auto_cmd
    settings_val = auto_cmd[auto_cmd.index("--settings") + 1]
    assert "mcp(windows-mcp)" in settings_val

    # 3. Offline LM Studio (URLError) auto-fails over directly to Antigravity CLI, preserving memory & screenshots
    cli_invocations: list[list[str]] = []

    class _FakePipe:
        def __init__(self, lines: list[str]) -> None:
            self._lines = list(lines)

        def readline(self) -> str:
            return self._lines.pop(0) if self._lines else ""

        def close(self) -> None:
            self._lines.clear()

    class _FakeProc:
        def __init__(self, reply: str) -> None:
            self.pid = 7777
            self.stdout = _FakePipe([reply])

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            return 0

        def terminate(self) -> None:
            pass

        def kill(self) -> None:
            pass

    def _fake_popen(cmd: list[str], **kwargs: Any) -> _FakeProc:
        del kwargs
        cli_invocations.append(list(cmd))
        return _FakeProc("Antigravity executed cleanly!\n")

    def _offline_lm_opener(req: urllib.request.Request, timeout: float) -> Any:
        del req, timeout
        raise urllib.error.URLError(ConnectionRefusedError(10061, "Connection refused"))

    runner = AntigravityCliRunner(
        which_fn=lambda name: r"C:\bin\agy.exe" if name == "agy" else None,
        popen_fn=_fake_popen,
        kill_tree_fn=lambda proc: [proc.pid],
    )
    client, controller, store, _local_cfg, token = _build_v1_stack(
        repo_root, tmp_path / "failover", llm_opener_fn=_offline_lm_opener
    )
    controller.antigravity_runner = runner
    controller.antigravity_mode = "cli"
    headers = {"X-Agy-Token": token}

    with client:
        # Save a pinned memory + upload a screenshot
        client.post(
            "/api/memories",
            headers=headers,
            json={"content": "Prefer concise Vietnamese", "category": "preference", "pinned": True},
        )
        cid = client.post(
            "/api/vision/upload", headers=headers, content=_make_sample_png(8, 8)
        ).json()["capture_id"]

        # Create an LM Studio session (while LM Studio is offline!)
        sess = client.post(
            "/api/sessions",
            headers=headers,
            json={"title": "Offline LM Failover", "mode": "lm_studio"},
        ).json()["session"]

        # Case A: Normal vision prompt while LM Studio offline -> auto-fails over to Antigravity CLI
        client.post(
            f"/api/sessions/{sess['id']}/messages",
            headers=headers,
            json={
                "content": "Mô tả ảnh này giúp mình",
                "engine": "lm_studio",
                "image_ids": [cid],
            },
        )
        deadline = time.monotonic() + 3.0
        while len(cli_invocations) < 1 and time.monotonic() < deadline:
            time.sleep(0.05)

        assert len(cli_invocations) == 1
        prompt_a = cli_invocations[0][2]
        assert "Prefer concise Vietnamese" in prompt_a
        assert "Attached screenshot file(s)" in prompt_a

        # Case B: On-screen gesture in an LM Studio session -> routes straight to Antigravity + windows-mcp (--mode auto)
        client.post(
            f"/api/sessions/{sess['id']}/messages",
            headers=headers,
            json={"content": "cuộn xuống giúp tôi", "engine": "lm_studio"},
        )
        deadline = time.monotonic() + 3.0
        while len(cli_invocations) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)

        assert len(cli_invocations) == 2
        cmd_b = cli_invocations[1]
        assert "--mode" in cmd_b and "auto" in cmd_b
        assert "windows-mcp" in cmd_b[2]

        # Wait briefly for DB write and confirm NO dead "LM Studio error" message was saved
        time.sleep(0.15)
        msgs = client.get(f"/api/sessions/{sess['id']}/messages", headers=headers).json()[
            "messages"
        ]
        assert not any("LM Studio error:" in m["content"] for m in msgs)
        assert any(m["source"] == "antigravity_cli:agy" for m in msgs)

    controller.shutdown()
    store.close()
