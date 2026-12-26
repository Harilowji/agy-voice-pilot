"""Offline deterministic tests for sentence-chunked Producer-Consumer TTSEngine."""

from __future__ import annotations

import sys
import threading
import time
import types
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from agy_voice_pilot import tts_engine
from agy_voice_pilot.config import load_config


def test_chunked_tts_stop_immediately_halts_producer_prefetch(
    monkeypatch: pytest.MonkeyPatch,
    repo_root: Path,
) -> None:
    cfg = load_config(
        project_root=repo_root,
        local_path=repo_root / "nonexistent_local.json",
        create_dirs=False,
    )
    engine = tts_engine.TTSEngine(cfg)

    synthesized_chunks: list[str] = []
    stream_creations = 0
    chunk1_playing = threading.Event()
    allow_chunk1_finish = threading.Event()

    async def _fake_synth(
        text: str,
        voice: str,
        rate: str = "+0%",
        volume: str = "+0%",
        max_attempts: int = 2,
        fallback_voices: tuple[str, ...] = (),
    ) -> bytes:
        del voice, rate, volume, max_attempts, fallback_voices
        synthesized_chunks.append(text)
        return text.encode("utf-8")

    def _fake_decode(mp3_bytes: bytes) -> tuple[np.ndarray, int]:
        del mp3_bytes
        # 200ms worth of samples at 24kHz -> 5 write blocks of 40ms
        return np.ones(4800, dtype=np.float32) * 0.1, 24000

    class _FakeOutputStream:
        def __init__(self, **kwargs: Any) -> None:
            nonlocal stream_creations
            del kwargs
            stream_creations += 1
            self.aborted = False
            self._writes = 0

        def start(self) -> None:
            pass

        def write(self, data: np.ndarray) -> None:
            del data
            self._writes += 1
            if self._writes == 1:
                chunk1_playing.set()
                allow_chunk1_finish.wait(timeout=1.0)

        def abort(self) -> None:
            self.aborted = True
            allow_chunk1_finish.set()

        def stop(self) -> None:
            pass

        def close(self) -> None:
            pass

    fake_sd = types.SimpleNamespace(OutputStream=_FakeOutputStream, stop=lambda: None)
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)
    monkeypatch.setattr(tts_engine, "synthesize_edge_tts_bytes", _fake_synth)
    monkeypatch.setattr(tts_engine, "decode_mp3_bytes_to_pcm", _fake_decode)

    # 6 long distinct sentences -> 6 chunks
    long_text = "\n".join(
        f"Câu số {i} chứa đủ độ dài để luôn tách thành một đoạn độc lập hoàn toàn trong bộ tách."
        for i in range(1, 7)
    )
    chunks = tts_engine.split_speech_chunks(engine.normalize_text(long_text))
    assert len(chunks) == 6

    assert engine.speak(long_text, blocking=False) is True
    assert chunk1_playing.wait(timeout=1.5), "Chunk 1 did not start playing in time"
    # Give producer a moment to fill prefetch buffer (max 2 ahead -> chunks 2 and 3)
    time.sleep(0.08)

    engine.stop_immediately()
    allow_chunk1_finish.set()
    if engine._playback_thread is not None:
        engine._playback_thread.join(timeout=1.5)

    assert len(synthesized_chunks) <= 3, (
        f"Producer should prefetch at most 2 chunks ahead during chunk 1, got {len(synthesized_chunks)}"
    )
    assert stream_creations == 1


def test_chunked_tts_reuses_output_stream_across_same_sample_rate_chunks(
    monkeypatch: pytest.MonkeyPatch,
    repo_root: Path,
) -> None:
    cfg = load_config(
        project_root=repo_root,
        local_path=repo_root / "nonexistent_local.json",
        create_dirs=False,
    )
    engine = tts_engine.TTSEngine(cfg)

    stream_creations = 0
    writes = 0

    async def _fake_synth(text: str, **kwargs: Any) -> bytes:
        del kwargs
        return text.encode("utf-8")

    def _fake_decode(mp3_bytes: bytes) -> tuple[np.ndarray, int]:
        del mp3_bytes
        return np.zeros(960, dtype=np.float32), 24000

    class _FakeOutputStream:
        def __init__(self, **kwargs: Any) -> None:
            nonlocal stream_creations
            del kwargs
            stream_creations += 1

        def start(self) -> None:
            pass

        def write(self, data: np.ndarray) -> None:
            nonlocal writes
            del data
            writes += 1

        def abort(self) -> None:
            pass

        def stop(self) -> None:
            pass

        def close(self) -> None:
            pass

    fake_sd = types.SimpleNamespace(OutputStream=_FakeOutputStream, stop=lambda: None)
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)
    monkeypatch.setattr(tts_engine, "synthesize_edge_tts_bytes", _fake_synth)
    monkeypatch.setattr(tts_engine, "decode_mp3_bytes_to_pcm", _fake_decode)

    text = "\n".join(
        f"Đoạn số {i} có đủ số lượng ký tự để không bị gộp vào đoạn trước đó trong pipeline."
        for i in range(1, 4)
    )
    assert engine.speak(text, blocking=True) is True
    assert stream_creations == 1
    assert writes >= 3
