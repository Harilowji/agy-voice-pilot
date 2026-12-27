"""Local Speech-to-Text engine powered by faster-whisper with automatic CUDA -> CPU int8 fallback."""

from __future__ import annotations

import logging
import os
import re
import sys
import threading
import time
import wave
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from .config import AppConfig
from .post_processor import (
    WorkspaceGlossaryCache,
    build_whisper_initial_prompt,
    merge_domain_glossary,
)

logger = logging.getLogger(__name__)


_DLL_DIR_HANDLES: list[Any] = []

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


@dataclass(frozen=True)
class TranscriptionResult:
    text: str
    avg_logprob: float = 0.0
    no_speech_prob: float = 0.0
    duration_sec: float = 0.0
    elapsed_ms: float = 0.0
    filtered_reason: str | None = None


def _has_repetition_loop(tokens: list[str]) -> bool:
    """Detect degenerate Whisper loops where a 1-word or 2-word unit repeats >= 4 times in a row."""
    if len(tokens) < 4:
        return False
    # 1-word consecutive repeat >= 4
    run = 1
    for i in range(1, len(tokens)):
        if tokens[i] == tokens[i - 1]:
            run += 1
            if run >= 4:
                return True
        else:
            run = 1
    # 2-word consecutive repeat >= 4 (8+ tokens)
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

    # 1. Known VI/EN phantom subtitle / YouTube outro hallucinations
    if norm in _PHANTOM_EXACT_PHRASES or any(norm.startswith(p) for p in _PHANTOM_PREFIXES):
        return "", "phantom_phrase"
    for phrase in _PHANTOM_EXACT_PHRASES:
        if len(phrase) >= 14 and phrase in norm and len(norm) <= len(phrase) + 18:
            return "", "phantom_phrase"

    # 2. High no-speech probability combined with low audio RMS energy
    if float(no_speech_prob) >= 0.78 and float(audio_rms) < 0.012:
        return "", "low_energy_no_speech"

    # 3. Degenerate token repetition loops
    tokens = norm.split()
    if _has_repetition_loop(tokens):
        return "", "repetition_loop"

    # 4. Ultra-low confidence single stray filler token on near-silence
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
        # Preload core cuBLAS / cuDNN DLLs so CTranslate2's LoadLibrary resolves them immediately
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
    """Return number of CUDA devices visible to ctranslate2, or 0 if unavailable."""
    try:
        import ctranslate2

        return int(ctranslate2.get_cuda_device_count())
    except Exception:
        return 0


class WhisperSTTEngine:
    """Wrapper around faster-whisper with resilient CUDA float16 -> CPU int8 fallback."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._model: Any = None
        self._lock = threading.Lock()
        self.active_device: str = "unloaded"
        self.active_compute_type: str = "unloaded"
        self.fallback_reason: str | None = None
        self._glossary_cache = WorkspaceGlossaryCache(ttl_sec=60.0)
        self._workspace_dir: Path | None = None
        self._open_window_stems: tuple[str, ...] = ()
        self.last_result: TranscriptionResult | None = None

    def set_workspace_dir(self, workspace_dir: Path | None) -> None:
        self._workspace_dir = workspace_dir
        self._glossary_cache.invalidate()

    def set_open_window_stems(self, stems: Sequence[str]) -> None:
        self._open_window_stems = tuple(stems)

    def get_merged_glossary(
        self,
        workspace_dir: Path | None = None,
        open_window_stems: Sequence[str] = (),
    ) -> list[str]:
        target_ws = workspace_dir if workspace_dir is not None else self._workspace_dir
        ws_terms = (
            self._glossary_cache.get(target_ws, max_terms=32) if target_ws is not None else []
        )
        stems = open_window_stems if open_window_stems else self._open_window_stems
        return merge_domain_glossary(
            self.config.post_process.glossary,
            open_window_stems=stems,
            workspace_terms=ws_terms,
            max_terms=45,
        )

    @property
    def is_loaded(self) -> bool:
        return self._model is not None

    @property
    def backend_label(self) -> str:
        return f"{self.active_device}/{self.active_compute_type}"

    def _build_model(self, device: str, compute_type: str) -> Any:
        model_dir = self.config.paths.whisper_model_dir
        model_dir.mkdir(parents=True, exist_ok=True)
        # Keep HuggingFace & hf-xet caches strictly inside configured whisper_model_dir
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
        """Execute a short silent probe to catch lazy CUDA DLL load errors early."""
        probe_audio = np.zeros(int(self.config.stt.sample_rate * 0.25), dtype=np.float32)
        segments, _ = model.transcribe(
            probe_audio,
            language=self.config.language,
            beam_size=1,
            vad_filter=False,
        )
        # Consume generator to force encoder/decoder execution
        for _ in segments:
            break

    def load(self) -> str:
        """Load Whisper model preferring CUDA float16, falling back smoothly to CPU int8."""
        with self._lock:
            if self._model is not None:
                return self.backend_label

            _register_nvidia_dll_dirs()
            requested = self.config.stt.device.strip().lower()
            try_cuda = requested in {"auto", "cuda"}

            if try_cuda:
                cuda_count = _detect_cuda_device_count()
                if cuda_count > 0:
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
                            "%s — falling back cleanly to CPU (%s).",
                            self.fallback_reason,
                            self.config.stt.compute_type_cpu,
                        )
                else:
                    self.fallback_reason = "No CUDA device detected by ctranslate2"
                    logger.info(
                        "%s — using CPU (%s).",
                        self.fallback_reason,
                        self.config.stt.compute_type_cpu,
                    )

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
        workspace_dir: Path | None = None,
        open_window_stems: Sequence[str] = (),
    ) -> tuple[str, float, float]:
        lang = language or self.config.language
        if initial_prompt is None:
            base_prompt = self.config.stt.initial_prompt or self.config.active_initial_prompt
            merged_glossary = self.get_merged_glossary(
                workspace_dir=workspace_dir,
                open_window_stems=open_window_stems,
            )
            prompt = build_whisper_initial_prompt(base_prompt, merged_glossary)
        else:
            prompt = initial_prompt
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
        workspace_dir: Path | None = None,
        open_window_stems: Sequence[str] = (),
    ) -> TranscriptionResult:
        """Transcribe audio and return structured metadata with hallucination filtering."""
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
                    workspace_dir=workspace_dir,
                    open_window_stems=open_window_stems,
                )
            except Exception as exc:
                if self.active_device == "cuda":
                    self.fallback_reason = f"Runtime CUDA error: {exc}"
                    logger.warning(
                        "%s — switching faster-whisper to CPU (%s) and retrying.",
                        self.fallback_reason,
                        self.config.stt.compute_type_cpu,
                    )
                    self._model = self._build_model("cpu", self.config.stt.compute_type_cpu)
                    self.active_device = "cpu"
                    self.active_compute_type = self.config.stt.compute_type_cpu
                    raw_text, avg_lp, avg_nsp = self._run_transcribe_raw(
                        audio_input,
                        language=language,
                        initial_prompt=initial_prompt,
                        vad_filter=vad_filter,
                        workspace_dir=workspace_dir,
                        open_window_stems=open_window_stems,
                    )
                else:
                    raise

        filtered_text, filtered_reason = filter_whisper_hallucination(
            raw_text,
            avg_logprob=avg_lp,
            no_speech_prob=avg_nsp,
            audio_rms=audio_rms,
        )
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        if filtered_reason and raw_text:
            logger.info(
                "Filtered Whisper hallucination (%s): %r (logprob=%.2f, nsp=%.2f, rms=%.4f)",
                filtered_reason,
                raw_text[:80],
                avg_lp,
                avg_nsp,
                audio_rms,
            )
        result = TranscriptionResult(
            text=filtered_text,
            avg_logprob=avg_lp,
            no_speech_prob=avg_nsp,
            duration_sec=duration_sec,
            elapsed_ms=elapsed_ms,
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
        """Transcribe a float32 mono 16kHz numpy array or WAV file path into text."""
        return self.transcribe_with_metadata(
            audio,
            language=language,
            initial_prompt=initial_prompt,
            vad_filter=vad_filter,
        ).text


def read_wav_to_float32(path: Path, target_rate: int = 16000) -> np.ndarray:
    """Decode an uncompressed PCM WAV file directly to mono float32 without external decoders."""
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


def write_sample_wav(path: Path, duration_sec: float = 0.6, sample_rate: int = 16000) -> Path:
    """Create a clean silent 16-bit mono PCM WAV file for testing."""
    path.parent.mkdir(parents=True, exist_ok=True)
    num_samples = int(duration_sec * sample_rate)
    samples = np.zeros(num_samples, dtype=np.int16)
    with wave.open(str(path), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(samples.tobytes())
    return path


def list_audio_input_devices(
    query_devices_fn: Callable[[], Any] | None = None,
    default_input_index: int | None = None,
) -> list[dict[str, Any]]:
    """Return available microphone input devices safely (empty list on headless/CI hosts)."""
    try:
        if query_devices_fn is not None:
            raw_devices = query_devices_fn()
            default_in = default_input_index
        else:
            import sounddevice as sd

            raw_devices = sd.query_devices()
            default_in = default_input_index
            if default_in is None:
                try:
                    dev_pair = sd.default.device
                    if (
                        isinstance(dev_pair, (list, tuple))
                        and len(dev_pair) >= 1
                        and dev_pair[0] is not None
                    ):
                        default_in = int(dev_pair[0])
                    elif isinstance(dev_pair, int):
                        default_in = int(dev_pair)
                except Exception:
                    default_in = None
    except Exception as exc:
        logger.debug("Audio input device query unavailable: %s", exc)
        return []

    devices: list[dict[str, Any]] = []
    try:
        for idx, dev in enumerate(raw_devices):
            if not isinstance(dev, dict):
                try:
                    dev = dict(dev)
                except Exception:
                    continue
            max_in = int(dev.get("max_input_channels", 0) or 0)
            if max_in <= 0:
                continue
            name = str(dev.get("name", f"Input {idx}")).strip() or f"Input {idx}"
            devices.append(
                {
                    "index": int(dev.get("index", idx)),
                    "name": name,
                    "channels": max_in,
                    "default_samplerate": int(float(dev.get("default_samplerate", 16000) or 16000)),
                    "is_default": default_in is not None
                    and int(dev.get("index", idx)) == default_in,
                }
            )
    except Exception as exc:
        logger.debug("Failed to parse audio devices: %s", exc)
        return []
    return devices


class AudioRecorder:
    """Low-latency microphone recorder using sounddevice with instant emergency abort."""

    def __init__(
        self,
        sample_rate: int = 16000,
        max_duration_sec: float = 60.0,
        on_level: Callable[[float], None] | None = None,
        input_device: int | str | None = None,
        on_device_fallback: Callable[[int | str, str], None] | None = None,
    ) -> None:
        self.sample_rate = sample_rate
        self.max_duration_sec = max(1.0, float(max_duration_sec))
        self._max_samples = max(1, int(self.sample_rate * self.max_duration_sec))
        self._on_level = on_level
        self._on_device_fallback = on_device_fallback
        self._input_device: int | str | None = input_device
        self._lock = threading.Lock()
        self._chunks: list[np.ndarray] = []
        self._collected_samples = 0
        self._smoothed_level = 0.0
        self._stream: Any = None
        self._recording = False
        self._starting = False
        self._capturing_chunk = False
        self._aborted = False

    @property
    def input_device(self) -> int | str | None:
        with self._lock:
            return self._input_device

    def set_input_device(self, device: int | str | None) -> None:
        with self._lock:
            self._input_device = None if device == "" else device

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
                    try:
                        stream.abort()
                    except Exception:
                        pass
                    try:
                        stream.close()
                    except Exception:
                        pass
                logger.warning(
                    "Configured microphone %r unavailable (%s) — falling back to system default.",
                    chosen,
                    exc,
                )
                with self._lock:
                    if self._input_device == chosen:
                        self._input_device = None
                if self._on_device_fallback is not None:
                    try:
                        self._on_device_fallback(chosen, str(exc))
                    except Exception:
                        pass

        stream = sd_module.InputStream(**kwargs)
        stream.start()
        return stream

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

    def start(self) -> bool:
        """Start capturing mono float32 microphone audio."""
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
                try:
                    stream.abort()
                except Exception:
                    pass
                try:
                    stream.close()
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
            try:
                stream.abort()
                stream.close()
            except Exception:
                pass
            self._emit_level(0.0)
            return False

        return True

    def stop(self) -> np.ndarray:
        """Stop capturing and return concatenated float32 mono audio (empty if aborted)."""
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
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass

        self._emit_level(0.0)

        if was_aborted or not chunks:
            return np.zeros(0, dtype=np.float32)
        return np.concatenate(chunks).astype(np.float32, copy=False)

    def abort(self) -> None:
        """Immediately halt recording and discard captured audio."""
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
            try:
                stream.abort()
                stream.close()
            except Exception:
                pass

        self._emit_level(0.0)

    def capture_chunk(
        self,
        duration_sec: float,
        cancel_event: threading.Event,
    ) -> np.ndarray:
        """Capture a fixed-duration audio slice for Voice Guard, cancellable immediately."""
        import sounddevice as sd

        with self._lock:
            if self._recording or self._starting or self._capturing_chunk:
                return np.zeros(0, dtype=np.float32)
            self._capturing_chunk = True

        chunks: list[np.ndarray] = []
        done_event = threading.Event()
        target_samples = int(duration_sec * self.sample_rate)
        collected = 0

        def _callback(indata: np.ndarray, frames: int, time_info: Any, status: Any) -> None:
            nonlocal collected
            del time_info, status
            if cancel_event.is_set() or self._recording or self._starting:
                done_event.set()
                raise sd.CallbackAbort
            chunks.append(indata[:, 0].copy())
            collected += frames
            if collected >= target_samples:
                done_event.set()
                raise sd.CallbackStop

        stream: Any = None
        try:
            stream = self._open_input_stream(sd, _callback)
            while not done_event.wait(timeout=0.05):
                if cancel_event.is_set() or self._recording or self._starting:
                    break
        except Exception:
            return np.zeros(0, dtype=np.float32)
        finally:
            if stream is not None:
                try:
                    stream.stop()
                except Exception:
                    pass
                try:
                    stream.close()
                except Exception:
                    pass
            with self._lock:
                self._capturing_chunk = False

        if cancel_event.is_set() or self._recording or not chunks:
            return np.zeros(0, dtype=np.float32)
        return np.concatenate(chunks)[:target_samples].astype(np.float32, copy=False)
