"""Live machine integration tests (edge-tts, faster-whisper, and HUD smoke test).

Marked with `@pytest.mark.live` so GitHub Actions CI (`pytest -m "not live"`) skips them.
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from agy_voice_pilot.config import load_config
from agy_voice_pilot.hud import VoicePilotHUD
from agy_voice_pilot.stt_engine import WhisperSTTEngine, write_sample_wav
from agy_voice_pilot.tts_engine import TTSEngine, decode_mp3_bytes_to_pcm

pytestmark = pytest.mark.live


def test_live_edge_tts_synthesizes_real_audio_and_decodes_in_process(repo_root: Path) -> None:
    cfg = load_config(project_root=repo_root)
    engine = TTSEngine(cfg)

    out_path = cfg.paths.temp_dir / f"live_tts_test_{uuid.uuid4().hex[:8]}.mp3"
    try:
        written = engine.synthesize_to_file(
            "Hệ thống Antigravity Voice Pilot đã kết nối MCP và GitHub thành công.",
            output_path=out_path,
        )
        assert written.is_file()
        mp3_bytes = written.read_bytes()
        assert len(mp3_bytes) > 0, "Generated edge-tts MP3 must be > 0 bytes"

        pcm, sample_rate = decode_mp3_bytes_to_pcm(mp3_bytes)
        assert sample_rate > 0
        assert pcm.size > 0
    finally:
        if out_path.exists():
            out_path.unlink()


def test_live_faster_whisper_loads_and_transcribes_sample_wav(repo_root: Path) -> None:
    cfg = load_config(project_root=repo_root)
    engine = WhisperSTTEngine(cfg)

    backend = engine.load()
    assert engine.is_loaded
    assert engine.active_device in {"cuda", "cpu"}
    assert engine.active_compute_type in {cfg.stt.compute_type_cuda, cfg.stt.compute_type_cpu}
    print(
        f"\n[LIVE WHISPER] backend={backend} | model_dir={cfg.paths.whisper_model_dir}"
        f" | fallback_reason={engine.fallback_reason}"
    )

    wav_path = cfg.paths.temp_dir / f"live_sample_{uuid.uuid4().hex[:8]}.wav"
    try:
        write_sample_wav(wav_path, duration_sec=0.8, sample_rate=cfg.stt.sample_rate)
        transcript = engine.transcribe(wav_path)
        assert isinstance(transcript, str)
    finally:
        if wav_path.exists():
            wav_path.unlink()


def test_live_hud_smoke_autocloses_cleanly(repo_root: Path) -> None:
    cfg = load_config(project_root=repo_root)
    hud = VoicePilotHUD(config=cfg.hud)
    hud.set_status("IDLE", "Smoke test running...")
    hud.run(auto_close_ms=1000)
