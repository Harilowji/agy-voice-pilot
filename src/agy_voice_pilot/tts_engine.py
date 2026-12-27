"""Two-way TTS engine using edge-tts with in-process decoding, phonetics, and instant cut."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any

import av
import edge_tts
import numpy as np

from .config import AppConfig

logger = logging.getLogger(__name__)

DEFAULT_PHONETICS_PATH = Path(__file__).resolve().parent / "assets" / "tts_phonetics.json"

_FENCED_CODE_RE = re.compile(r"```[^\r\n]*\r?\n?[\s\S]*?(?:```|\Z)")
_TRACEBACK_RE = re.compile(
    r"(?m)^Traceback \(most recent call last\):\r?\n"
    r"(?:[ \t]+[^\r\n]*(?:\r?\n|\Z))*"
    r"(?:[A-Za-z_][\w.]*(?::[^\r\n]*)?(?:\r?\n|\Z))?"
)
_URL_RE = re.compile(r"https?://\S+")
_CODE_TOKEN = "__AGY_CODE_BLOCK__"
_CONSECUTIVE_CODE_RE = re.compile(rf"(?:{_CODE_TOKEN}\s*)+")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?…])\s+")
_CLAUSE_SPLIT_RE = re.compile(r"(?<=[,;:])\s+")


def sanitize_for_speech(text: str, language: str = "vi") -> str:
    """Sanitize raw agent replies (tracebacks, code blocks, URLs) into natural speech text."""
    if not text or not text.strip():
        return ""

    is_en = language.lower().startswith("en")
    code_notice = "code block shown on screen" if is_en else "đã có đoạn mã trên màn hình"
    url_notice = "link" if is_en else "đường dẫn"

    cleaned = _TRACEBACK_RE.sub("\n", text)
    cleaned = _FENCED_CODE_RE.sub(f"\n{_CODE_TOKEN}\n", cleaned)
    cleaned = _CONSECUTIVE_CODE_RE.sub(f" {code_notice}. ", cleaned)

    def _replace_url(match: re.Match[str]) -> str:
        raw = match.group(0)
        trailing = ""
        while raw and raw[-1] in ".,!?;:)":
            trailing = raw[-1] + trailing
            raw = raw[:-1]
        return f"{url_notice}{trailing}"

    cleaned = _URL_RE.sub(_replace_url, cleaned)
    # Normalize spaces per line while preserving paragraph/line breaks for chunking
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in cleaned.splitlines()]
    lines = [line for line in lines if line]
    return "\n".join(lines).strip()


def _split_long_segment(segment: str, limit: int) -> list[str]:
    """Split a segment exceeding `limit` on clause boundaries [,;:] or word boundaries."""
    segment = segment.strip()
    if not segment:
        return []
    if len(segment) <= limit:
        return [segment]

    pieces: list[str] = []
    clauses = [c.strip() for c in _CLAUSE_SPLIT_RE.split(segment) if c.strip()]
    current = ""
    for clause in clauses:
        if len(clause) > limit:
            if current:
                pieces.append(current)
                current = ""
            # Hard-split overlong clause on whitespace without dropping words
            words = clause.split()
            word_buf = ""
            for word in words:
                candidate = f"{word_buf} {word}".strip() if word_buf else word
                if len(candidate) <= limit or not word_buf:
                    word_buf = candidate
                else:
                    pieces.append(word_buf)
                    word_buf = word
            if word_buf:
                pieces.append(word_buf)
            continue

        candidate = f"{current} {clause}".strip() if current else clause
        if len(candidate) <= limit:
            current = candidate
        else:
            if current:
                pieces.append(current)
            current = clause

    if current:
        pieces.append(current)
    return pieces


def split_speech_chunks(
    text: str,
    first_chunk_max: int = 120,
    max_chars: int = 220,
    min_merge_chars: int = 35,
) -> list[str]:
    """Split text into natural chunks with a short first chunk for fast time-to-first-audio."""
    if not text or not text.strip():
        return []

    first_limit = max(20, int(first_chunk_max))
    rest_limit = max(first_limit, int(max_chars))
    min_merge = max(0, int(min_merge_chars))

    raw_units: list[str] = []
    for line in re.split(r"\r?\n+", text.strip()):
        line = line.strip()
        if not line:
            continue
        for sent in _SENTENCE_SPLIT_RE.split(line):
            sent = sent.strip()
            if sent:
                raw_units.append(sent)

    if not raw_units:
        return []

    chunks: list[str] = []
    pending_units = list(raw_units)

    while pending_units:
        unit = pending_units.pop(0)
        limit = first_limit if not chunks else rest_limit

        if len(unit) > limit:
            sub_parts = _split_long_segment(unit, limit)
            if len(sub_parts) > 1:
                # Re-insert remainder so subsequent chunks get rest_limit
                for rem in reversed(sub_parts[1:]):
                    pending_units.insert(0, rem)
            unit = sub_parts[0]

        if not chunks:
            chunks.append(unit)
            continue

        prev_limit = first_limit if len(chunks) == 1 else rest_limit
        prev = chunks[-1]
        combined = f"{prev} {unit}"
        should_merge = (len(prev) < min_merge or len(unit) < min_merge) and len(
            combined
        ) <= prev_limit
        if should_merge:
            chunks[-1] = combined
        else:
            chunks.append(unit)

    return chunks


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
        # Strip inline markdown formatting markers while preserving newlines
        cleaned = re.sub(r"[`*_~#>]+", " ", cleaned)
        lines = [re.sub(r"[ \t]+", " ", line).strip() for line in cleaned.splitlines()]
        cleaned = "\n".join(line for line in lines if line)

        lang_key = "en" if language.lower().startswith("en") else "vi"
        for pattern, replacement in self._compiled.get(lang_key, ()):
            cleaned = pattern.sub(replacement, cleaned)

        final_lines = [re.sub(r"[ \t]+", " ", line).strip() for line in cleaned.splitlines()]
        return "\n".join(line for line in final_lines if line).strip()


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
    timeout_sec: float = 4.0,
) -> bytes:
    """Synthesize speech with edge-tts into in-memory MP3 bytes with timeout, retry & fallback."""
    candidates: list[tuple[str, str]] = []
    for _ in range(max(1, max_attempts)):
        candidates.append((voice, rate))
    for alt in fallback_voices:
        if alt and alt != voice:
            candidates.append((alt, "+0%"))

    async def _stream_once(cand_voice: str, cand_rate: str) -> bytes:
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

    last_error: Exception | None = None
    for idx, (cand_voice, cand_rate) in enumerate(candidates, start=1):
        try:
            return await asyncio.wait_for(
                _stream_once(cand_voice, cand_rate),
                timeout=max(0.5, float(timeout_sec)),
            )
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


def _read_wav_pcm(path: Path) -> tuple[np.ndarray, int]:
    """Read an uncompressed PCM WAV file into mono float32 PCM + sample rate."""
    with wave.open(str(path), "rb") as wf:
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        sample_rate = wf.getframerate()
        raw = wf.readframes(wf.getnframes())
    if not raw:
        return np.zeros(0, dtype=np.float32), sample_rate
    if sampwidth == 2:
        data = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    elif sampwidth == 1:
        data = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    else:
        data = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    return data.astype(np.float32, copy=False), int(sample_rate)


def synthesize_windows_offline_pcm(
    text: str,
    language: str = "vi",
    timeout_sec: float = 8.0,
) -> tuple[np.ndarray, int]:
    """Zero-dependency Windows offline TTS fallback via System.Speech -> WAV -> mono float32 PCM."""
    if sys.platform != "win32" or not text.strip():
        return np.zeros(0, dtype=np.float32), 22050

    ps_exe = shutil.which("powershell.exe") or shutil.which("powershell") or "powershell"
    fd, wav_name = tempfile.mkstemp(prefix="agy_offline_tts_", suffix=".wav")
    os.close(fd)
    wav_path = Path(wav_name)

    ps_script = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        "$s.Rate = 1; "
        "$s.SetOutputToWaveFile($env:AGY_TTS_OUT); "
        "$s.Speak($env:AGY_TTS_TEXT); "
        "$s.Dispose();"
    )
    env = os.environ.copy()
    env["AGY_TTS_OUT"] = str(wav_path)
    env["AGY_TTS_TEXT"] = text.strip()
    env["AGY_TTS_LANG"] = language

    try:
        completed = subprocess.run(
            [ps_exe, "-NoProfile", "-Command", ps_script],
            env=env,
            capture_output=True,
            timeout=max(1.0, float(timeout_sec)),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            check=False,
        )
        if completed.returncode != 0 or not wav_path.is_file() or wav_path.stat().st_size <= 44:
            return np.zeros(0, dtype=np.float32), 22050
        return _read_wav_pcm(wav_path)
    except Exception as exc:
        logger.debug("Offline Windows TTS fallback failed: %s", exc)
        return np.zeros(0, dtype=np.float32), 22050
    finally:
        try:
            wav_path.unlink(missing_ok=True)
        except OSError:
            pass


class TTSEngine:
    """In-process edge-tts engine with phonetic normalization and <20ms immediate audio cut."""

    def __init__(
        self,
        config: AppConfig,
        normalizer: PhoneticNormalizer | None = None,
        on_speaking_change: Callable[[bool], None] | None = None,
        on_level: Callable[[float], None] | None = None,
        offline_synth_fn: Callable[[str, str], tuple[np.ndarray, int]] | None = None,
    ) -> None:
        self.config = config
        self.normalizer = normalizer or PhoneticNormalizer()
        self.on_speaking_change = on_speaking_change
        self.on_level = on_level
        self._offline_synth_fn = offline_synth_fn or synthesize_windows_offline_pcm

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._generation = 0
        self._playback_thread: threading.Thread | None = None
        self._is_speaking = False
        self._smoothed_level = 0.0

    def _emit_level(self, level: float) -> None:
        cb = self.on_level
        if cb is not None:
            try:
                cb(max(0.0, min(1.0, float(level))))
            except Exception:
                pass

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
        sanitized = sanitize_for_speech(text, language=self.config.language)
        return self.normalizer.normalize(sanitized, language=self.config.language)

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

    def _write_pcm_to_stream(
        self,
        stream: Any,
        pcm: np.ndarray,
        block_size: int,
        my_generation: int,
    ) -> bool:
        """Write PCM blocks to an open OutputStream with live RMS level emission; returns False if aborted."""
        offset = 0
        total = pcm.shape[0]
        while offset < total:
            if self._stop_event.is_set() or my_generation != self._generation:
                try:
                    stream.abort()
                except Exception:
                    pass
                self._smoothed_level = 0.0
                self._emit_level(0.0)
                return False
            chunk = pcm[offset : offset + block_size]
            if chunk.size > 0 and self.on_level is not None:
                rms = float(np.sqrt(np.mean(np.square(chunk))))
                normalized = min(1.0, rms * 5.0)
                self._smoothed_level = (0.30 * self._smoothed_level) + (0.70 * normalized)
                self._emit_level(self._smoothed_level)
            if chunk.shape[0] < block_size:
                padded = np.zeros(block_size, dtype=np.float32)
                padded[: chunk.shape[0]] = chunk
                chunk = padded
            stream.write(chunk.reshape(-1, 1))
            offset += block_size
        return True

    def _play_pcm_interruptible(
        self,
        pcm: np.ndarray,
        sample_rate: int,
        my_generation: int,
    ) -> None:
        import sounddevice as sd

        if pcm.size == 0 or self._stop_event.is_set() or my_generation != self._generation:
            self._smoothed_level = 0.0
            self._emit_level(0.0)
            return

        block_size = max(512, int(sample_rate * 0.04))  # 40ms chunks for fast stop + ~25Hz lip-sync
        self._smoothed_level = 0.0
        self._set_speaking(True)
        try:
            with sd.OutputStream(
                samplerate=sample_rate,
                channels=1,
                dtype="float32",
                blocksize=block_size,
            ) as stream:
                self._write_pcm_to_stream(stream, pcm, block_size, my_generation)
        finally:
            self._smoothed_level = 0.0
            self._emit_level(0.0)
            self._set_speaking(False)

    def speak(
        self,
        text: str,
        voice: str | None = None,
        blocking: bool = False,
    ) -> bool:
        """Speak text directly in-process via sentence-chunked Producer-Consumer pipeline."""
        if not self.config.tts.enabled:
            return False

        spoken_text = self.normalize_text(text)
        chunks = split_speech_chunks(spoken_text)
        if not chunks:
            return False

        # Cancel any currently playing utterance first
        self.stop_immediately()

        with self._lock:
            self._stop_event.clear()
            self._generation += 1
            my_gen = self._generation

        chosen_voice = voice or self.config.active_voice
        fallback_voices = self._fallback_voices(chosen_voice)
        pcm_queue: queue.Queue[tuple[np.ndarray, int] | None] = queue.Queue(maxsize=2)
        prefetch_slots = threading.Semaphore(2)

        def _is_cancelled() -> bool:
            return self._stop_event.is_set() or my_gen != self._generation

        def _put_with_cancel(item: tuple[np.ndarray, int] | None) -> bool:
            while True:
                if item is not None and _is_cancelled():
                    return False
                try:
                    pcm_queue.put(item, timeout=0.05)
                    return True
                except queue.Full:
                    if _is_cancelled():
                        if item is None:
                            try:
                                pcm_queue.get_nowait()
                            except queue.Empty:
                                pass
                        else:
                            return False

        def _producer() -> None:
            loop = asyncio.new_event_loop()
            try:
                for chunk_text in chunks:
                    # Acquire a prefetch slot before synthesizing (max 2 chunks ahead)
                    acquired = False
                    while not acquired:
                        if _is_cancelled():
                            return
                        acquired = prefetch_slots.acquire(timeout=0.05)

                    if _is_cancelled():
                        prefetch_slots.release()
                        return

                    try:
                        mp3_bytes = loop.run_until_complete(
                            synthesize_edge_tts_bytes(
                                text=chunk_text,
                                voice=chosen_voice,
                                rate=self.config.tts.rate,
                                volume=self.config.tts.volume,
                                fallback_voices=fallback_voices,
                            )
                        )
                        if _is_cancelled():
                            prefetch_slots.release()
                            return
                        pcm, sample_rate = decode_mp3_bytes_to_pcm(mp3_bytes)
                    except Exception as exc:
                        if self.config.tts.offline_fallback and not _is_cancelled():
                            logger.warning(
                                "edge-tts failed (%s) — falling back to offline Windows TTS.",
                                exc,
                            )
                            try:
                                pcm, sample_rate = self._offline_synth_fn(
                                    chunk_text,
                                    self.config.language,
                                )
                            except Exception as offline_exc:
                                prefetch_slots.release()
                                logger.warning("Offline TTS fallback failed: %s", offline_exc)
                                continue
                            if pcm.size == 0 or _is_cancelled():
                                prefetch_slots.release()
                                continue
                        else:
                            prefetch_slots.release()
                            logger.warning("TTS chunk synthesis failed: %s", exc)
                            continue

                    if not _put_with_cancel((pcm, sample_rate)):
                        prefetch_slots.release()
                        return
            finally:
                _put_with_cancel(None)
                loop.close()

        def _consumer() -> None:
            import sounddevice as sd

            producer_thread = threading.Thread(
                target=_producer,
                name="agy-tts-producer",
                daemon=True,
            )
            producer_thread.start()

            stream: Any = None
            stream_rate: int | None = None
            stream_block_size = 1024
            try:
                while True:
                    if _is_cancelled():
                        break
                    try:
                        item = pcm_queue.get(timeout=0.05)
                    except queue.Empty:
                        continue

                    if item is None:
                        break

                    pcm, sample_rate = item
                    prefetch_slots.release()

                    if pcm.size == 0 or _is_cancelled():
                        continue

                    # Reuse open OutputStream across consecutive chunks with identical sample_rate
                    if stream is None or stream_rate != sample_rate:
                        if stream is not None:
                            try:
                                stream.stop()
                                stream.close()
                            except Exception:
                                pass
                        stream_rate = sample_rate
                        stream_block_size = max(512, int(sample_rate * 0.04))
                        stream = sd.OutputStream(
                            samplerate=sample_rate,
                            channels=1,
                            dtype="float32",
                            blocksize=stream_block_size,
                        )
                        stream.start()
                        self._set_speaking(True)

                    if not self._write_pcm_to_stream(stream, pcm, stream_block_size, my_gen):
                        break
            except Exception as exc:
                logger.warning("TTS playback failed: %s", exc)
            finally:
                if stream is not None:
                    try:
                        if _is_cancelled():
                            stream.abort()
                        else:
                            stream.stop()
                        stream.close()
                    except Exception:
                        pass
                self._smoothed_level = 0.0
                self._emit_level(0.0)
                self._set_speaking(False)
                producer_thread.join(timeout=0.5)

        if blocking:
            _consumer()
            return True

        thread = threading.Thread(target=_consumer, name="agy-tts-playback", daemon=True)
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
        self._smoothed_level = 0.0
        self._emit_level(0.0)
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
