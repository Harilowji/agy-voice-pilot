"""Offline tests for v0.3.0 daily-driver features: lifecycle, mic selector, soft cancel & rules."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import types
import urllib.request
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agy_voice_pilot.chat_store import ChatStore
from agy_voice_pilot.config import load_config
from agy_voice_pilot.main import VoicePilotApp
from agy_voice_pilot.stt_engine import AudioRecorder, list_audio_input_devices
from agy_voice_pilot.web_server import (
    VoiceChatbotController,
    create_app,
    read_runtime_instance,
    remove_runtime_instance,
    reopen_existing_instance,
    write_runtime_instance,
)


class _FakeHealthResp:
    def __init__(self, status: int) -> None:
        self.status = status

    def __enter__(self) -> _FakeHealthResp:
        return self

    def __exit__(self, *args: Any) -> None:
        del args


class _BlockingSSEResponse:
    def __init__(
        self, first_chunk: bytes, release_event: threading.Event, started_event: threading.Event
    ) -> None:
        self._first = first_chunk
        self._release = release_event
        self._started = started_event

    def __iter__(self) -> Any:
        self._started.set()
        yield self._first
        self._release.wait(timeout=3.0)
        yield b'data: {"choices":[{"delta":{"content":" never-reached"}}]}\n'
        yield b"data: [DONE]\n"

    def __enter__(self) -> _BlockingSSEResponse:
        return self

    def __exit__(self, *args: Any) -> None:
        del args


def _build_stack(
    repo_root: Path,
    tmp_path: Path,
    llm_opener_fn: Any = None,
    on_shutdown_requested: Any = None,
    audio_devices_fn: Any = None,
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
    pilot.tts.speak = lambda text, voice=None, blocking=False: True  # type: ignore[method-assign]
    tts_stops: list[str] = []
    pilot.tts.stop_immediately = lambda: tts_stops.append("stopped")  # type: ignore[method-assign]
    pilot._tts_stops = tts_stops  # type: ignore[attr-defined]

    store = ChatStore(cfg.paths.temp_dir / "chat_history.db")
    token = "daily-driver-token-789"
    controller = VoiceChatbotController(
        pilot_app=pilot,
        chat_store=store,
        config_local_path=local_cfg,
        auth_token=token,
        llm_opener_fn=llm_opener_fn,
        on_shutdown_requested=on_shutdown_requested,
        audio_devices_fn=audio_devices_fn,
        shutdown_delay_sec=0.0,
    )
    return TestClient(create_app(controller)), controller, store, local_cfg, token


def test_runtime_instance_write_reopen_and_cleanup(tmp_path: Path) -> None:
    url = "http://127.0.0.1:8765/?token=abc123"
    written = write_runtime_instance(tmp_path, pid=12345, url=url, port=8765)
    assert written.is_file()

    info = read_runtime_instance(tmp_path)
    assert info == {"pid": 12345, "url": url, "port": 8765}

    # Re-open succeeds when /api/health returns 200
    health_urls: list[str] = []
    launched: list[tuple[str, bool]] = []

    def _ok_opener(req: urllib.request.Request, timeout: float) -> _FakeHealthResp:
        del timeout
        health_urls.append(req.full_url)
        return _FakeHealthResp(200)

    reopened = reopen_existing_instance(
        tmp_path,
        app_window_mode=True,
        opener_fn=_ok_opener,
        launch_fn=lambda target_url, mode: (launched.append((target_url, mode)), "app:msedge.exe")[
            1
        ],
    )
    assert reopened is True
    assert health_urls == ["http://127.0.0.1:8765/api/health"]
    assert launched == [(url, True)]

    # Re-open returns False when /api/health fails or returns non-200
    launched.clear()
    assert (
        reopen_existing_instance(
            tmp_path,
            opener_fn=lambda _req, _timeout: _FakeHealthResp(503),
            launch_fn=lambda target_url, mode: (launched.append((target_url, mode)), "ok")[1],
        )
        is False
    )
    assert launched == []

    # Cleanup guards expected_pid and removes cleanly when matching
    assert remove_runtime_instance(tmp_path, expected_pid=99999) is False
    assert written.is_file()
    assert remove_runtime_instance(tmp_path, expected_pid=12345) is True
    assert not written.is_file()


def test_shutdown_endpoint_auth_and_clean_teardown(repo_root: Path, tmp_path: Path) -> None:
    shutdown_called: list[bool] = []
    client, controller, store, _local_cfg, token = _build_stack(
        repo_root,
        tmp_path,
        on_shutdown_requested=lambda: shutdown_called.append(True),
    )
    headers = {"X-Agy-Token": token}

    runtime_file = write_runtime_instance(
        controller.config.paths.temp_dir,
        pid=os.getpid(),
        url="http://127.0.0.1:8765/?token=x",
        port=8765,
    )
    assert runtime_file.is_file()

    with client:
        # Unauthenticated shutdown rejected
        assert client.post("/api/shutdown").status_code == 401
        assert runtime_file.is_file()
        assert shutdown_called == []

        # Authenticated shutdown cleans runtime_instance.json and triggers exit callback
        resp = client.post("/api/shutdown", headers=headers)
        assert resp.status_code == 200
        assert resp.json() == {"shutting_down": True}
        assert not runtime_file.is_file()
        assert shutdown_called == [True]

    controller.shutdown()
    store.close()


def test_audio_recorder_disconnected_device_fallback_and_device_api(
    repo_root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts: list[Any] = []

    class _FakeStream:
        def __init__(self, device: Any = None) -> None:
            self.device = device
            self.started = False
            self.stopped = False
            self.closed = False

        def start(self) -> None:
            self.started = True

        def stop(self) -> None:
            self.stopped = True

        def abort(self) -> None:
            self.stopped = True

        def close(self) -> None:
            self.closed = True

    def _fake_input_stream(**kwargs: Any) -> _FakeStream:
        dev = kwargs.get("device")
        attempts.append(dev)
        if dev == 99:
            raise OSError("PortAudioError: Invalid device 99 (disconnected)")
        return _FakeStream(device=dev)

    fake_sd = types.SimpleNamespace(InputStream=_fake_input_stream)
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)

    recorder = AudioRecorder(sample_rate=16000, input_device=99)
    assert recorder.start() is True
    assert recorder.is_recording is True
    assert attempts == [99, None]
    recorder.stop()
    assert recorder.is_recording is False

    # list_audio_input_devices filters input channels and returns [] cleanly on error
    fake_raw = [
        {
            "index": 0,
            "name": "Speakers (Output Only)",
            "max_input_channels": 0,
            "default_samplerate": 48000,
        },
        {
            "index": 1,
            "name": "USB Condenser Mic",
            "max_input_channels": 2,
            "default_samplerate": 48000,
        },
        {"index": 2, "name": "Headset Mic", "max_input_channels": 1, "default_samplerate": 16000},
    ]
    parsed = list_audio_input_devices(query_devices_fn=lambda: fake_raw, default_input_index=1)
    assert [d["index"] for d in parsed] == [1, 2]
    assert parsed[0]["is_default"] is True
    assert parsed[1]["is_default"] is False
    assert (
        list_audio_input_devices(
            query_devices_fn=lambda: (_ for _ in ()).throw(RuntimeError("no audio"))
        )
        == []
    )

    # REST GET /api/audio-devices & PATCH /api/config hot-apply stt.input_device
    client, controller, store, local_cfg, token = _build_stack(
        repo_root,
        tmp_path,
        audio_devices_fn=lambda: parsed,
    )
    headers = {"X-Agy-Token": token}
    with client:
        assert client.get("/api/audio-devices").status_code == 401
        r_devs = client.get("/api/audio-devices", headers=headers)
        assert r_devs.status_code == 200
        assert len(r_devs.json()["devices"]) == 2

        r_patch = client.patch(
            "/api/config",
            headers=headers,
            json={"patch": {"stt": {"input_device": 2}}},
        )
        assert r_patch.status_code == 200
        assert controller.config.stt.input_device == 2
        assert controller.pilot.recorder.input_device == 2
        saved = json.loads(local_cfg.read_text(encoding="utf-8"))
        assert saved["stt"]["input_device"] == 2

    controller.shutdown()
    store.close()


def test_soft_cancel_generation_skips_estop_and_bridge_rules_api(
    repo_root: Path,
    tmp_path: Path,
) -> None:
    started = threading.Event()
    release = threading.Event()

    def _blocking_opener(req: urllib.request.Request, timeout: float) -> _BlockingSSEResponse:
        del req, timeout
        return _BlockingSSEResponse(
            first_chunk=b'data: {"choices":[{"delta":{"content":"Dang tra loi..."}}]}\n',
            release_event=release,
            started_event=started,
        )

    client, controller, store, _local_cfg, token = _build_stack(
        repo_root,
        tmp_path,
        llm_opener_fn=_blocking_opener,
    )
    headers = {"X-Agy-Token": token}

    estop_calls: list[str] = []
    controller.pilot.emergency_stop.trigger = lambda source="manual": estop_calls.append(source)  # type: ignore[method-assign]

    with client:
        sess = client.post(
            "/api/sessions",
            headers=headers,
            json={"title": "Soft Stop Test", "mode": "lm_studio"},
        ).json()["session"]

        with client.websocket_connect(f"/ws?token={token}") as ws:
            assert ws.receive_json()["type"] == "state"

            r_send = client.post(
                f"/api/sessions/{sess['id']}/messages",
                headers=headers,
                json={
                    "content": "Write a long answer",
                    "engine": "lm_studio",
                    "model": "qwen/qwen3-14b",
                },
            )
            assert r_send.status_code == 200
            assert started.wait(timeout=2.0)

            # Soft cancel via REST endpoint (and verify auth protection first)
            assert client.post("/api/chat/cancel").status_code == 401
            r_cancel = client.post("/api/chat/cancel", headers=headers)
            assert r_cancel.status_code == 200
            assert r_cancel.json() == {"cancelled": True}

            # Release underlying fake iterator so stream thread exits immediately on cancel check
            release.set()

            seen_types: list[str] = []
            deadline = time.monotonic() + 2.5
            while time.monotonic() < deadline:
                ev = ws.receive_json()
                seen_types.append(str(ev.get("type")))
                if ev.get("type") == "chat_stream_done":
                    assert ev.get("cancelled") is True
                    break

        assert "generation_cancelled" in seen_types
        assert "chat_stream_done" in seen_types
        # Soft cancel MUST NOT trigger 3-Layer Emergency Stop / windows-mcp kill
        assert estop_calls == []
        assert controller.pilot._tts_stops  # type: ignore[attr-defined]

        # 1-Click Copy Bridge Rules API returns content with live reply_file_path
        assert client.get("/api/bridge-rules").status_code == 401
        r_rules = client.get("/api/bridge-rules", headers=headers)
        assert r_rules.status_code == 200
        body = r_rules.json()
        assert body["content"].strip()
        assert body["reply_file_path"] == str(controller.config.paths.reply_file_path)
        assert "<temp_dir>" not in body["content"]

    controller.shutdown()
    store.close()
