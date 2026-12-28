"""Regression tests for P0/P1/P2 auto-upgrade fixes (security, WS, SQLite, runner, UI safety)."""

from __future__ import annotations

import asyncio
import ctypes
import json
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from agy_voice_pilot.antigravity_runner import AntigravityCliRunner, sanitize_runner_prompt
from agy_voice_pilot.chat_store import ChatStore
from agy_voice_pilot.config import load_config
from agy_voice_pilot.desktop_commander import win32_launch_target
from agy_voice_pilot.llm_client import stream_chat_completion
from agy_voice_pilot.main import VoicePilotApp
from agy_voice_pilot.memory_store import MemoryStore
from agy_voice_pilot.tray_icon import _configure_win32_apis
from agy_voice_pilot.web_server import (
    MAX_WS_CLIENTS,
    VoiceChatbotController,
    create_app,
)


def _make_stack(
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
    token = "upgrade-regression-token"
    controller = VoiceChatbotController(
        pilot_app=pilot,
        chat_store=store,
        config_local_path=local_cfg,
        auth_token=token,
        llm_opener_fn=llm_opener_fn,
        shutdown_delay_sec=0.0,
    )
    client = TestClient(create_app(controller))
    return client, controller, store, local_cfg, token


def test_security_headers_sec_fetch_site_and_host_rebinding_guards(
    repo_root: Path, tmp_path: Path
) -> None:
    client, controller, store, _cfg, token = _make_stack(repo_root, tmp_path)
    headers = {"X-Agy-Token": token}

    with client:
        r_index = client.get("/")
        assert r_index.status_code == 200
        assert r_index.headers["x-content-type-options"] == "nosniff"
        assert r_index.headers["x-frame-options"] == "DENY"
        assert r_index.headers["referrer-policy"] == "no-referrer"
        assert r_index.headers["cache-control"] == "no-store"
        assert "script-src 'self'" in r_index.headers["content-security-policy"]

        r_state = client.get("/api/state", headers=headers)
        assert r_state.status_code == 200
        assert r_state.headers["x-content-type-options"] == "nosniff"
        assert r_state.headers["cache-control"] == "no-store"

        # Cross-site Sec-Fetch-Site must be blocked even with valid token
        r_sfs = client.get(
            "/api/state",
            headers={"X-Agy-Token": token, "Sec-Fetch-Site": "cross-site"},
        )
        assert r_sfs.status_code == 403

        # DNS rebinding Host guard
        r_host = client.get(
            "/api/state",
            headers={"X-Agy-Token": token, "Host": "evil.attacker.example"},
        )
        assert r_host.status_code == 403

        # WebSocket rejects Sec-Fetch-Site: cross-site
        with pytest.raises(WebSocketDisconnect) as exc_info:
            with client.websocket_connect(
                f"/ws?token={token}",
                headers={"Sec-Fetch-Site": "cross-site"},
            ):
                pass
        assert exc_info.value.code == 4401

    controller.shutdown()
    store.close()


def test_websocket_heartbeat_oversized_guard_and_zombie_pruning(
    repo_root: Path, tmp_path: Path
) -> None:
    client, controller, store, _cfg, token = _make_stack(repo_root, tmp_path)

    with client:
        with client.websocket_connect(f"/ws?token={token}") as ws:
            first = ws.receive_json()
            assert first["type"] == "state"

            # Heartbeat ping -> pong
            ws.send_json({"action": "ping"})
            pong = ws.receive_json()
            assert pong["type"] == "pong"
            assert isinstance(pong["ts"], (int, float))

            # Malformed JSON & oversized payload are ignored without dropping connection
            ws.send_text("{not valid json")
            ws.send_text("x" * 70_000)
            ws.send_json({"action": "ping"})
            pong2 = ws.receive_json()
            assert pong2["type"] == "pong"

        # Verify zombie socket pruning in _broadcast_async without stalling healthy clients
        received: list[dict[str, Any]] = []

        class _GoodWS:
            async def send_json(self, payload: dict[str, Any]) -> None:
                received.append(payload)

            async def close(self, code: int = 1000, reason: str = "") -> None:
                del code, reason

        class _ZombieWS:
            def __init__(self) -> None:
                self.closed = False

            async def send_json(self, payload: dict[str, Any]) -> None:
                del payload
                raise RuntimeError("broken pipe")

            async def close(self, code: int = 1000, reason: str = "") -> None:
                del code, reason
                self.closed = True

        good = _GoodWS()
        zombie = _ZombieWS()
        controller._ws_clients = {good, zombie}  # type: ignore[assignment]
        asyncio.run(controller._broadcast_async({"type": "toast", "message": "ok"}))
        assert received == [{"type": "toast", "message": "ok"}]
        assert zombie.closed is True
        assert good in controller._ws_clients
        assert zombie not in controller._ws_clients
        controller._ws_clients.clear()

        # Verify MAX_WS_CLIENTS cap returns False once saturated
        controller._ws_clients = {object() for _ in range(MAX_WS_CLIENTS)}  # type: ignore[assignment]
        assert asyncio.run(controller.register_ws(object())) is False  # type: ignore[arg-type]
        controller._ws_clients.clear()

    controller.shutdown()
    store.close()


def test_sqlite_wal_busy_timeout_and_idempotent_context_manager(tmp_path: Path) -> None:
    db_path = tmp_path / "isolated.db"
    with ChatStore(db_path) as chat_store, MemoryStore(db_path) as mem_store:
        j_chat = str(chat_store._conn.execute("PRAGMA journal_mode;").fetchone()[0]).lower()
        t_chat = int(chat_store._conn.execute("PRAGMA busy_timeout;").fetchone()[0])
        j_mem = str(mem_store._conn.execute("PRAGMA journal_mode;").fetchone()[0]).lower()
        t_mem = int(mem_store._conn.execute("PRAGMA busy_timeout;").fetchone()[0])
        assert j_chat == "wal"
        assert j_mem == "wal"
        assert t_chat >= 10000
        assert t_mem >= 10000
    # Idempotent second close must not raise
    chat_store.close()
    mem_store.close()


def test_memory_export_backup_search_and_clear_all_endpoints(
    repo_root: Path, tmp_path: Path
) -> None:
    client, controller, store, _cfg, token = _make_stack(repo_root, tmp_path)
    headers = {"X-Agy-Token": token}

    with client:
        r1 = client.post(
            "/api/memories",
            headers=headers,
            json={"content": "Use ruff check before commit", "category": "workflow", "pinned": True},
        )
        r2 = client.post(
            "/api/memories",
            headers=headers,
            json={"content": "Prefer concise Vietnamese answers", "category": "preference"},
        )
        assert r1.status_code == 200 and r2.status_code == 200

        # Filter by search query and category
        r_search = client.get("/api/memories?q=ruff&category=workflow", headers=headers)
        assert r_search.status_code == 200
        assert len(r_search.json()["memories"]) == 1
        assert "ruff" in r_search.json()["memories"][0]["content"]

        # Export JSON backup
        r_exp = client.get("/api/memories/export", headers=headers)
        assert r_exp.status_code == 200
        assert r_exp.headers["cache-control"] == "no-store"
        assert "attachment" in r_exp.headers["content-disposition"]
        exported = r_exp.json()
        assert exported["schema"] == "agy-voice-pilot.memories.v1"
        assert exported["count"] == 2
        assert len(exported["memories"]) == 2

        # Clear all memories
        r_clr = client.delete("/api/memories", headers=headers)
        assert r_clr.status_code == 200
        assert r_clr.json()["cleared"] is True
        assert r_clr.json()["deleted_count"] == 2
        assert client.get("/api/memories", headers=headers).json()["memories"] == []

    controller.shutdown()
    store.close()


def test_config_reset_preserves_paths_and_restores_defaults(
    repo_root: Path, tmp_path: Path
) -> None:
    client, controller, store, local_cfg, token = _make_stack(repo_root, tmp_path)
    headers = {"X-Agy-Token": token}

    with client:
        r_patch = client.patch(
            "/api/config",
            headers=headers,
            json={
                "patch": {
                    "language": "en",
                    "dispatcher": {"default_mode": "AUTO_SEND"},
                    "call_mode": {"avatar_style": "orb"},
                }
            },
        )
        assert r_patch.status_code == 200
        assert controller.config.language == "en"
        assert controller.config.call_mode.avatar_style == "orb"

        r_reset = client.post("/api/config/reset", headers=headers)
        assert r_reset.status_code == 200
        assert r_reset.json()["reset"] is True
        assert controller.config.language == "vi"
        assert controller.pilot.dispatcher.mode == "SAFE_PASTE"
        assert controller.config.call_mode.avatar_style == "mascot"

        disk_data = json.loads(local_cfg.read_text(encoding="utf-8"))
        assert disk_data["paths"]["temp_dir"] == str(tmp_path / "temp")
        assert disk_data["paths"]["whisper_model_dir"] == str(tmp_path / "models")
        assert "call_mode" not in disk_data

    controller.shutdown()
    store.close()


def test_config_env_overrides_for_isolated_e2e(repo_root: Path, tmp_path: Path) -> None:
    cfg = load_config(
        project_root=repo_root,
        local_path=tmp_path / "missing.local.json",
        env={
            "AGY_VOICE_TEMP_DIR": str(tmp_path / "e2e_temp"),
            "AGY_VOICE_UI_PORT": "18765",
            "AGY_VOICE_LLM_BASE_URL": "http://127.0.0.1:19999/v1",
            "AGY_VOICE_AUTO_OPEN_BROWSER": "false",
        },
        create_dirs=False,
    )
    assert cfg.paths.temp_dir == (tmp_path / "e2e_temp").resolve()
    assert cfg.ui.port == 18765
    assert cfg.post_process.base_url == "http://127.0.0.1:19999/v1"
    assert cfg.ui.auto_open_browser is False


def test_runner_prompt_sanitization_dry_run_and_lingering_proc_cleanup(tmp_path: Path) -> None:
    # 1. Prompt sanitization
    assert sanitize_runner_prompt("hello\x00world") == "helloworld"
    assert len(sanitize_runner_prompt("a" * 500, max_chars=100)) == 100
    with pytest.raises(ValueError):
        sanitize_runner_prompt("   \x00   ")

    # 2. Dry-run fixture mode never invokes Popen
    popen_called = False

    def _forbid_popen(*args: Any, **kwargs: Any) -> Any:
        nonlocal popen_called
        popen_called = True
        raise AssertionError("Popen must not run in dry-run mode")

    dry_runner = AntigravityCliRunner(popen_fn=_forbid_popen, dry_run=True)
    assert dry_runner.is_dry_run is True
    assert dry_runner.is_available is True
    chunks = list(dry_runner.stream_prompt("Inspect status safely", workspace_dir=tmp_path))
    assert not popen_called
    assert any("DRY-RUN" in c and "No OS command executed" in c for c in chunks)

    # 3. Early consumer exit cleans up lingering subprocess
    killed_pids: list[int] = []

    class _FakePipe:
        def __init__(self) -> None:
            self.idx = 0

        def readline(self) -> str:
            self.idx += 1
            return f"line {self.idx}\n" if self.idx <= 5 else ""

        def close(self) -> None:
            pass

    class _LingeringProc:
        pid = 4242
        stdout = _FakePipe()

        def poll(self) -> int | None:
            return None

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            return 0

    runner = AntigravityCliRunner(
        which_fn=lambda n: r"C:\bin\agy.exe" if n == "agy" else None,
        popen_fn=lambda cmd, **kw: _LingeringProc(),
        kill_tree_fn=lambda proc: killed_pids.append(proc.pid) or [proc.pid],
        dry_run=False,
    )
    gen = runner.stream_prompt("test", workspace_dir=tmp_path)
    assert next(gen) == "line 1\n"
    gen.close()
    assert 4242 in killed_pids


def test_lm_studio_offline_status_and_fast_stream_cancel(
    repo_root: Path, tmp_path: Path
) -> None:
    def _offline_opener(req: urllib.request.Request, timeout: float) -> Any:
        del req, timeout
        raise urllib.error.URLError(ConnectionRefusedError(10061, "Connection refused"))

    client, controller, store, _cfg, token = _make_stack(
        repo_root, tmp_path, llm_opener_fn=_offline_opener
    )
    headers = {"X-Agy-Token": token}

    with client:
        r_models = client.get("/api/models", headers=headers)
        assert r_models.status_code == 200
        body = r_models.json()
        assert body["models"] == []
        assert body["lm_studio_online"] is False
        assert body["lm_studio_error"]

    controller.shutdown()
    store.close()

    # Slow stream must abort promptly when cancel_event fires
    unblock = threading.Event()
    closed = threading.Event()

    class _SlowBlockingResp:
        def __iter__(self) -> _SlowBlockingResp:
            return self

        def __next__(self) -> bytes:
            unblock.wait(timeout=10.0)
            if closed.is_set():
                raise OSError("socket closed by cancel")
            raise StopIteration

        def close(self) -> None:
            closed.set()
            unblock.set()

        def __enter__(self) -> _SlowBlockingResp:
            return self

        def __exit__(self, *args: Any) -> None:
            del args
            self.close()

    cancel = threading.Event()
    threading.Timer(0.12, cancel.set).start()
    started = time.perf_counter()
    tokens = list(
        stream_chat_completion(
            base_url="http://127.0.0.1:1234/v1",
            model="test-model",
            messages=[{"role": "user", "content": "hi"}],
            timeout_sec=30.0,
            cancel_event=cancel,
            opener_fn=lambda req, timeout: _SlowBlockingResp(),
        )
    )
    elapsed = time.perf_counter() - started
    assert tokens == []
    assert closed.is_set()
    assert elapsed < 1.5, f"Expected prompt cancel abort, took {elapsed:.2f}s"


def test_hands_free_mic_error_returns_503_and_broadcasts_notice(
    repo_root: Path, tmp_path: Path
) -> None:
    client, controller, store, _cfg, token = _make_stack(repo_root, tmp_path)
    headers = {"X-Agy-Token": token}

    def _deny_mic(enabled: bool) -> bool:
        del enabled
        raise RuntimeError("PortAudioError: microphone permission denied")

    controller.pilot.set_hands_free = _deny_mic  # type: ignore[method-assign]

    with client:
        with client.websocket_connect(f"/ws?token={token}") as ws:
            assert ws.receive_json()["type"] == "state"

            r_hf = client.post(
                "/api/call/hands-free",
                headers=headers,
                json={"enabled": True},
            )
            assert r_hf.status_code == 503
            assert "permission denied" in r_hf.json()["detail"].lower()

            notice = ws.receive_json()
            assert notice["type"] == "service_notice"
            assert notice["kind"] == "mic_error"

    controller.shutdown()
    store.close()


def test_desktop_commander_launch_target_blocks_unsafe_uris_and_unc() -> None:
    for unsafe in (
        "javascript:alert(1)",
        "vbscript:msgbox(1)",
        "file:///C:/Windows/System32/calc.exe",
        r"\\evil-server\share\payload.exe",
        "notepad\r\nmalicious",
        "chrome\x00evil",
    ):
        ok, msg = win32_launch_target(unsafe)
        assert ok is False, f"Expected unsafe target {unsafe!r} to be blocked"
        assert msg


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only WinDLL isolation check")
def test_tray_icon_private_windll_isolated_from_shared_windll() -> None:
    user32, shell32, kernel32 = _configure_win32_apis()
    assert user32 is not ctypes.windll.user32
    assert shell32 is not ctypes.windll.shell32
    assert kernel32 is not ctypes.windll.kernel32


def test_frontend_zero_raw_innerhtml_and_zero_blocking_dialogs(repo_root: Path) -> None:
    web_ui = repo_root / "src" / "agy_voice_pilot" / "web_ui"
    app_js = (web_ui / "app.js").read_text(encoding="utf-8")
    call_js = (web_ui / "call_stage.js").read_text(encoding="utf-8")

    # Zero raw innerHTML anywhere in frontend scripts
    assert ".innerHTML" not in app_js, "Found raw .innerHTML usage in app.js"
    assert ".innerHTML" not in call_js, "Found raw .innerHTML usage in call_stage.js"

    # Zero native blocking dialogs (alert / confirm / prompt)
    for forbidden in ("window.alert(", "window.confirm(", "window.prompt("):
        assert forbidden not in app_js, f"Found blocking dialog {forbidden} in app.js"
        assert forbidden not in call_js, f"Found blocking dialog {forbidden} in call_stage.js"

    # Lifecycle cleanup hooks present
    assert "destroy()" in call_js
    assert "ResizeObserver" in call_js
    assert "pagehide" in app_js
    assert "beforeunload" in app_js
