"""Offline unit tests for v0.4.0 Desktop Commander (deterministic + Start Menu + LLM intent + safety)."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from agy_voice_pilot.chat_store import ChatStore
from agy_voice_pilot.config import DesktopCommanderConfig, PostProcessConfig, load_config
from agy_voice_pilot.desktop_commander import (
    DesktopCommander,
    MonitorRect,
    capture_desktop_context,
    scan_start_menu_shortcuts,
    win32_apply_window_layout,
)
from agy_voice_pilot.dispatcher import WindowInfo
from agy_voice_pilot.main import VoicePilotApp
from agy_voice_pilot.web_server import VoiceChatbotController, create_app


class _FakeLLMResp:
    def __init__(self, content: str) -> None:
        self._body = json.dumps({"choices": [{"message": {"content": content}}]}).encode("utf-8")

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _FakeLLMResp:
        return self

    def __exit__(self, *args: Any) -> None:
        del args


def _make_commander(
    tmp_path: Path,
    llm_opener_fn: Any = None,
    get_window_fn: Any = None,
    close_window_fn: Any = None,
    countdown_sec: float = 0.0,
) -> tuple[DesktopCommander, dict[str, list[Any]]]:
    start_menu = tmp_path / "StartMenu"
    (start_menu / "Riot Games").mkdir(parents=True, exist_ok=True)
    (start_menu / "Riot Games" / "VALORANT.lnk").write_bytes(b"fake-lnk")
    (start_menu / "Spotify.lnk").write_bytes(b"fake-lnk")
    (start_menu / "Uninstall Spotify.lnk").write_bytes(b"fake-lnk")

    calls: dict[str, list[Any]] = {
        "launch": [],
        "focus": [],
        "layout": [],
        "media": [],
        "close": [],
    }

    cfg = DesktopCommanderConfig(
        enabled=True,
        use_llm_intent_parser=True,
        scan_start_menu=True,
        llm_timeout_sec=0.5,
        close_window_countdown_sec=countdown_sec,
        apps={
            "chrome": "chrome",
            "vscode": "code",
            "discord": "discord://",
        },
        links={
            "youtube": "https://youtube.com",
            "github": "https://github.com",
            "mudae": "discord://discord.com/channels/111111/222222",
        },
    )

    commander = DesktopCommander(
        config=cfg,
        post_process_config=PostProcessConfig(
            model="qwen/qwen3-14b", base_url="http://localhost:1234/v1"
        ),
        start_menu_roots=[start_menu],
        launch_fn=lambda spec: (calls["launch"].append(spec), (True, f"Opened {spec}"))[1],
        focus_fn=lambda target: (
            calls["focus"].append(target),
            WindowInfo(pid=555, process_name=f"{target}.exe", title=target.title(), hwnd=55),
        )[1],
        layout_fn=lambda layout: (calls["layout"].append(layout), (True, f"Layout {layout}"))[1],
        media_fn=lambda media: (calls["media"].append(media), (True, f"Media {media}"))[1],
        close_window_fn=close_window_fn or (lambda hwnd: (calls["close"].append(hwnd), True)[1]),
        get_window_fn=get_window_fn
        or (
            lambda: WindowInfo(
                pid=999, process_name="notepad.exe", title="Untitled - Notepad", hwnd=99
            )
        ),
        llm_opener_fn=llm_opener_fn,
    )
    return commander, calls


def test_deterministic_vi_en_commands_start_menu_and_discord_deeplink(tmp_path: Path) -> None:
    commander, calls = _make_commander(tmp_path)

    # 1. Start Menu .lnk lookup (ignores Uninstall shortcuts)
    shortcuts = scan_start_menu_shortcuts([tmp_path / "StartMenu"])
    assert "valorant" in shortcuts
    assert "spotify" in shortcuts
    assert not any("uninstall" in k for k in shortcuts)

    res_val = commander.try_execute("mở valorant cho tui")
    assert res_val is not None and res_val.handled and not res_val.used_llm
    assert calls["launch"][-1].endswith("VALORANT.lnk")

    # 2. Discord channel deep-link via "mở mudae trên discord"
    res_mudae = commander.try_execute("mở mudae trên discord")
    assert res_mudae is not None and res_mudae.handled and not res_mudae.used_llm
    assert calls["launch"][-1] == "discord://discord.com/channels/111111/222222"

    # 3. Dual monitor & snap layout
    res_mon = commander.try_execute("đẩy sang màn phụ")
    assert res_mon is not None and res_mon.handled
    assert calls["layout"][-1] == "move_other_monitor"

    res_snap = commander.try_execute("chia trái")
    assert res_snap is not None and res_snap.handled
    assert calls["layout"][-1] == "snap_left"

    res_max = commander.try_execute("maximize")
    assert res_max is not None and res_max.handled
    assert calls["layout"][-1] == "maximize"

    # 4. Media / Volume controls
    res_vol = commander.try_execute("tăng âm lượng")
    assert res_vol is not None and res_vol.handled
    assert calls["media"][-1] == "volume_up"

    res_next = commander.try_execute("qua bài")
    assert res_next is not None and res_next.handled
    assert calls["media"][-1] == "next_track"

    # 5. Focus window
    res_focus = commander.try_execute("chuyển sang chrome")
    assert res_focus is not None and res_focus.handled
    assert calls["focus"][-1] == "chrome"


def test_win32_dual_monitor_and_snap_geometry() -> None:
    monitors = [
        MonitorRect(left=0, top=0, right=1920, bottom=1040, handle=1),
        MonitorRect(left=1920, top=0, right=4480, bottom=1400, handle=2),
    ]
    moved: list[tuple[int, int, int, int, int]] = []
    win = WindowInfo(pid=777, process_name="chrome.exe", title="Chrome", hwnd=700)

    ok_left, _ = win32_apply_window_layout(
        "snap_left",
        get_window_fn=lambda: win,
        monitors_fn=lambda: monitors,
        window_monitor_fn=lambda _h: monitors[0],
        move_fn=lambda h, x, y, w, ht: (moved.append((h, x, y, w, ht)), True)[1],
    )
    assert ok_left is True
    assert moved[-1] == (700, 0, 0, 960, 1040)

    ok_other, _ = win32_apply_window_layout(
        "move_other_monitor",
        get_window_fn=lambda: win,
        monitors_fn=lambda: monitors,
        window_monitor_fn=lambda _h: monitors[0],
        move_fn=lambda h, x, y, w, ht: (moved.append((h, x, y, w, ht)), True)[1],
    )
    assert ok_other is True
    _, x, y, w, ht = moved[-1]
    assert x >= 1920 and (x + w) <= 4480 and y >= 0 and (y + ht) <= 1400


def test_local_llm_multi_action_strict_whitelist_and_fail_open(tmp_path: Path) -> None:
    llm_requests: list[dict[str, Any]] = []

    def _multi_action_opener(req: urllib.request.Request, timeout: float) -> _FakeLLMResp:
        del timeout
        llm_requests.append(json.loads(req.data.decode("utf-8")))  # type: ignore[union-attr]
        return _FakeLLMResp(
            json.dumps(
                [
                    {"action": "launch_app", "target": "valorant"},
                    {"action": "media_control", "target": "volume_mute"},
                ]
            )
        )

    commander, calls = _make_commander(tmp_path, llm_opener_fn=_multi_action_opener)
    res = commander.try_execute("mở giùm tui Valorant rồi tắt tiếng nhạc đi")
    assert res is not None and res.handled and res.used_llm is True
    assert len(res.actions) == 2
    assert calls["launch"][-1].endswith("VALORANT.lnk")
    assert calls["media"][-1] == "volume_mute"
    assert llm_requests[0]["temperature"] == 0.0

    # Strict rejection of non-whitelisted actions (e.g., run_shell / click_mouse)
    bad_commander, bad_calls = _make_commander(
        tmp_path,
        llm_opener_fn=lambda _req, _t: _FakeLLMResp(
            json.dumps([{"action": "run_shell", "target": "rm -rf /"}])
        ),
    )
    assert bad_commander.try_execute("mở valorant rồi xóa ổ cứng") is None
    assert bad_calls["launch"] == []

    # Fail-open on timeout / connection error
    timeout_commander, _ = _make_commander(
        tmp_path,
        llm_opener_fn=lambda _req, _t: (_ for _ in ()).throw(urllib.error.URLError("timeout")),
    )
    assert timeout_commander.try_execute("mở valorant rồi tắt tiếng nhạc đi") is None


def test_coding_prompts_pass_through_untouched_without_llm_call(tmp_path: Path) -> None:
    llm_called: list[bool] = []

    def _fail_if_called(req: urllib.request.Request, timeout: float) -> _FakeLLMResp:
        del req, timeout
        llm_called.append(True)
        return _FakeLLMResp('[{"action":"chat"}]')

    commander, calls = _make_commander(tmp_path, llm_opener_fn=_fail_if_called)

    assert commander.try_execute("refactor hàm dispatcher giúp tôi") is None
    assert commander.try_execute("chạy pytest và sửa lỗi test_web_server.py") is None
    assert commander.try_execute("hãy mở rộng hàm dispatcher để hỗ trợ đa màn hình") is None
    assert llm_called == []
    assert calls["launch"] == []
    assert calls["layout"] == []
    assert calls["media"] == []


def test_close_window_protection_and_esc_cancel(tmp_path: Path) -> None:
    closed_hwnds: list[int] = []

    # 1. Protected host / agy-voice-pilot windows MUST NEVER close
    protected_commander, _ = _make_commander(
        tmp_path,
        get_window_fn=lambda: WindowInfo(
            pid=222,
            process_name="msedge.exe",
            title="agy-voice-pilot — Antigravity Voice Chatbot",
            hwnd=222,
        ),
        close_window_fn=lambda hwnd: (closed_hwnds.append(hwnd), True)[1],
        countdown_sec=0.0,
    )
    res_prot = protected_commander.try_execute("đóng cửa sổ này")
    assert res_prot is not None and "Protected" in res_prot.summary
    assert closed_hwnds == []

    # 2. Normal window respects 1.5s Esc-cancellable countdown
    cancellable_commander, _ = _make_commander(
        tmp_path,
        get_window_fn=lambda: WindowInfo(
            pid=333,
            process_name="notepad.exe",
            title="Notes - Notepad",
            hwnd=333,
        ),
        close_window_fn=lambda hwnd: (closed_hwnds.append(hwnd), True)[1],
        countdown_sec=1.5,
    )

    result_box: list[Any] = []
    worker = threading.Thread(
        target=lambda: result_box.append(cancellable_commander.try_execute("đóng cửa sổ này")),
        daemon=True,
    )
    started = time.perf_counter()
    worker.start()
    time.sleep(0.08)
    assert cancellable_commander.is_countdown_active is True
    cancellable_commander.cancel_pending()
    worker.join(timeout=1.0)
    elapsed = time.perf_counter() - started

    assert elapsed < 0.5
    assert closed_hwnds == []
    assert result_box[0].cancelled is True


def test_desktop_commander_config_patch_and_slash_command_via_web_api(
    repo_root: Path,
    tmp_path: Path,
) -> None:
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

    launched: list[str] = []
    pilot.desktop_commander._launch_fn = lambda spec: (
        launched.append(spec),
        (True, f"Opened {spec}"),
    )[1]

    store = ChatStore(cfg.paths.temp_dir / "chat_history.db")
    token = "dc-web-token-001"
    controller = VoiceChatbotController(
        pilot_app=pilot,
        chat_store=store,
        config_local_path=local_cfg,
        auth_token=token,
    )
    client = TestClient(create_app(controller))
    headers = {"X-Agy-Token": token}

    with client:
        r_patch = client.patch(
            "/api/config",
            headers=headers,
            json={
                "patch": {
                    "desktop_commander": {
                        "enabled": True,
                        "apps": {"chrome": "chrome"},
                        "links": {"mudae": "discord://discord.com/channels/999/888"},
                    }
                }
            },
        )
        assert r_patch.status_code == 200
        saved = json.loads(local_cfg.read_text(encoding="utf-8"))
        assert (
            saved["desktop_commander"]["links"]["mudae"] == "discord://discord.com/channels/999/888"
        )

        sess = client.post("/api/sessions", headers=headers, json={"title": "DC Chat"}).json()[
            "session"
        ]
        r_cmd = client.post(
            f"/api/sessions/{sess['id']}/messages",
            headers=headers,
            json={"content": "/mở mudae trên discord"},
        )
        assert r_cmd.status_code == 200
        time.sleep(0.15)
        assert launched == ["discord://discord.com/channels/999/888"]

        msgs = client.get(f"/api/sessions/{sess['id']}/messages", headers=headers).json()[
            "messages"
        ]
        assert any(
            m["source"] == "desktop_commander" and "Opened mudae" in m["content"] for m in msgs
        )

    controller.shutdown()
    store.close()


def test_zero_config_lnk_discovery_and_3way_routing_with_context_snapshot(tmp_path: Path) -> None:
    start_menu = tmp_path / "StartMenu"
    desktop_dir = tmp_path / "Desktop"
    (start_menu / "Games").mkdir(parents=True)
    desktop_dir.mkdir(parents=True)
    (start_menu / "Games" / "VALORANT.lnk").write_bytes(b"lnk")
    (desktop_dir / "Discord.lnk").write_bytes(b"lnk")
    (desktop_dir / "Spotify.lnk").write_bytes(b"lnk")

    launched: list[str] = []
    visible_windows = [
        WindowInfo(
            pid=11,
            process_name="msedge.exe",
            title="agy-voice-pilot — Antigravity Voice Chatbot",
            hwnd=11,
        ),
        WindowInfo(pid=22, process_name="Discord.exe", title="#general - Discord", hwnd=22),
        WindowInfo(pid=33, process_name="chrome.exe", title="GitHub - Google Chrome", hwnd=33),
    ]

    # Zero manual apps/links config!
    cfg = DesktopCommanderConfig(
        enabled=True,
        use_llm_intent_parser=False,
        scan_start_menu=True,
        apps={},
        links={},
    )
    commander = DesktopCommander(
        config=cfg,
        start_menu_roots=[start_menu],
        desktop_roots=[desktop_dir],
        which_fn=lambda exe: r"C:\Windows\notepad.exe" if exe == "notepad" else None,
        enum_windows_fn=lambda: visible_windows,
        get_window_fn=lambda: visible_windows[1],
        launch_fn=lambda spec: (launched.append(spec), (True, f"Opened {spec}"))[1],
    )

    # 1. Instant launch -> Fast Path (zero manual config)
    r_fast = commander.route("mở valorant")
    assert r_fast.route == "fast_path"
    assert r_fast.fast_result is not None and r_fast.fast_result.handled
    assert launched[-1].endswith("VALORANT.lnk")

    r_desktop = commander.route("mở discord")
    assert r_desktop.route == "fast_path"
    assert launched[-1].endswith("Discord.lnk")

    # 2. Multi-step GUI request -> Autonomous GUI Handoff with Live Desktop Context Snapshot
    r_gui = commander.route("vào discord mở kênh general đọc tin nhắn mới nhất")
    assert r_gui.route == "gui_handoff"
    assert r_gui.desktop_context is not None
    titles = [w["title"] for w in r_gui.desktop_context["visible_windows"]]
    assert "#general - Discord" in titles
    assert not any("agy-voice-pilot" in t.lower() for t in titles)
    assert "windows-mcp" in r_gui.handoff_prompt
    assert "#general - Discord" in r_gui.handoff_prompt
    assert "vào discord mở kênh general đọc tin nhắn mới nhất" in r_gui.handoff_prompt

    # Also verify "mở spotify bật nhạc" routes to GUI handoff rather than truncating into launch_app
    r_spotify_gui = commander.route("mở spotify bật nhạc")
    assert r_spotify_gui.route == "gui_handoff"

    # 3. Coding prompt -> Normal Antigravity chat untouched
    r_chat = commander.route("refactor hàm dispatcher")
    assert r_chat.route == "chat"

    # Standalone capture_desktop_context excludes agy-voice-pilot
    snap = capture_desktop_context(
        enum_windows_fn=lambda: visible_windows,
        get_window_fn=lambda: visible_windows[0],
    )
    assert snap["foreground"] is None
    assert len(snap["visible_windows"]) == 2


def test_mcp_status_toggle_auth_and_gui_handoff_mcp_warning(
    repo_root: Path,
    tmp_path: Path,
) -> None:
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
    pilot.desktop_commander._enum_windows_fn = lambda: [
        WindowInfo(pid=22, process_name="Discord.exe", title="#general - Discord", hwnd=22)
    ]

    mcp_state = {"enabled": False}
    mcp_calls: list[list[str]] = []

    def _fake_mcp_runner(args: list[str]) -> tuple[int, str, str]:
        mcp_calls.append(list(args))
        if "-Enable" in args:
            mcp_state["enabled"] = True
            return (
                0,
                "STATUS: ENABLED\nCONFIG: C:\\mock\\mcp_config.json\nBACKUP: C:\\mock\\bak\n",
                "",
            )
        if "-Disable" in args:
            mcp_state["enabled"] = False
            return 0, "STATUS: DISABLED\nREMOVED: True\nCONFIG: C:\\mock\\mcp_config.json\n", ""
        status_str = "ENABLED" if mcp_state["enabled"] else "DISABLED"
        return 0, f"{status_str}\nCONFIG: C:\\mock\\mcp_config.json\n", ""

    dispatched_prompts: list[str] = []
    pilot.dispatcher.dispatch = lambda text: (  # type: ignore[method-assign]
        dispatched_prompts.append(text),
        type("Res", (), {"status": "PASTED", "reason": "OK"})(),
    )[1]

    store = ChatStore(cfg.paths.temp_dir / "chat_history.db")
    token = "mcp-toggle-token-999"
    controller = VoiceChatbotController(
        pilot_app=pilot,
        chat_store=store,
        config_local_path=local_cfg,
        auth_token=token,
        mcp_runner_fn=_fake_mcp_runner,
    )
    client = TestClient(create_app(controller))
    headers = {"X-Agy-Token": token}

    with client:
        # 1. Auth enforcement (401 without token)
        assert client.get("/api/mcp/status").status_code == 401
        assert client.post("/api/mcp/toggle").status_code == 401

        # 2. Authenticated status & toggle flow
        r_status = client.get("/api/mcp/status", headers=headers)
        assert r_status.status_code == 200
        assert r_status.json()["enabled"] is False
        assert r_status.json()["status"] == "DISABLED"

        # 3. GUI handoff while MCP is OFF emits structured mcp_required WS event
        sess = client.post("/api/sessions", headers=headers, json={"title": "GUI Test"}).json()[
            "session"
        ]
        with client.websocket_connect(f"/ws?token={token}") as ws:
            assert ws.receive_json()["type"] == "state"

            r_gui = client.post(
                f"/api/sessions/{sess['id']}/messages",
                headers=headers,
                json={"content": "vào discord mở kênh general đọc tin nhắn mới nhất"},
            )
            assert r_gui.status_code == 200

            mcp_req_event: dict[str, Any] | None = None
            deadline = time.monotonic() + 2.5
            while time.monotonic() < deadline:
                ev = ws.receive_json()
                if ev.get("type") == "mcp_required":
                    mcp_req_event = ev
                    break
            assert mcp_req_event is not None
            assert "windows-mcp" in mcp_req_event["handoff_prompt"]
            assert dispatched_prompts == []

            # 4. 1-Click Enable MCP & Retry enables MCP and dispatches the handoff prompt
            ws.send_json(
                {
                    "action": "enable_mcp_and_retry",
                    "session_id": sess["id"],
                    "content": mcp_req_event["original_text"],
                    "handoff_prompt": mcp_req_event["handoff_prompt"],
                }
            )
            deadline = time.monotonic() + 2.5
            saw_mcp_on = False
            while time.monotonic() < deadline and not saw_mcp_on:
                ev = ws.receive_json()
                if ev.get("type") == "mcp_state" and ev.get("enabled") is True:
                    saw_mcp_on = True
            assert saw_mcp_on is True
            time.sleep(0.15)
            assert len(dispatched_prompts) == 1
            assert "windows-mcp" in dispatched_prompts[0]

        # 5. Toggle OFF via REST endpoint
        r_off = client.post("/api/mcp/toggle", headers=headers, json={"enable": False})
        assert r_off.status_code == 200
        assert r_off.json()["enabled"] is False
        assert r_off.json()["status"] == "DISABLED"

    controller.shutdown()
    store.close()
