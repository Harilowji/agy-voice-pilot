"""Local Speech-to-Text engine powered by faster-whisper with automatic CUDA -> CPU int8 fallback."""

from __future__ import annotations

import logging
import os
import sys
import threading
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from .config import AppConfig
from .post_processor import build_whisper_initial_prompt

logger = logging.getLogger(__name__)


_DLL_DIR_HANDLES: list[Any] = []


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
            for dll_name in ("cublasLt64_12.dll", "cublas64_12.dll", "cudnn64_9.dll", "cudnn_ops64_9.dll"):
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

    def _run_transcribe(
        self,
        audio: np.ndarray | str,
        language: str | None = None,
        initial_prompt: str | None = None,
        vad_filter: bool | None = None,
    ) -> str:
        lang = language or self.config.language
        if initial_prompt is None:
            base_prompt = self.config.stt.initial_prompt or self.config.active_initial_prompt
            prompt = build_whisper_initial_prompt(base_prompt, self.config.post_process.glossary)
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
        parts = [seg.text.strip() for seg in segments if seg.text and seg.text.strip()]
        return " ".join(parts).strip()

    def transcribe(
        self,
        audio: np.ndarray | str | Path,
        language: str | None = None,
        initial_prompt: str | None = None,
        vad_filter: bool | None = None,
    ) -> str:
        """Transcribe a float32 mono 16kHz numpy array or WAV file path into text."""
        if not self.is_loaded:
            self.load()

        audio_input: np.ndarray | str
        if isinstance(audio, (Path, str)) and str(audio).lower().endswith(".wav"):
            audio_input = read_wav_to_float32(Path(audio), target_rate=self.config.stt.sample_rate)
            if audio_input.size == 0:
                return ""
        elif isinstance(audio, Path):
            audio_input = str(audio)
        elif isinstance(audio, np.ndarray):
            audio_input = np.asarray(audio, dtype=np.float32).reshape(-1)
            if audio_input.size == 0:
                return ""
        else:
            audio_input = audio

        with self._lock:
            try:
                return self._run_transcribe(
                    audio_input,
                    language=language,
                    initial_prompt=initial_prompt,
                    vad_filter=vad_filter,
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
                    return self._run_transcribe(
                        audio_input,
                        language=language,
                        initial_prompt=initial_prompt,
                        vad_filter=vad_filter,
                    )
                raise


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
                    if isinstance(dev_pair, (list, tuple)) and len(dev_pair) >= 1 and dev_pair[0] is not None:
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
                    "is_default": default_in is not None and int(dev.get("index", idx)) == default_in,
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
