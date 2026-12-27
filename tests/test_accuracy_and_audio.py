"""Offline unit & API tests for v0.6.0 accuracy, pre-roll/adaptive VAD, offline TTS & UX endpoints."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

import agy_voice_pilot.tts_engine as tts_mod
from agy_voice_pilot.chat_store import ChatStore
from agy_voice_pilot.config import PostProcessConfig, load_config
from agy_voice_pilot.hands_free import HandsFreeTurnDetector
from agy_voice_pilot.main import VoicePilotApp
from agy_voice_pilot.post_processor import (
    LocalLLMPostProcessor,
    extract_workspace_glossary,
    merge_domain_glossary,
)
from agy_voice_pilot.stt_engine import AudioRecorder, filter_whisper_hallucination
from agy_voice_pilot.tts_engine import TTSEngine
from agy_voice_pilot.web_server import VoiceChatbotController, create_app


def _tone(amplitude: float, duration_sec: float = 0.04, sample_rate: int = 16000) -> np.ndarray:
    n = int(round(duration_sec * sample_rate))
    return np.full(n, amplitude, dtype=np.float32)


def test_filter_whisper_hallucination_rules() -> None:
    assert filter_whisper_hallucination("Cảm ơn các bạn đã xem video")[0] == ""
    assert filter_whisper_hallucination("Thank you for watching.")[0] == ""
    assert filter_whisper_hallucination("...")[0] == ""
    assert filter_whisper_hallucination("alo alo alo alo")[1] == "repetition_loop"
    assert (
        filter_whisper_hallucination("xin chào xin chào xin chào xin chào")[1] == "repetition_loop"
    )
    assert (
        filter_whisper_hallucination("tiếng ồn nhẹ", no_speech_prob=0.82, audio_rms=0.004)[1]
        == "low_energy_no_speech"
    )
    # Valid short commands MUST be preserved
    assert filter_whisper_hallucination(
        "dừng lại", avg_logprob=-0.2, no_speech_prob=0.1, audio_rms=0.05
    ) == (
        "dừng lại",
        None,
    )
    assert filter_whisper_hallucination(
        "mở chrome", avg_logprob=-0.2, no_speech_prob=0.1, audio_rms=0.06
    ) == (
        "mở chrome",
        None,
    )


def test_extract_workspace_glossary_and_merge_priority(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "demo-pilot"\n', encoding="utf-8")
    (tmp_path / "src" / "core").mkdir(parents=True)
    (tmp_path / "src" / "core" / "router_engine.py").write_text("pass\n", encoding="utf-8")
    (tmp_path / "src" / "core" / "__init__.py").write_text("", encoding="utf-8")
    # Ignored directories must never leak into glossary
    for bad in (".git", ".venv", "node_modules", "__pycache__"):
        (tmp_path / bad).mkdir()
        (tmp_path / bad / "secret_ignored_file.py").write_text("pass\n", encoding="utf-8")

    terms = extract_workspace_glossary(tmp_path, max_terms=16)
    assert "demo-pilot" in terms
    assert "router_engine" in terms
    assert "secret_ignored_file" not in terms

    merged = merge_domain_glossary(
        user_glossary=["Antigravity", "pytest"],
        open_window_stems=["Discord", "pytest"],
        workspace_terms=[f"term_{i}" for i in range(60)],
        max_terms=45,
    )
    assert merged[:3] == ["Antigravity", "pytest", "Discord"]
    assert len(merged) == 45


def test_context_aware_and_low_confidence_post_processor() -> None:
    cfg = PostProcessConfig(enabled=True, glossary=["Antigravity", "router_engine"])
    msgs = LocalLLMPostProcessor.build_messages(
        transcript="sửa hàm rau tơ en gin đó đi",
        language="vi",
        mode="clean",
        glossary=cfg.glossary,
        recent_context=["Đang kiểm tra file router_engine.py", "Test đang fail ở route()"],
        low_confidence=True,
    )
    sys_content = msgs[0]["content"]
    assert "router_engine.py" in sys_content
    assert "ASR confidence was low" in sys_content


def test_hands_free_300ms_preroll_and_adaptive_noise_floor() -> None:
    det = HandsFreeTurnDetector(
        sample_rate=16000,
        speech_threshold=0.025,
        silence_sec=0.20,
        min_speech_sec=0.18,
        pre_roll_sec=0.30,
        noise_floor_multiplier=2.4,
    )

    # 1. Steady elevated laptop fan noise at 0.020 adapts noise floor -> effective_threshold ~ 0.048
    for _ in range(15):
        ev = det.process_chunk(_tone(0.020, 0.04))
        assert ev.kind == "none"
    assert det.noise_floor_rms >= 0.018
    assert det.effective_threshold >= 0.043

    # Slight fan surge to 0.035 (< adaptive threshold 0.048) MUST NOT falsely trigger speech
    for _ in range(6):
        assert det.process_chunk(_tone(0.035, 0.04)).kind == "none"
    assert det.state == "IDLE"

    # 2. Real speech well above adaptive threshold triggers and preserves 300ms pre-roll frames!
    start_ev = det.process_chunk(_tone(0.14, 0.04))
    assert start_ev.kind == "speech_start"
    for _ in range(5):  # 0.24s active speech total
        det.process_chunk(_tone(0.14, 0.04))

    committed = None
    for _ in range(8):
        ev = det.process_chunk(_tone(0.015, 0.04))
        if ev.kind == "commit_utterance":
            committed = ev
            break
    assert committed is not None and committed.audio is not None
    # Audio must include ~300ms pre-roll + >=240ms speech + >=200ms silence (> 0.65s total)
    assert committed.audio.size >= int(16000 * 0.65)


def test_tts_offline_fallback_emits_level_and_honors_stop(
    repo_root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = load_config(
        project_root=repo_root, local_path=tmp_path / "missing.json", env={}, create_dirs=False
    )
    cfg.tts.enabled = True
    cfg.tts.offline_fallback = True

    async def _fail_edge_tts(*args: Any, **kwargs: Any) -> bytes:
        del args, kwargs
        raise ConnectionError("Offline network")

    monkeypatch.setattr(tts_mod, "synthesize_edge_tts_bytes", _fail_edge_tts)

    offline_calls: list[str] = []

    def _fake_offline_pcm(text: str, language: str) -> tuple[np.ndarray, int]:
        del language
        offline_calls.append(text)
        return _tone(0.15, duration_sec=0.16, sample_rate=16000), 16000

    class _FakeOutStream:
        def __init__(self, **kwargs: Any) -> None:
            del kwargs

        def start(self) -> None:
            pass

        def write(self, data: np.ndarray) -> None:
            del data

        def stop(self) -> None:
            pass

        def abort(self) -> None:
            pass

        def close(self) -> None:
            pass

    monkeypatch.setitem(
        sys.modules,
        "sounddevice",
        types.SimpleNamespace(OutputStream=_FakeOutStream, stop=lambda: None),
    )

    levels: list[float] = []
    engine = TTSEngine(cfg, on_level=levels.append, offline_synth_fn=_fake_offline_pcm)
    assert engine.speak("Hệ thống đã sẵn sàng.", blocking=True) is True
    assert offline_calls
    assert any(lv > 0.1 for lv in levels)
    assert levels[-1] == 0.0


def test_audio_recorder_hot_plug_fallback_notifies_and_resets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fallback_events: list[tuple[Any, str]] = []

    class _FakeIn:
        def start(self) -> None:
            pass

        def stop(self) -> None:
            pass

        def abort(self) -> None:
            pass

        def close(self) -> None:
            pass

    def _fake_input_stream(**kwargs: Any) -> _FakeIn:
        if kwargs.get("device") == 77:
            raise OSError("PortAudioError: Bluetooth headset disconnected")
        return _FakeIn()

    monkeypatch.setitem(
        sys.modules, "sounddevice", types.SimpleNamespace(InputStream=_fake_input_stream)
    )

    rec = AudioRecorder(
        input_device=77,
        on_device_fallback=lambda dev, err: fallback_events.append((dev, err)),
    )
    assert rec.start() is True
    assert rec.is_recording is True
    assert rec.input_device is None
    assert len(fallback_events) == 1 and fallback_events[0][0] == 77
    rec.stop()


def test_confirm_metrics_and_glossary_add_api(repo_root: Path, tmp_path: Path) -> None:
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

    locked: list[bool] = []
    pilot.desktop_commander._lock_screen_fn = lambda: (locked.append(True), True)[1]

    store = ChatStore(cfg.paths.temp_dir / "chat_history.db")
    token = "v060-api-token"
    controller = VoiceChatbotController(
        pilot_app=pilot,
        chat_store=store,
        config_local_path=local_cfg,
        auth_token=token,
    )
    client = TestClient(create_app(controller))
    headers = {"X-Agy-Token": token}

    with client:
        # 1. Health includes noise_floor_rms and effective_threshold
        r_health = client.get("/api/health")
        assert r_health.status_code == 200
        assert "noise_floor_rms" in r_health.json()
        assert "effective_threshold" in r_health.json()

        # 2. Glossary add requires auth & persists atomically to config.local.json
        assert client.post("/api/glossary/add", json={"term": "CTranslate2"}).status_code == 401
        r_gl = client.post("/api/glossary/add", headers=headers, json={"term": "CTranslate2"})
        assert r_gl.status_code == 200
        assert "CTranslate2" in r_gl.json()["glossary"]
        assert (
            "CTranslate2"
            in json.loads(local_cfg.read_text(encoding="utf-8"))["post_process"]["glossary"]
        )

        # 3. Destructive action requests confirmation and executes ONLY after confirm choice='run'
        decision = pilot.desktop_commander.route("khóa màn hình", execute_fast=False)
        assert decision.tier == "confirm_required"
        req_info = controller.request_action_confirmation("khóa màn hình", decision)
        assert locked == []

        assert (
            client.post(
                "/api/commander/confirm",
                json={"confirm_id": req_info["confirm_id"], "choice": "run"},
            ).status_code
            == 401
        )
        r_conf = client.post(
            "/api/commander/confirm",
            headers=headers,
            json={"confirm_id": req_info["confirm_id"], "choice": "run"},
        )
        assert r_conf.status_code == 200
        assert r_conf.json()["resolved"] is True
        assert locked == [True]

        # 4. Metrics API returns turn telemetry
        r_met = client.get("/api/metrics", headers=headers)
        assert r_met.status_code == 200
        assert isinstance(r_met.json()["turns"], list)

    controller.shutdown()
    store.close()
