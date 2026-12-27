"""Offline FastAPI TestClient & WebSocket tests for agy-voice-pilot Desktop Chatbot App."""

from __future__ import annotations

import json
import time
import urllib.request
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from agy_voice_pilot import __version__
from agy_voice_pilot.chat_store import ChatStore
from agy_voice_pilot.config import load_config
from agy_voice_pilot.dispatcher import DispatchResult, WindowInfo
from agy_voice_pilot.emergency_stop import EmergencyStopResult
from agy_voice_pilot.llm_client import SentenceStreamBuffer
from agy_voice_pilot.main import VoicePilotApp
from agy_voice_pilot.web_server import VoiceChatbotController, create_app


class _FakeStreamResponse:
    def __init__(self, lines: list[bytes]) -> None:
        self._lines = lines

    def read(self) -> bytes:
        return b"".join(self._lines)

    def __iter__(self) -> Any:
        return iter(self._lines)

    def __enter__(self) -> _FakeStreamResponse:
        return self

    def __exit__(self, *args: Any) -> None:
        del args


def _build_test_stack(
    repo_root: Path,
    tmp_path: Path,
    llm_opener_fn: Any = None,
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
    token = "test-secret-token-123"
    controller = VoiceChatbotController(
        pilot_app=pilot,
        chat_store=store,
        config_local_path=local_cfg,
        auth_token=token,
        llm_opener_fn=llm_opener_fn,
    )
    app = create_app(controller)
    client = TestClient(app)
    return client, controller, store, local_cfg, token


def test_health_static_ui_and_auth_enforcement(repo_root: Path, tmp_path: Path) -> None:
    client, controller, store, _local_cfg, token = _build_test_stack(repo_root, tmp_path)
    with client:
        # Public health check
        r_health = client.get("/api/health")
        assert r_health.status_code == 200
        assert r_health.json()["status"] == "ok"
        assert r_health.json()["version"] == __version__

        # Desktop UI assets served cleanly
        assert client.get("/").status_code == 200
        assert client.get("/static/styles.css").status_code == 200
        assert client.get("/static/app.js").status_code == 200
        assert client.get("/static/..%2Fconfig.py").status_code in {400, 404}

        # Unauthorized REST rejected with 401
        assert client.get("/api/state").status_code == 401
        assert client.get("/api/sessions", headers={"X-Agy-Token": "wrong"}).status_code == 401
        assert client.post("/api/control/estop").status_code == 401

        # Cross-origin rejected with 403 even with valid token
        r_cors = client.get(
            "/api/state",
            headers={"X-Agy-Token": token, "Origin": "https://evil.example"},
        )
        assert r_cors.status_code == 403

        # Valid token succeeds
        r_ok = client.get("/api/state", headers={"X-Agy-Token": token})
        assert r_ok.status_code == 200
        assert r_ok.json()["version"] == __version__

        # Unauthorized WebSocket closed with 4401
        with pytest.raises(WebSocketDisconnect) as exc_info:
            with client.websocket_connect("/ws?token=invalid"):
                pass
        assert exc_info.value.code == 4401

    controller.shutdown()
    store.close()


def test_lm_studio_streaming_models_and_progressive_tts(repo_root: Path, tmp_path: Path) -> None:
    sse_lines = [
        b'data: {"choices":[{"delta":{"content":"<think>internal</think>Xin chao ban! "}}]}\n',
        b'data: {"choices":[{"delta":{"content":"He thong da san sang hoat dong. "}}]}\n',
        b'data: {"choices":[{"delta":{"content":"Chuc ban code vui."}}]}\n',
        b"data: [DONE]\n",
    ]
    models_body = json.dumps(
        {"data": [{"id": "qwen/qwen3-14b"}, {"id": "qwen/qwen4-35b-a3b"}]}
    ).encode("utf-8")

    def _fake_opener(req: urllib.request.Request, timeout: float) -> _FakeStreamResponse:
        del timeout
        if req.full_url.endswith("/models"):
            return _FakeStreamResponse([models_body])
        return _FakeStreamResponse(sse_lines)

    client, controller, store, _local_cfg, token = _build_test_stack(
        repo_root, tmp_path, llm_opener_fn=_fake_opener
    )
    headers = {"X-Agy-Token": token}

    with client:
        # 1. Dynamic model discovery
        r_models = client.get("/api/models", headers=headers)
        assert r_models.status_code == 200
        assert "qwen/qwen4-35b-a3b" in r_models.json()["models"]

        # 2. Create session & stream over WebSocket
        sess = client.post(
            "/api/sessions",
            headers=headers,
            json={"title": "Stream Test", "mode": "lm_studio"},
        ).json()["session"]

        with client.websocket_connect(f"/ws?token={token}") as ws:
            initial = ws.receive_json()
            assert initial["type"] == "state"

            r_send = client.post(
                f"/api/sessions/{sess['id']}/messages",
                headers=headers,
                json={
                    "content": "Chào trợ lý",
                    "engine": "lm_studio",
                    "model": "qwen/qwen4-35b-a3b",
                },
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

        msgs = client.get(f"/api/sessions/{sess['id']}/messages", headers=headers).json()[
            "messages"
        ]
        assert len(msgs) == 2
        assert msgs[1]["role"] == "assistant"
        assert "He thong da san sang hoat dong." in msgs[1]["content"]

        # Progressive TTS should have received sentences (without <think>)
        time.sleep(0.15)
        spoken_log: list[str] = controller.pilot._spoken_log  # type: ignore[attr-defined]
        assert spoken_log
        assert all("<think>" not in s for s in spoken_log)

        # Markdown export works via API
        r_exp = client.get(f"/api/sessions/{sess['id']}/export", headers=headers)
        assert r_exp.status_code == 200
        assert "Stream Test" in r_exp.text

    controller.shutdown()
    store.close()


def test_antigravity_bridge_estop_ws_and_safe_config_patch(repo_root: Path, tmp_path: Path) -> None:
    client, controller, store, local_cfg, token = _build_test_stack(repo_root, tmp_path)
    headers = {"X-Agy-Token": token}

    dispatched: list[str] = []

    def _fake_dispatch(text: str) -> DispatchResult:
        dispatched.append(text)
        return DispatchResult(
            status="PASTED",
            reason="ALLOWED:Antigravity",
            window=WindowInfo(pid=1, process_name="Antigravity.exe", title="Antigravity"),
        )

    controller.pilot.dispatcher.dispatch = _fake_dispatch  # type: ignore[method-assign]
    controller.pilot.emergency_stop.trigger = (  # type: ignore[method-assign]
        lambda source="manual": (
            res := EmergencyStopResult(
                source=source, killed_pids=[777], ctrl_c_sent=False, elapsed_ms=4.2
            ),
            controller.on_pilot_emergency_stop(res),
        )[0]
    )

    with client:
        sess = client.post(
            "/api/sessions",
            headers=headers,
            json={"title": "Bridge Session", "mode": "antigravity"},
        ).json()["session"]

        with client.websocket_connect(f"/ws?token={token}") as ws:
            assert ws.receive_json()["type"] == "state"

            # 1. Antigravity Bridge dispatch
            r_msg = client.post(
                f"/api/sessions/{sess['id']}/messages",
                headers=headers,
                json={"content": "Chạy ruff check", "engine": "antigravity"},
            )
            assert r_msg.status_code == 200

            # Wait briefly for bridge thread & verify reply.txt callback streams into chat
            time.sleep(0.15)
            assert dispatched == ["Chạy ruff check"]
            controller.on_antigravity_reply("Đã chạy ruff check xong, không có lỗi.")

            # 2. Trigger E-Stop via WebSocket and verify broadcast
            ws.send_json({"action": "emergency_stop"})
            seen_types: set[str] = set()
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and "emergency_stop" not in seen_types:
                ev = ws.receive_json()
                seen_types.add(str(ev.get("type")))
            assert "emergency_stop" in seen_types

        msgs = client.get(f"/api/sessions/{sess['id']}/messages", headers=headers).json()[
            "messages"
        ]
        assert any(m["role"] == "assistant" and "ruff check xong" in m["content"] for m in msgs)

        # 3. Safe config.local.json atomic update preserves paths & rejects disallowed fields
        r_bad = client.patch(
            "/api/config",
            headers=headers,
            json={"patch": {"paths": {"temp_dir": "C:\\evil"}}},
        )
        # Non-whitelisted section ignored cleanly; unknown field inside editable section rejected 400
        assert r_bad.status_code == 200
        r_invalid_field = client.patch(
            "/api/config",
            headers=headers,
            json={"patch": {"dispatcher": {"game_blocklist": []}}},
        )
        assert r_invalid_field.status_code == 400

        r_patch = client.patch(
            "/api/config",
            headers=headers,
            json={
                "patch": {
                    "dispatcher": {"default_mode": "AUTO_SEND"},
                    "post_process": {
                        "enabled": True,
                        "mode": "polish",
                        "glossary": ["FastAPI", "SQLite"],
                    },
                    "voice_macros": {"prompts": {"deploy check": "Run ruff and pytest"}},
                }
            },
        )
        assert r_patch.status_code == 200
        assert controller.pilot.dispatcher.mode == "AUTO_SEND"
        assert controller.config.post_process.mode == "polish"

        saved_disk = json.loads(local_cfg.read_text(encoding="utf-8"))
        assert saved_disk["paths"]["temp_dir"] == str(tmp_path / "temp")
        assert saved_disk["dispatcher"]["default_mode"] == "AUTO_SEND"
        assert saved_disk["post_process"]["glossary"] == ["FastAPI", "SQLite"]

    controller.shutdown()
    store.close()


def test_sentence_stream_buffer_strips_think_and_flushes_progressively() -> None:
    buf = SentenceStreamBuffer(min_sentence_chars=12)
    assert buf.push("<think>hidden ") == []
    assert buf.push("reasoning</think>Xin chao moi nguoi. ") == ["Xin chao moi nguoi."]
    assert buf.push("Cau thu hai rat ro rang! Phan cuoi") == ["Cau thu hai rat ro rang!"]
    assert buf.flush() == "Phan cuoi"
