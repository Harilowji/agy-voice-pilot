"""Local STT (faster-whisper CUDA/CPU + hallucination filter + sounddevice) & interruptible edge-tts."""

from __future__ import annotations

import asyncio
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
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import av
import edge_tts
import numpy as np

from .config import AppConfig

logger = logging.getLogger(__name__)

_DLL_DIR_HANDLES: list[Any] = []
DEFAULT_PHONETICS_PATH = Path(__file__).resolve().parent / "assets" / "tts_phonetics.json"

_NORM_HALLUCINATION_RE = re.compile(r"[^\w\sÀ-ỹ]", re.UNICODE)

_PHANTOM_EXACT_PHRASES: frozenset[str] = frozenset(
    {
        "cảm ơn các bạn đã xem video",
        "cảm ơn các bạn đã xem",
        "cảm ơn các bạn đã theo dõi",
        "cảm ơn các bạn đã lắng nghe",
        "cảm ơn đã xem video",
        "cảm ơn đã xem",
        "cảm ơn vì đã xem",
        "hãy đăng ký kênh",
        "nhớ đăng ký kênh",
        "đăng ký kênh để không bỏ lỡ",
        "hãy subscribe cho kênh",
        "hẹn gặp lại các bạn",
        "hẹn gặp lại ở video tiếp theo",
        "chào mừng các bạn đã đến với kênh",
        "thank you for watching",
        "thanks for watching",
        "thank you very much for watching",
        "thanks for watching my video",
        "please subscribe",
        "like and subscribe",
        "subscribe to my channel",
        "subscribe to our channel",
        "amara org",
        "mbc",
        "bye bye",
    }
)

_PHANTOM_PREFIXES: tuple[str, ...] = (
    "cảm ơn các bạn đã xem video",
    "hãy đăng ký kênh",
    "phụ đề bởi",
    "vietsub bởi",
    "biên dịch bởi",
    "thank you for watching",
    "thanks for watching",
    "subtitles by",
    "translated by",
    "transcribed by",
    "captioned by",
)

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


@dataclass(frozen=True)
class TranscriptionResult:
    text: str
    avg_logprob: float = 0.0
    no_speech_prob: float = 0.0
    duration_sec: float = 0.0
    elapsed_ms: float = 0.0
    filtered_reason: str | None = None


def _has_repetition_loop(tokens: list[str]) -> bool:
    """Detect degenerate Whisper loops where a 1-word or 2-word unit repeats >= 4 times."""
    if len(tokens) < 4:
        return False
    run = 1
    for i in range(1, len(tokens)):
        if tokens[i] == tokens[i - 1]:
            run += 1
            if run >= 4:
                return True
        else:
            run = 1
    if len(tokens) >= 8:
        for start in range(len(tokens) - 7):
            pair = (tokens[start], tokens[start + 1])
            repeats = 1
            idx = start + 2
            while idx + 1 < len(tokens) and (tokens[idx], tokens[idx + 1]) == pair:
                repeats += 1
                if repeats >= 4:
                    return True
                idx += 2
    return False


def filter_whisper_hallucination(
    text: str,
    avg_logprob: float = 0.0,
    no_speech_prob: float = 0.0,
    audio_rms: float = 0.05,
) -> tuple[str, str | None]:
    """Filter phantom Whisper captions, silent noise hallucinations, and repetition loops."""
    stripped = (text or "").strip()
    if not stripped:
        return "", "empty"

    norm = re.sub(r"\s+", " ", _NORM_HALLUCINATION_RE.sub(" ", stripped.lower())).strip()
    if not norm:
        return "", "punctuation_only"

    if norm in _PHANTOM_EXACT_PHRASES or any(norm.startswith(p) for p in _PHANTOM_PREFIXES):
        return "", "phantom_phrase"
    for phrase in _PHANTOM_EXACT_PHRASES:
        if len(phrase) >= 14 and phrase in norm and len(norm) <= len(phrase) + 18:
            return "", "phantom_phrase"

    if float(no_speech_prob) >= 0.78 and float(audio_rms) < 0.012:
        return "", "low_energy_no_speech"

    tokens = norm.split()
    if _has_repetition_loop(tokens):
        return "", "repetition_loop"

    if len(tokens) == 1 and float(avg_logprob) < -1.25 and float(no_speech_prob) >= 0.65:
        return "", "low_confidence_stray"

    return stripped, None


def _register_nvidia_dll_dirs() -> list[Path]:
    """Register bundled nvidia-cublas / nvidia-cudnn / nvrtc DLL folders on Windows."""
    added: list[Path] = []
    if sys.platform != "win32":
        return added

    import ctypes

    current_path = os.environ.get("PATH", "")
    path_parts = [p for p in current_path.split(os.pathsep) if p]
    path_lower = {p.lower() for p in path_parts}

    for base in sys.path:
        if not base:
            continue
        nvidia_root = Path(base) / "nvidia"
        if not nvidia_root.is_dir():
            continue
        for sub in ("cublas", "cudnn", "cuda_nvrtc", "cuda_runtime"):
            bin_dir = nvidia_root / sub / "bin"
            if bin_dir.is_dir():
                bin_str = str(bin_dir)
                if hasattr(os, "add_dll_directory"):
                    try:
                        _DLL_DIR_HANDLES.append(os.add_dll_directory(bin_str))
                    except OSError:
                        pass
                if bin_str.lower() not in path_lower:
                    path_parts.insert(0, bin_str)
                    path_lower.add(bin_str.lower())
                added.append(bin_dir)

    if added:
        os.environ["PATH"] = os.pathsep.join(path_parts)
        for bin_dir in added:
            for dll_name in (
                "cublasLt64_12.dll",
                "cublas64_12.dll",
                "cudnn64_9.dll",
                "cudnn_ops64_9.dll",
            ):
                dll_path = bin_dir / dll_name
                if dll_path.is_file():
                    try:
                        ctypes.WinDLL(str(dll_path))
                    except OSError:
                        pass
    return added


def _detect_cuda_device_count() -> int:
    try:
        import ctranslate2

        return int(ctranslate2.get_cuda_device_count())
    except Exception:
        return 0


def read_wav_to_float32(path: Path, target_rate: int = 16000) -> np.ndarray:
    """Decode an uncompressed PCM WAV file directly to mono float32."""
    with wave.open(str(path), "rb") as wav_file:
        channels = wav_file.getnchannels()
        sampwidth = wav_file.getsampwidth()
        framerate = wav_file.getframerate()
        raw = wav_file.readframes(wav_file.getnframes())

    if not raw:
        return np.zeros(0, dtype=np.float32)

    if sampwidth == 2:
        data = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    elif sampwidth == 4:
        data = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
    elif sampwidth == 1:
        data = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    else:
        raise ValueError(f"Unsupported WAV sample width: {sampwidth} bytes")

    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)

    if framerate != target_rate and data.size > 1:
        new_len = max(1, int(round(data.size * target_rate / framerate)))
        old_idx = np.linspace(0.0, 1.0, num=data.size, endpoint=False)
        new_idx = np.linspace(0.0, 1.0, num=new_len, endpoint=False)
        data = np.interp(new_idx, old_idx, data).astype(np.float32)

    return data.astype(np.float32, copy=False)


class WhisperSTTEngine:
    """Wrapper around faster-whisper with automatic CUDA float16 -> CPU int8 fallback."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._model: Any = None
        self._lock = threading.Lock()
        self.active_device: str = "unloaded"
        self.active_compute_type: str = "unloaded"
        self.fallback_reason: str | None = None
        self.last_result: TranscriptionResult | None = None

    @property
    def is_loaded(self) -> bool:
        return self._model is not None

    @property
    def backend_label(self) -> str:
        return f"{self.active_device}/{self.active_compute_type}"

    def _build_model(self, device: str, compute_type: str) -> Any:
        model_dir = self.config.whisper_model_dir
        model_dir.mkdir(parents=True, exist_ok=True)
        os.environ.setdefault("HF_HOME", str(model_dir))
        os.environ.setdefault("HF_XET_CACHE", str(model_dir / "_xet_cache"))
        os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

        from faster_whisper import WhisperModel

        return WhisperModel(
            self.config.stt.model_size,
            device=device,
            compute_type=compute_type,
            download_root=str(model_dir),
        )

    def _warmup_probe(self, model: Any) -> None:
        probe_audio = np.zeros(int(self.config.stt.sample_rate * 0.25), dtype=np.float32)
        segments, _ = model.transcribe(
            probe_audio,
            language=self.config.language,
            beam_size=1,
            vad_filter=False,
        )
        for _ in segments:
            break

    def load(self) -> str:
        """Load Whisper preferring CUDA float16, falling back smoothly to CPU int8."""
        with self._lock:
            if self._model is not None:
                return self.backend_label

            _register_nvidia_dll_dirs()
            requested = self.config.stt.device.strip().lower()
            if requested in {"auto", "cuda"}:
                if _detect_cuda_device_count() > 0:
                    try:
                        model = self._build_model("cuda", self.config.stt.compute_type_cuda)
                        self._warmup_probe(model)
                        self._model = model
                        self.active_device = "cuda"
                        self.active_compute_type = self.config.stt.compute_type_cuda
                        self.fallback_reason = None
                        logger.info("Loaded faster-whisper on %s", self.backend_label)
                        return self.backend_label
                    except Exception as exc:
                        self.fallback_reason = f"CUDA init/probe failed: {exc}"
                        logger.warning(
                            "%s — falling back to CPU (%s).",
                            self.fallback_reason,
                            self.config.stt.compute_type_cpu,
                        )
                else:
                    self.fallback_reason = "No CUDA device detected"

            model = self._build_model("cpu", self.config.stt.compute_type_cpu)
            self._model = model
            self.active_device = "cpu"
            self.active_compute_type = self.config.stt.compute_type_cpu
            logger.info("Loaded faster-whisper on %s", self.backend_label)
            return self.backend_label

    def _run_transcribe_raw(
        self,
        audio: np.ndarray | str,
        language: str | None = None,
        initial_prompt: str | None = None,
        vad_filter: bool | None = None,
    ) -> tuple[str, float, float]:
        lang = language or self.config.language
        prompt = self.config.active_initial_prompt if initial_prompt is None else initial_prompt
        use_vad = self.config.stt.vad_filter if vad_filter is None else vad_filter
        segments, _ = self._model.transcribe(
            audio,
            language=lang,
            beam_size=self.config.stt.beam_size,
            vad_filter=use_vad,
            initial_prompt=prompt or None,
        )
        parts: list[str] = []
        logprobs: list[float] = []
        no_speech_probs: list[float] = []
        for seg in segments:
            seg_text = getattr(seg, "text", "") or ""
            if seg_text.strip():
                parts.append(seg_text.strip())
            lp = getattr(seg, "avg_logprob", None)
            if lp is not None:
                logprobs.append(float(lp))
            nsp = getattr(seg, "no_speech_prob", None)
            if nsp is not None:
                no_speech_probs.append(float(nsp))

        raw_text = " ".join(parts).strip()
        avg_lp = sum(logprobs) / len(logprobs) if logprobs else 0.0
        avg_nsp = sum(no_speech_probs) / len(no_speech_probs) if no_speech_probs else 0.0
        return raw_text, avg_lp, avg_nsp

    def transcribe_with_metadata(
        self,
        audio: np.ndarray | str | Path,
        language: str | None = None,
        initial_prompt: str | None = None,
        vad_filter: bool | None = None,
    ) -> TranscriptionResult:
        started = time.perf_counter()
        if not self.is_loaded:
            self.load()

        audio_input: np.ndarray | str
        audio_rms = 0.05
        duration_sec = 0.0

        if isinstance(audio, (Path, str)) and str(audio).lower().endswith(".wav"):
            arr = read_wav_to_float32(Path(audio), target_rate=self.config.stt.sample_rate)
            if arr.size == 0:
                return TranscriptionResult(
                    text="", elapsed_ms=(time.perf_counter() - started) * 1000.0
                )
            audio_input = arr
            audio_rms = float(np.sqrt(np.mean(np.square(arr))))
            duration_sec = float(arr.size) / float(self.config.stt.sample_rate)
        elif isinstance(audio, Path):
            audio_input = str(audio)
        elif isinstance(audio, np.ndarray):
            arr = np.asarray(audio, dtype=np.float32).reshape(-1)
            if arr.size == 0:
                return TranscriptionResult(
                    text="", elapsed_ms=(time.perf_counter() - started) * 1000.0
                )
            audio_input = arr
            audio_rms = float(np.sqrt(np.mean(np.square(arr))))
            duration_sec = float(arr.size) / float(self.config.stt.sample_rate)
        else:
            audio_input = audio

        with self._lock:
            try:
                raw_text, avg_lp, avg_nsp = self._run_transcribe_raw(
                    audio_input,
                    language=language,
                    initial_prompt=initial_prompt,
                    vad_filter=vad_filter,
                )
            except Exception as exc:
                if self.active_device == "cuda":
                    self.fallback_reason = f"Runtime CUDA error: {exc}"
                    logger.warning("%s — switching to CPU and retrying.", self.fallback_reason)
                    self._model = self._build_model("cpu", self.config.stt.compute_type_cpu)
                    self.active_device = "cpu"
                    self.active_compute_type = self.config.stt.compute_type_cpu
                    raw_text, avg_lp, avg_nsp = self._run_transcribe_raw(
                        audio_input,
                        language=language,
                        initial_prompt=initial_prompt,
                        vad_filter=vad_filter,
                    )
                else:
                    raise

        filtered_text, filtered_reason = filter_whisper_hallucination(
            raw_text,
            avg_logprob=avg_lp,
            no_speech_prob=avg_nsp,
            audio_rms=audio_rms,
        )
        result = TranscriptionResult(
            text=filtered_text,
            avg_logprob=avg_lp,
            no_speech_prob=avg_nsp,
            duration_sec=duration_sec,
            elapsed_ms=(time.perf_counter() - started) * 1000.0,
            filtered_reason=filtered_reason,
        )
        self.last_result = result
        return result

    def transcribe(
        self,
        audio: np.ndarray | str | Path,
        language: str | None = None,
        initial_prompt: str | None = None,
        vad_filter: bool | None = None,
    ) -> str:
        return self.transcribe_with_metadata(
            audio,
            language=language,
            initial_prompt=initial_prompt,
            vad_filter=vad_filter,
        ).text


class AudioRecorder:
    """Safe sounddevice microphone recorder with live RMS callback and instant abort."""

    def __init__(
        self,
        sample_rate: int = 16000,
        max_duration_sec: float = 60.0,
        on_level: Callable[[float], None] | None = None,
        input_device: int | str | None = None,
    ) -> None:
        self.sample_rate = sample_rate
        self.max_duration_sec = max(1.0, float(max_duration_sec))
        self._max_samples = max(1, int(self.sample_rate * self.max_duration_sec))
        self._on_level = on_level
        self._input_device: int | str | None = input_device
        self._lock = threading.Lock()
        self._chunks: list[np.ndarray] = []
        self._collected_samples = 0
        self._smoothed_level = 0.0
        self._stream: Any = None
        self._recording = False
        self._starting = False
        self._aborted = False

    @property
    def is_recording(self) -> bool:
        with self._lock:
            return self._recording

    def _emit_level(self, level: float) -> None:
        cb = self._on_level
        if cb is not None:
            try:
                cb(max(0.0, min(1.0, float(level))))
            except Exception:
                pass

    def _open_input_stream(self, sd_module: Any, callback: Callable[..., Any]) -> Any:
        with self._lock:
            chosen = self._input_device

        kwargs: dict[str, Any] = {
            "samplerate": self.sample_rate,
            "channels": 1,
            "dtype": "float32",
            "callback": callback,
        }
        if chosen is not None:
            stream: Any = None
            try:
                stream = sd_module.InputStream(device=chosen, **kwargs)
                stream.start()
                return stream
            except Exception as exc:
                if stream is not None:
                    for fn in (stream.abort, stream.close):
                        try:
                            fn()
                        except Exception:
                            pass
                logger.warning("Configured mic %r unavailable (%s) — using default.", chosen, exc)
                with self._lock:
                    if self._input_device == chosen:
                        self._input_device = None

        stream = sd_module.InputStream(**kwargs)
        stream.start()
        return stream

    def start(self) -> bool:
        import sounddevice as sd

        with self._lock:
            if self._recording or self._starting:
                return False
            self._starting = True
            self._chunks = []
            self._collected_samples = 0
            self._smoothed_level = 0.0
            self._aborted = False

        def _callback(indata: np.ndarray, frames: int, time_info: Any, status: Any) -> None:
            del frames, time_info, status
            level_to_emit: float | None = None
            with self._lock:
                if (self._recording or self._starting) and not self._aborted:
                    mono = indata[:, 0]
                    if self._collected_samples < self._max_samples:
                        remaining = self._max_samples - self._collected_samples
                        clipped = mono[:remaining].copy()
                        if clipped.size > 0:
                            self._chunks.append(clipped)
                            self._collected_samples += int(clipped.size)
                    if mono.size > 0:
                        rms = float(np.sqrt(np.mean(np.square(mono))))
                        normalized = min(1.0, rms * 5.0)
                        self._smoothed_level = (0.35 * self._smoothed_level) + (0.65 * normalized)
                        level_to_emit = self._smoothed_level
            if level_to_emit is not None:
                self._emit_level(level_to_emit)

        stream: Any = None
        try:
            stream = self._open_input_stream(sd, _callback)
        except Exception:
            if stream is not None:
                for fn in (stream.abort, stream.close):
                    try:
                        fn()
                    except Exception:
                        pass
            with self._lock:
                self._stream = None
                self._starting = False
                self._recording = False
                self._chunks = []
                self._collected_samples = 0
                self._smoothed_level = 0.0
            self._emit_level(0.0)
            raise

        abort_now = False
        with self._lock:
            if self._aborted:
                self._starting = False
                self._recording = False
                self._stream = None
                abort_now = True
            else:
                self._stream = stream
                self._recording = True
                self._starting = False

        if abort_now:
            for fn in (stream.abort, stream.close):
                try:
                    fn()
                except Exception:
                    pass
            self._emit_level(0.0)
            return False

        return True

    def stop(self) -> np.ndarray:
        with self._lock:
            stream = self._stream
            self._stream = None
            was_aborted = self._aborted
            self._recording = False
            self._starting = False
            chunks = list(self._chunks)
            self._chunks = []
            self._collected_samples = 0
            self._smoothed_level = 0.0

        if stream is not None:
            for fn in (stream.stop, stream.close):
                try:
                    fn()
                except Exception:
                    pass

        self._emit_level(0.0)
        if was_aborted or not chunks:
            return np.zeros(0, dtype=np.float32)
        return np.concatenate(chunks).astype(np.float32, copy=False)

    def abort(self) -> None:
        with self._lock:
            self._aborted = True
            self._recording = False
            self._starting = False
            self._chunks = []
            self._collected_samples = 0
            self._smoothed_level = 0.0
            stream = self._stream
            self._stream = None

        if stream is not None:
            for fn in (stream.abort, stream.close):
                try:
                    fn()
                except Exception:
                    pass
        self._emit_level(0.0)


def sanitize_for_speech(text: str, language: str = "vi") -> str:
    """Strip tracebacks, fenced code blocks, and raw URLs for natural speech."""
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
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in cleaned.splitlines()]
    return "\n".join(line for line in lines if line).strip()


def _split_long_segment(segment: str, limit: int) -> list[str]:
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
            word_buf = ""
            for word in clause.split():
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
    """Split text into fast-start speech chunks."""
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
    pending = list(raw_units)
    while pending:
        unit = pending.pop(0)
        limit = first_limit if not chunks else rest_limit
        if len(unit) > limit:
            sub_parts = _split_long_segment(unit, limit)
            for rem in reversed(sub_parts[1:]):
                pending.insert(0, rem)
            unit = sub_parts[0]

        if not chunks:
            chunks.append(unit)
            continue

        prev_limit = first_limit if len(chunks) == 1 else rest_limit
        prev = chunks[-1]
        combined = f"{prev} {unit}"
        if (len(prev) < min_merge or len(unit) < min_merge) and len(combined) <= prev_limit:
            chunks[-1] = combined
        else:
            chunks.append(unit)
    return chunks


class PhoneticNormalizer:
    """Normalize tech acronyms and markdown noise for natural TTS playback."""

    def __init__(
        self,
        phonetics_path: Path | None = None,
        mapping: dict[str, dict[str, str]] | None = None,
    ) -> None:
        if mapping is not None:
            self._mapping = mapping
        else:
            path = phonetics_path or DEFAULT_PHONETICS_PATH
            if path.is_file():
                self._mapping = json.loads(path.read_text(encoding="utf-8"))
            else:
                self._mapping = {}

        self._compiled: dict[str, list[tuple[re.Pattern[str], str]]] = {}
        for lang, terms in self._mapping.items():
            ordered = sorted(terms.items(), key=lambda kv: len(kv[0]), reverse=True)
            self._compiled[lang.lower()] = [
                (
                    re.compile(rf"(?<![A-Za-z0-9_]){re.escape(term)}(?![A-Za-z0-9_])"),
                    spoken,
                )
                for term, spoken in ordered
            ]

    def normalize(self, text: str, language: str = "vi") -> str:
        cleaned = text.strip()
        if not cleaned:
            return ""
        cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned)
        cleaned = re.sub(r"[`*_~#>]+", " ", cleaned)
        lines = [re.sub(r"[ \t]+", " ", line).strip() for line in cleaned.splitlines()]
        cleaned = "\n".join(line for line in lines if line)

        lang_key = "en" if language.lower().startswith("en") else "vi"
        for pattern, replacement in self._compiled.get(lang_key, ()):
            cleaned = pattern.sub(replacement, cleaned)

        final_lines = [re.sub(r"[ \t]+", " ", line).strip() for line in cleaned.splitlines()]
        return "\n".join(line for line in final_lines if line).strip()


def decode_mp3_bytes_to_pcm(mp3_bytes: bytes) -> tuple[np.ndarray, int]:
    """Decode MP3 bytes strictly in-process via PyAV to mono float32 PCM."""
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
            resampled = resampler.resample(frame)
            if not isinstance(resampled, list):
                resampled = [resampled]
            for rframe in resampled:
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
    """Synthesize speech with edge-tts into in-memory MP3 bytes."""
    candidates: list[tuple[str, str]] = [(voice, rate) for _ in range(max(1, max_attempts))]
    for alt in fallback_voices:
        if alt and alt != voice:
            candidates.append((alt, "+0%"))

    async def _stream_once(cand_voice: str, cand_rate: str) -> bytes:
        communicator = edge_tts.Communicate(
            text=text, voice=cand_voice, rate=cand_rate, volume=volume
        )
        buf = bytearray()
        async for chunk in communicator.stream():
            if chunk.get("type") == "audio" and chunk.get("data"):
                buf.extend(chunk["data"])
        if buf:
            return bytes(buf)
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
                await asyncio.sleep(0.35 * idx)
    assert last_error is not None
    raise last_error


def _read_wav_pcm(path: Path) -> tuple[np.ndarray, int]:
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
    """Optional offline Windows System.Speech fallback."""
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
    except Exception:
        return np.zeros(0, dtype=np.float32), 22050
    finally:
        try:
            wav_path.unlink(missing_ok=True)
        except OSError:
            pass


class TTSEngine:
    """Optional interruptible edge-tts engine with <20ms immediate stop."""

    def __init__(
        self,
        config: AppConfig,
        normalizer: PhoneticNormalizer | None = None,
        on_speaking_change: Callable[[bool], None] | None = None,
        offline_synth_fn: Callable[[str, str], tuple[np.ndarray, int]] | None = None,
    ) -> None:
        self.config = config
        self.normalizer = normalizer or PhoneticNormalizer()
        self.on_speaking_change = on_speaking_change
        self._offline_synth_fn = offline_synth_fn or synthesize_windows_offline_pcm

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._generation = 0
        self._active_stream: Any = None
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
        sanitized = sanitize_for_speech(text, language=self.config.language)
        return self.normalizer.normalize(sanitized, language=self.config.language)

    def _fallback_voices(self, chosen_voice: str) -> tuple[str, ...]:
        alts: list[str] = []
        if not self.config.language.lower().startswith("en"):
            for candidate in (self.config.tts.voice_vi_alt, self.config.tts.voice_vi):
                if candidate and candidate != chosen_voice and candidate not in alts:
                    alts.append(candidate)
        return tuple(alts)

    def _write_pcm_to_stream(
        self,
        stream: Any,
        pcm: np.ndarray,
        block_size: int,
        my_generation: int,
    ) -> bool:
        offset = 0
        total = pcm.shape[0]
        while offset < total:
            if self._stop_event.is_set() or my_generation != self._generation:
                try:
                    stream.abort()
                except Exception:
                    pass
                return False
            chunk = pcm[offset : offset + block_size]
            if chunk.shape[0] < block_size:
                padded = np.zeros(block_size, dtype=np.float32)
                padded[: chunk.shape[0]] = chunk
                chunk = padded
            stream.write(chunk.reshape(-1, 1))
            offset += block_size
        return True

    def speak(
        self,
        text: str,
        voice: str | None = None,
        blocking: bool = False,
    ) -> bool:
        if not self.config.tts.enabled:
            return False

        spoken_text = self.normalize_text(text)
        chunks = split_speech_chunks(spoken_text)
        if not chunks:
            return False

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
                    pcm_queue.put(item, timeout=0.02)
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
                    acquired = False
                    while not acquired:
                        if _is_cancelled():
                            return
                        acquired = prefetch_slots.acquire(timeout=0.02)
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
                            try:
                                pcm, sample_rate = self._offline_synth_fn(
                                    chunk_text, self.config.language
                                )
                            except Exception:
                                prefetch_slots.release()
                                continue
                            if pcm.size == 0 or _is_cancelled():
                                prefetch_slots.release()
                                continue
                        else:
                            prefetch_slots.release()
                            logger.warning("TTS synthesis failed: %s", exc)
                            continue
                    if not _put_with_cancel((pcm, sample_rate)):
                        prefetch_slots.release()
                        return
            finally:
                _put_with_cancel(None)
                loop.close()

        def _consumer() -> None:
            import sounddevice as sd

            producer = threading.Thread(target=_producer, name="agy-tts-producer", daemon=True)
            producer.start()

            stream: Any = None
            stream_rate: int | None = None
            block_size = 384
            try:
                while not _is_cancelled():
                    try:
                        item = pcm_queue.get(timeout=0.02)
                    except queue.Empty:
                        continue
                    if item is None:
                        break
                    pcm, sample_rate = item
                    prefetch_slots.release()
                    if pcm.size == 0 or _is_cancelled():
                        continue

                    if stream is None or stream_rate != sample_rate:
                        if stream is not None:
                            for fn in (stream.stop, stream.close):
                                try:
                                    fn()
                                except Exception:
                                    pass
                        stream_rate = sample_rate
                        block_size = max(256, int(sample_rate * 0.015))  # ~15ms for <20ms stop
                        stream = sd.OutputStream(
                            samplerate=sample_rate,
                            channels=1,
                            dtype="float32",
                            blocksize=block_size,
                        )
                        with self._lock:
                            self._active_stream = stream
                        stream.start()
                        self._set_speaking(True)

                    if not self._write_pcm_to_stream(stream, pcm, block_size, my_gen):
                        break
            except Exception as exc:
                logger.warning("TTS playback failed: %s", exc)
            finally:
                with self._lock:
                    if self._active_stream is stream:
                        self._active_stream = None
                if stream is not None:
                    try:
                        if _is_cancelled():
                            stream.abort()
                        else:
                            stream.stop()
                        stream.close()
                    except Exception:
                        pass
                self._set_speaking(False)
                producer.join(timeout=0.3)

        if blocking:
            _consumer()
            return True

        thread = threading.Thread(target=_consumer, name="agy-tts-playback", daemon=True)
        with self._lock:
            self._playback_thread = thread
        thread.start()
        return True

    def stop_immediately(self) -> None:
        """Immediately cut active TTS audio output (<20ms)."""
        with self._lock:
            self._generation += 1
            self._stop_event.set()
            stream = self._active_stream
            self._active_stream = None

        if stream is not None:
            try:
                stream.abort()
            except Exception:
                pass
        try:
            import sounddevice as sd

            sd.stop()
        except Exception:
            pass
        self._set_speaking(False)
