"""Offline unit & API tests for v0.5.0 Live Animated Voice Call Mode."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from agy_voice_pilot.chat_store import ChatStore
from agy_voice_pilot.config import load_config
from agy_voice_pilot.hands_free import HandsFreeTurnDetector
from agy_voice_pilot.main import VoicePilotApp
from agy_voice_pilot.tts_engine import TTSEngine
from agy_voice_pilot.web_server import MAX_AVATAR_BYTES, VoiceChatbotController, create_app

_MINIMAL_PNG = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
    b"\x00\x00\x00\x0bIDATx\x9cc`\x00\x02\x00\x00\x05\x00\x01\r\n-\xb4"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _tone(amplitude: float, duration_sec: float = 0.04, sample_rate: int = 16000) -> np.ndarray:
    n = int(round(duration_sec * sample_rate))
    return np.full(n, amplitude, dtype=np.float32)


def test_tts_engine_emits_rms_levels_and_resets_to_zero(
    repo_root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = load_config(
        project_root=repo_root,
        local_path=tmp_path / "missing.json",
        env={},
        create_dirs=False,
    )
    levels: list[float] = []
    engine = TTSEngine(cfg, on_level=levels.append)

    class _FakeOutputStream:
        def __init__(self, **kwargs: Any) -> None:
            del kwargs
            self.writes = 0

        def __enter__(self) -> _FakeOutputStream:
            return self

        def __exit__(self, *args: Any) -> None:
            del args

        def write(self, data: np.ndarray) -> None:
            del data
            self.writes += 1

        def abort(self) -> None:
            pass

    fake_sd = types.SimpleNamespace(OutputStream=_FakeOutputStream, stop=lambda: None)
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)

    pcm = _tone(0.12, duration_sec=0.20, sample_rate=16000)
    engine._play_pcm_interruptible(pcm, sample_rate=16000, my_generation=engine._generation)

    assert any(lv > 0.1 for lv in levels)
    assert levels[-1] == 0.0

    # Abort resets to 0.0 immediately
    levels.clear()
    engine.stop_immediately()
    assert levels[-1] == 0.0


def test_hands_free_turn_detector_vad_max_cap_and_barge_in() -> None:
    det = HandsFreeTurnDetector(
        sample_rate=16000,
        speech_threshold=0.025,
        silence_sec=0.20,
        min_speech_sec=0.18,
        max_utterance_sec=1.0,
        barge_in_enabled=False,
        barge_in_multiplier=2.5,
        barge_in_hold_sec=0.12,
    )

    # 1. Sub-threshold ambient noise stays IDLE
    for _ in range(5):
        ev = det.process_chunk(_tone(0.005, 0.04))
        assert ev.kind == "none"
    assert det.state == "IDLE"

    # 2. Short click (<0.18s) followed by silence is discarded cleanly
    assert det.process_chunk(_tone(0.08, 0.04)).kind == "speech_start"
    assert det.process_chunk(_tone(0.08, 0.04)).kind == "none"
    for _ in range(6):
        ev = det.process_chunk(_tone(0.001, 0.04))
        assert ev.kind == "none"
    assert det.state == "IDLE"

    # 3. Real speech (>=0.18s) commits after silence_sec tail
    assert det.process_chunk(_tone(0.09, 0.04)).kind == "speech_start"
    for _ in range(5):  # total 0.24s speech
        assert det.process_chunk(_tone(0.09, 0.04)).kind == "none"
    committed = None
    for _ in range(6):  # 0.24s silence > 0.20s
        ev = det.process_chunk(_tone(0.001, 0.04))
        if ev.kind == "commit_utterance":
            committed = ev
            break
    assert committed is not None
    assert committed.audio is not None and committed.audio.size > 0
    assert det.state == "IDLE"

    # 4. Respects max_utterance_sec cap even without silence
    det.process_chunk(_tone(0.09, 0.04))
    capped = None
    for _ in range(30):
        ev = det.process_chunk(_tone(0.09, 0.04))
        if ev.kind == "commit_utterance":
            capped = ev
            break
    assert capped is not None
    assert det.state == "IDLE"

    # 5. Echo-safe during TTS when barge_in_enabled=False
    for _ in range(6):
        ev = det.process_chunk(_tone(0.20, 0.04), is_tts_speaking=True)
        assert ev.kind == "none"
        assert ev.normalized_level == 0.0
    assert det.state == "IDLE"

    # 6. Triggers barge_in when barge_in_enabled=True and RMS >= threshold * multiplier for hold_sec
    det.barge_in_enabled = True
    # Moderate echo below threshold*multiplier (0.025*2.5 = 0.0625) ignored
    for _ in range(5):
        assert det.process_chunk(_tone(0.04, 0.04), is_tts_speaking=True).kind == "none"

    barge_ev = None
    for _ in range(5):
        ev = det.process_chunk(_tone(0.15, 0.04), is_tts_speaking=True)
        if ev.kind == "barge_in":
            barge_ev = ev
            break
    assert barge_ev is not None
    assert det.state == "SPEAKING_USER"


def test_avatar_api_auth_validation_crud_and_hands_free_estop(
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
    cfg.emergency_stop.send_ctrl_c_on_stop = False

    pilot = VoicePilotApp(cfg, use_hud=False)
    pilot.tts.speak = lambda text, voice=None, blocking=False: True  # type: ignore[method-assign]
    pilot.tts.stop_immediately = lambda: None  # type: ignore[method-assign]

    hf_state = {"active": False, "stopped_calls": 0}
    pilot.hands_free.start = lambda: (hf_state.__setitem__("active", True), True)[1]  # type: ignore[method-assign]
    pilot.hands_free.stop = lambda: (  # type: ignore[method-assign]
        hf_state.__setitem__("active", False),
        hf_state.__setitem__("stopped_calls", hf_state["stopped_calls"] + 1),
    )[0]
    type(pilot.hands_free).is_active = property(lambda _self: hf_state["active"])  # type: ignore[assignment]

    store = ChatStore(cfg.paths.temp_dir / "chat_history.db")
    token = "call-mode-secret-token"
    controller = VoiceChatbotController(
        pilot_app=pilot,
        chat_store=store,
        config_local_path=local_cfg,
        auth_token=token,
    )
    client = TestClient(create_app(controller))
    headers = {"X-Agy-Token": token}

    with client:
        # 1. Auth enforcement
        assert client.get("/api/avatar/status").status_code == 401
        assert client.post("/api/avatar/idle", content=_MINIMAL_PNG).status_code == 401
        assert client.post("/api/call/hands-free").status_code == 401

        # 2. Invalid states, non-image payloads, and oversized payloads rejected with HTTP 400
        assert (
            client.post("/api/avatar/evil", headers=headers, content=_MINIMAL_PNG).status_code
            == 400
        )
        assert (
            client.post("/api/avatar/idle", headers=headers, content=b"not-an-image").status_code
            == 400
        )
        assert (
            client.post(
                "/api/avatar/idle",
                headers=headers,
                content=_MINIMAL_PNG + b"\x00" * (MAX_AVATAR_BYTES + 16),
            ).status_code
            == 400
        )

        # 3. Valid PNG upload saves inside temp_dir/avatars, serves cleanly, and deletes cleanly
        r_up = client.post("/api/avatar/idle", headers=headers, content=_MINIMAL_PNG)
        assert r_up.status_code == 200
        assert r_up.json()["media_type"] == "image/png"
        assert (cfg.paths.temp_dir / "avatars" / "idle.png").is_file()

        r_st = client.get("/api/avatar/status", headers=headers)
        assert r_st.status_code == 200
        assert r_st.json()["states"]["idle"] is True
        assert r_st.json()["any_uploaded"] is True

        r_get = client.get(f"/api/avatar/idle?token={token}")
        assert r_get.status_code == 200
        assert r_get.headers["content-type"] == "image/png"
        assert r_get.content == _MINIMAL_PNG

        r_del = client.delete("/api/avatar/idle", headers=headers)
        assert r_del.status_code == 200
        assert r_del.json()["deleted"] is True
        assert client.get("/api/avatar/idle", headers=headers).status_code == 404

        # 4. Hands-Free toggle + Barge-In + E-Stop immediately halts Hands-Free
        r_hf = client.post(
            "/api/call/hands-free",
            headers=headers,
            json={"enabled": True, "barge_in": True},
        )
        assert r_hf.status_code == 200
        assert r_hf.json()["hands_free"] is True
        assert r_hf.json()["barge_in"] is True

        pilot._on_emergency_stopped(
            type("Res", (), {"source": "f12", "killed_pids": [], "elapsed_ms": 2.0})()
        )
        assert hf_state["active"] is False
        assert hf_state["stopped_calls"] >= 1

    controller.shutdown()
    store.close()
