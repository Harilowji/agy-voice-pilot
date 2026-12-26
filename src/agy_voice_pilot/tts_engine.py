"""Two-way TTS engine using edge-tts with in-process decoding, phonetics, and instant cut."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path

import av
import edge_tts
import numpy as np

from .config import AppConfig

logger = logging.getLogger(__name__)

DEFAULT_PHONETICS_PATH = Path(__file__).resolve().parent / "assets" / "tts_phonetics.json"


class PhoneticNormalizer:
    """Normalize technical acronyms and markdown formatting for natural TTS output."""

    def __init__(
        self,
        phonetics_path: Path | None = None,
        mapping: dict[str, dict[str, str]] | None = None,
    ) -> None:
        if mapping is not None:
            self._mapping = mapping
        else:
            path = phonetics_path or DEFAULT_PHONETICS_PATH
            self._mapping = json.loads(path.read_text(encoding="utf-8"))

        self._compiled: dict[str, list[tuple[re.Pattern[str], str]]] = {}
        for lang, terms in self._mapping.items():
            ordered = sorted(terms.items(), key=lambda kv: len(kv[0]), reverse=True)
            patterns: list[tuple[re.Pattern[str], str]] = []
            for term, spoken in ordered:
                pattern = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(term)}(?![A-Za-z0-9_])")
                patterns.append((pattern, spoken))
            self._compiled[lang.lower()] = patterns

    def normalize(self, text: str, language: str = "vi") -> str:
        """Strip markdown noise and replace tech terms with phonetic pronunciations."""
        cleaned = text.strip()
        if not cleaned:
            return ""

        # Replace markdown links [label](url) with label
        cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned)
        # Strip inline markdown formatting markers
        cleaned = re.sub(r"[`*_~#>]+", " ", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()

        lang_key = "en" if language.lower().startswith("en") else "vi"
        for pattern, replacement in self._compiled.get(lang_key, ()):
            cleaned = pattern.sub(replacement, cleaned)

        return re.sub(r"\s+", " ", cleaned).strip()


def decode_mp3_bytes_to_pcm(mp3_bytes: bytes) -> tuple[np.ndarray, int]:
    """Decode MP3 bytes strictly in-process via PyAV to mono float32 PCM + sample rate."""
    if not mp3_bytes:
        return np.zeros(0, dtype=np.float32), 24000

    frames: list[np.ndarray] = []
    sample_rate = 24000
    with av.open(io.BytesIO(mp3_bytes), mode="r", format="mp3") as container:
        audio_stream = next((s for s in container.streams if s.type == "audio"), None)
        if audio_stream is None:
            return np.zeros(0, dtype=np.float32), sample_rate
        codec_ctx = getattr(audio_stream, "codec_context", None)
        stream_rate = int((codec_ctx.rate if codec_ctx is not None else audio_stream.rate) or 24000)
        resampler = av.AudioResampler(format="flt", layout="mono", rate=stream_rate)
        sample_rate = stream_rate

        for frame in container.decode(audio_stream):
            resampled_frames = resampler.resample(frame)
            if not isinstance(resampled_frames, list):
                resampled_frames = [resampled_frames]
            for rframe in resampled_frames:
                if rframe is None:
                    continue
                arr = rframe.to_ndarray()
                if arr.ndim == 2:
                    arr = arr[0]
                frames.append(np.asarray(arr, dtype=np.float32))

    if not frames:
        return np.zeros(0, dtype=np.float32), sample_rate
    return np.concatenate(frames).astype(np.float32, copy=False), sample_rate


async def synthesize_edge_tts_bytes(
    text: str,
    voice: str,
    rate: str = "+0%",
    volume: str = "+0%",
    max_attempts: int = 2,
    fallback_voices: tuple[str, ...] = (),
) -> bytes:
    """Synthesize speech with edge-tts into in-memory MP3 bytes with retry & voice fallback."""
    candidates: list[tuple[str, str]] = []
    for _ in range(max(1, max_attempts)):
        candidates.append((voice, rate))
    for alt in fallback_voices:
        if alt and alt != voice:
            candidates.append((alt, "+0%"))

    last_error: Exception | None = None
    for idx, (cand_voice, cand_rate) in enumerate(candidates, start=1):
        try:
            communicator = edge_tts.Communicate(
                text=text,
                voice=cand_voice,
                rate=cand_rate,
                volume=volume,
            )
            buffer = bytearray()
            async for chunk in communicator.stream():
                if chunk.get("type") == "audio":
                    data = chunk.get("data")
                    if data:
                        buffer.extend(data)
            if buffer:
                return bytes(buffer)
            raise RuntimeError("edge-tts returned 0 audio bytes")
        except Exception as exc:
            last_error = exc
            if idx < len(candidates):
                logger.warning(
                    "edge-tts attempt %d/%d (%s) failed (%s); retrying...",
                    idx,
                    len(candidates),
                    cand_voice,
                    exc,
                )
                await asyncio.sleep(0.35 * idx)
    assert last_error is not None
    raise last_error


class TTSEngine:
    """In-process edge-tts engine with phonetic normalization and <20ms immediate audio cut."""

    def __init__(
        self,
        config: AppConfig,
        normalizer: PhoneticNormalizer | None = None,
        on_speaking_change: Callable[[bool], None] | None = None,
    ) -> None:
        self.config = config
        self.normalizer = normalizer or PhoneticNormalizer()
        self.on_speaking_change = on_speaking_change

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._generation = 0
        self._playback_thread: threading.Thread | None = None
        self._is_speaking = False

    @property
    def is_speaking(self) -> bool:
        with self._lock:
            return self._is_speaking

    def _set_speaking(self, state: bool) -> None:
        changed = False
        with self._lock:
            if self._is_speaking != state:
                self._is_speaking = state
                changed = True
        if changed and self.on_speaking_change is not None:
            try:
                self.on_speaking_change(state)
            except Exception:
                logger.exception("on_speaking_change callback failed")

    def normalize_text(self, text: str) -> str:
        return self.normalizer.normalize(text, language=self.config.language)

    def _fallback_voices(self, chosen_voice: str) -> tuple[str, ...]:
        alts: list[str] = []
        if not self.config.language.lower().startswith("en"):
            if self.config.tts.voice_vi_alt and self.config.tts.voice_vi_alt != chosen_voice:
                alts.append(self.config.tts.voice_vi_alt)
            if self.config.tts.voice_vi and self.config.tts.voice_vi != chosen_voice:
                alts.append(self.config.tts.voice_vi)
        return tuple(alts)

    def synthesize_to_file(
        self,
        text: str,
        output_path: Path,
        voice: str | None = None,
    ) -> Path:
        """Synthesize normalized text to an MP3 file using edge-tts."""
        spoken_text = self.normalize_text(text)
        if not spoken_text:
            raise ValueError("Cannot synthesize empty text")

        output_path.parent.mkdir(parents=True, exist_ok=True)
        chosen_voice = voice or self.config.active_voice
        mp3_bytes = asyncio.run(
            synthesize_edge_tts_bytes(
                text=spoken_text,
                voice=chosen_voice,
                rate=self.config.tts.rate,
                volume=self.config.tts.volume,
                fallback_voices=self._fallback_voices(chosen_voice),
            )
        )
        output_path.write_bytes(mp3_bytes)
        return output_path

    def _play_pcm_interruptible(
        self,
        pcm: np.ndarray,
        sample_rate: int,
        my_generation: int,
    ) -> None:
        import sounddevice as sd

        if pcm.size == 0 or self._stop_event.is_set() or my_generation != self._generation:
            return

        block_size = max(512, int(sample_rate * 0.04))  # 40ms chunks for fast stop
        self._set_speaking(True)
        try:
            with sd.OutputStream(
                samplerate=sample_rate,
                channels=1,
                dtype="float32",
                blocksize=block_size,
            ) as stream:
                offset = 0
                total = pcm.shape[0]
                while offset < total:
                    if self._stop_event.is_set() or my_generation != self._generation:
                        try:
                            stream.abort()
                        except Exception:
                            pass
                        break
                    chunk = pcm[offset : offset + block_size]
                    if chunk.shape[0] < block_size:
                        padded = np.zeros(block_size, dtype=np.float32)
                        padded[: chunk.shape[0]] = chunk
                        chunk = padded
                    stream.write(chunk.reshape(-1, 1))
                    offset += block_size
        finally:
            self._set_speaking(False)

    def speak(
        self,
        text: str,
        voice: str | None = None,
        blocking: bool = False,
    ) -> bool:
        """Speak text directly in-process via edge-tts + PyAV + sounddevice."""
        if not self.config.tts.enabled:
            return False

        spoken_text = self.normalize_text(text)
        if not spoken_text:
            return False

        # Cancel any currently playing utterance first
        self.stop_immediately()

        with self._lock:
            self._stop_event.clear()
            self._generation += 1
            my_gen = self._generation

        chosen_voice = voice or self.config.active_voice

        def _worker() -> None:
            try:
                mp3_bytes = asyncio.run(
                    synthesize_edge_tts_bytes(
                        text=spoken_text,
                        voice=chosen_voice,
                        rate=self.config.tts.rate,
                        volume=self.config.tts.volume,
                        fallback_voices=self._fallback_voices(chosen_voice),
                    )
                )
                if self._stop_event.is_set() or my_gen != self._generation:
                    return
                pcm, sample_rate = decode_mp3_bytes_to_pcm(mp3_bytes)
                self._play_pcm_interruptible(pcm, sample_rate, my_gen)
            except Exception as exc:
                logger.warning("TTS playback failed: %s", exc)
                self._set_speaking(False)

        if blocking:
            _worker()
            return True

        thread = threading.Thread(target=_worker, name="agy-tts-playback", daemon=True)
        with self._lock:
            self._playback_thread = thread
        thread.start()
        return True

    def stop_immediately(self) -> None:
        """Immediately halt active speech synthesis and audio output."""
        with self._lock:
            self._generation += 1
            self._stop_event.set()
        try:
            import sounddevice as sd

            sd.stop()
        except Exception:
            pass
        self._set_speaking(False)


class ReplyFileWatcher:
    """Watches reply.txt and invokes callback whenever Antigravity writes a new summary."""

    def __init__(
        self,
        reply_path: Path,
        on_new_reply: Callable[[str], None],
        poll_interval_sec: float = 0.4,
    ) -> None:
        self.reply_path = reply_path
        self.on_new_reply = on_new_reply
        self.poll_interval_sec = max(0.1, poll_interval_sec)
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_signature: tuple[int, str] | None = None

    def _read_signature(self) -> tuple[int, str, str] | None:
        if not self.reply_path.is_file():
            return None
        try:
            stat = self.reply_path.stat()
            content = self.reply_path.read_text(encoding="utf-8", errors="replace").strip()
            digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
            return stat.st_mtime_ns, digest, content
        except OSError:
            return None

    def prime(self) -> None:
        """Capture baseline file state so pre-existing stale text is not spoken at startup."""
        current = self._read_signature()
        if current is None:
            self._last_signature = (0, "")
        else:
            mtime_ns, digest, _ = current
            self._last_signature = (mtime_ns, digest)

    def poll_once(self) -> str | None:
        """Check reply file once; returns new text if changed, otherwise None."""
        if self._last_signature is None:
            self.prime()
            return None
        current = self._read_signature()
        if current is None:
            return None
        mtime_ns, digest, content = current
        sig = (mtime_ns, digest)
        if sig != self._last_signature:
            self._last_signature = sig
            if content:
                return content
        return None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self.prime()

        def _loop() -> None:
            while not self._stop_event.is_set():
                new_text = self.poll_once()
                if new_text:
                    try:
                        self.on_new_reply(new_text)
                    except Exception:
                        logger.exception("Reply watcher callback failed")
                time.sleep(self.poll_interval_sec)

        self._thread = threading.Thread(target=_loop, name="agy-reply-watcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None
