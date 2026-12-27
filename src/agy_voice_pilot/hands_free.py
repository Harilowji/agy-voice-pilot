"""Hands-Free 2-Way Call Mode: pure VAD turn detector + echo-safe barge-in stream controller."""

from __future__ import annotations

import logging
import threading
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np

from .config import CallModeConfig

logger = logging.getLogger(__name__)

TurnEventKind = Literal["none", "speech_start", "barge_in", "commit_utterance"]


@dataclass
class TurnEvent:
    kind: TurnEventKind = "none"
    audio: np.ndarray | None = None
    rms: float = 0.0
    normalized_level: float = 0.0
    noise_floor_rms: float = 0.0
    effective_threshold: float = 0.025


class HandsFreeTurnDetector:
    """Pure Python/numpy VAD turn state machine with 300ms pre-roll and adaptive noise floor."""

    def __init__(
        self,
        sample_rate: int = 16000,
        speech_threshold: float = 0.025,
        silence_sec: float = 0.9,
        min_speech_sec: float = 0.18,
        max_utterance_sec: float = 25.0,
        barge_in_enabled: bool = False,
        barge_in_multiplier: float = 2.5,
        barge_in_hold_sec: float = 0.15,
        pre_roll_sec: float = 0.30,
        noise_floor_multiplier: float = 2.4,
        max_adaptive_threshold: float = 0.15,
    ) -> None:
        self.sample_rate = max(8000, int(sample_rate))
        self.speech_threshold = max(0.001, float(speech_threshold))
        self.silence_sec = max(0.15, float(silence_sec))
        self.min_speech_sec = max(0.05, float(min_speech_sec))
        self.max_utterance_sec = max(1.0, float(max_utterance_sec))
        self.barge_in_enabled = bool(barge_in_enabled)
        self.barge_in_multiplier = max(1.1, float(barge_in_multiplier))
        self.barge_in_hold_sec = max(0.04, float(barge_in_hold_sec))
        self.noise_floor_multiplier = max(1.2, float(noise_floor_multiplier))
        self.max_adaptive_threshold = max(self.speech_threshold, float(max_adaptive_threshold))
        self._pre_roll_max_samples = max(1, int(self.sample_rate * max(0.0, pre_roll_sec)))

        self._state: Literal["IDLE", "SPEAKING_USER"] = "IDLE"
        self._pre_roll: deque[np.ndarray] = deque()
        self._pre_roll_samples = 0
        self._utterance_chunks: list[np.ndarray] = []
        self._utterance_sec = 0.0
        self._speech_sec = 0.0
        self._silence_sec = 0.0
        self._barge_in_chunks: list[np.ndarray] = []
        self._barge_in_sec = 0.0
        self._noise_floor_rms = 0.0
        self._noise_floor_initialized = False

    @property
    def state(self) -> Literal["IDLE", "SPEAKING_USER"]:
        return self._state

    @property
    def noise_floor_rms(self) -> float:
        return self._noise_floor_rms

    @property
    def effective_threshold(self) -> float:
        adaptive = self._noise_floor_rms * self.noise_floor_multiplier
        return min(self.max_adaptive_threshold, max(self.speech_threshold, adaptive))

    def _update_noise_floor(self, rms: float) -> None:
        clamped = max(0.0, min(self.max_adaptive_threshold, float(rms)))
        if not self._noise_floor_initialized:
            self._noise_floor_rms = clamped
            self._noise_floor_initialized = True
        else:
            alpha = 0.12 if clamped > self._noise_floor_rms else 0.18
            self._noise_floor_rms = (1.0 - alpha) * self._noise_floor_rms + alpha * clamped

    def reset(self, keep_noise_floor: bool = True) -> None:
        """Reset utterance buffers and return cleanly to IDLE."""
        self._state = "IDLE"
        self._pre_roll.clear()
        self._pre_roll_samples = 0
        self._utterance_chunks.clear()
        self._utterance_sec = 0.0
        self._speech_sec = 0.0
        self._silence_sec = 0.0
        self._barge_in_chunks.clear()
        self._barge_in_sec = 0.0
        if not keep_noise_floor:
            self._noise_floor_rms = 0.0
            self._noise_floor_initialized = False

    def _push_pre_roll(self, mono: np.ndarray) -> None:
        self._pre_roll.append(mono)
        self._pre_roll_samples += int(mono.size)
        while self._pre_roll_samples > self._pre_roll_max_samples and len(self._pre_roll) > 1:
            removed = self._pre_roll.popleft()
            self._pre_roll_samples -= int(removed.size)

    def process_chunk(
        self,
        chunk: np.ndarray,
        is_tts_speaking: bool = False,
    ) -> TurnEvent:
        """Feed one float32 audio block and return any turn transition event."""
        mono = np.asarray(chunk, dtype=np.float32).reshape(-1)
        if mono.size == 0:
            return TurnEvent()

        rms = float(np.sqrt(np.mean(np.square(mono))))
        normalized = min(1.0, rms * 5.0)
        dt = float(mono.size) / float(self.sample_rate)
        threshold = self.effective_threshold

        # 1. Echo-safe guard while TTS is actively speaking (and user hasn't started talking)
        if is_tts_speaking and self._state == "IDLE":
            self._pre_roll.clear()
            self._pre_roll_samples = 0
            if not self.barge_in_enabled:
                self._barge_in_chunks.clear()
                self._barge_in_sec = 0.0
                return TurnEvent(
                    kind="none",
                    rms=rms,
                    normalized_level=0.0,
                    noise_floor_rms=self._noise_floor_rms,
                    effective_threshold=threshold,
                )

            barge_threshold = threshold * self.barge_in_multiplier
            if rms >= barge_threshold:
                self._barge_in_chunks.append(mono.copy())
                self._barge_in_sec += dt
                if self._barge_in_sec >= self.barge_in_hold_sec:
                    self._state = "SPEAKING_USER"
                    self._utterance_chunks = list(self._barge_in_chunks)
                    self._utterance_sec = self._barge_in_sec
                    self._speech_sec = self._barge_in_sec
                    self._silence_sec = 0.0
                    self._barge_in_chunks.clear()
                    self._barge_in_sec = 0.0
                    return TurnEvent(
                        kind="barge_in",
                        rms=rms,
                        normalized_level=normalized,
                        noise_floor_rms=self._noise_floor_rms,
                        effective_threshold=threshold,
                    )
                return TurnEvent(
                    kind="none",
                    rms=rms,
                    normalized_level=normalized,
                    noise_floor_rms=self._noise_floor_rms,
                    effective_threshold=threshold,
                )

            self._barge_in_chunks.clear()
            self._barge_in_sec = 0.0
            return TurnEvent(
                kind="none",
                rms=rms,
                normalized_level=0.0,
                noise_floor_rms=self._noise_floor_rms,
                effective_threshold=threshold,
            )

        # Clear any stale barge-in hold once TTS stops
        if self._barge_in_sec > 0.0:
            self._barge_in_chunks.clear()
            self._barge_in_sec = 0.0

        # 2. IDLE -> wait for speech onset above adaptive threshold (preserve 300ms pre-roll)
        if self._state == "IDLE":
            if rms >= threshold:
                self._state = "SPEAKING_USER"
                self._utterance_chunks = list(self._pre_roll) + [mono.copy()]
                self._pre_roll.clear()
                self._pre_roll_samples = 0
                self._utterance_sec = dt
                self._speech_sec = dt
                self._silence_sec = 0.0
                return TurnEvent(
                    kind="speech_start",
                    rms=rms,
                    normalized_level=normalized,
                    noise_floor_rms=self._noise_floor_rms,
                    effective_threshold=threshold,
                )

            self._update_noise_floor(rms)
            self._push_pre_roll(mono.copy())
            return TurnEvent(
                kind="none",
                rms=rms,
                normalized_level=normalized,
                noise_floor_rms=self._noise_floor_rms,
                effective_threshold=self.effective_threshold,
            )

        # 3. SPEAKING_USER -> accumulate until silence tail or max_utterance_sec cap
        self._utterance_chunks.append(mono.copy())
        self._utterance_sec += dt
        if rms >= threshold:
            self._speech_sec += dt
            self._silence_sec = 0.0
        else:
            self._silence_sec += dt

        if self._utterance_sec >= self.max_utterance_sec or self._silence_sec >= self.silence_sec:
            audio = (
                np.concatenate(self._utterance_chunks).astype(np.float32, copy=False)
                if self._utterance_chunks
                else np.zeros(0, dtype=np.float32)
            )
            valid_speech = self._speech_sec >= self.min_speech_sec
            self.reset(keep_noise_floor=True)
            if valid_speech and audio.size > 0:
                return TurnEvent(
                    kind="commit_utterance",
                    audio=audio,
                    rms=rms,
                    normalized_level=0.0,
                    noise_floor_rms=self._noise_floor_rms,
                    effective_threshold=self.effective_threshold,
                )
            return TurnEvent(
                kind="none",
                rms=rms,
                normalized_level=0.0,
                noise_floor_rms=self._noise_floor_rms,
                effective_threshold=self.effective_threshold,
            )

        return TurnEvent(
            kind="none",
            rms=rms,
            normalized_level=normalized,
            noise_floor_rms=self._noise_floor_rms,
            effective_threshold=threshold,
        )


class HandsFreeCallController:
    """Streams microphone chunks into HandsFreeTurnDetector, yielding cleanly to F9 PTT & E-Stop."""

    def __init__(
        self,
        config: CallModeConfig,
        sample_rate: int = 16000,
        get_input_device_fn: Callable[[], int | str | None] | None = None,
        is_tts_speaking_fn: Callable[[], bool] | None = None,
        is_ptt_active_fn: Callable[[], bool] | None = None,
        on_utterance: Callable[[np.ndarray], None] | None = None,
        on_barge_in: Callable[[], None] | None = None,
        on_level: Callable[[float], None] | None = None,
        on_speech_state: Callable[[bool], None] | None = None,
    ) -> None:
        self.config = config
        self.sample_rate = sample_rate
        self._get_input_device_fn = get_input_device_fn or (lambda: None)
        self._is_tts_speaking_fn = is_tts_speaking_fn or (lambda: False)
        self._is_ptt_active_fn = is_ptt_active_fn or (lambda: False)
        self._on_utterance = on_utterance
        self._on_barge_in = on_barge_in
        self._on_level = on_level
        self._on_speech_state = on_speech_state

        self._lock = threading.RLock()
        self._active = False
        self._paused_for_ptt = False
        self._stream: Any = None
        self._smoothed_level = 0.0
        self.detector = self._build_detector(config)

    def _build_detector(self, cfg: CallModeConfig) -> HandsFreeTurnDetector:
        return HandsFreeTurnDetector(
            sample_rate=self.sample_rate,
            speech_threshold=cfg.hands_free_speech_threshold,
            silence_sec=cfg.hands_free_silence_sec,
            max_utterance_sec=cfg.hands_free_max_utterance_sec,
            barge_in_enabled=cfg.barge_in_enabled,
            barge_in_multiplier=cfg.barge_in_multiplier,
        )

    @property
    def is_active(self) -> bool:
        with self._lock:
            return self._active

    @property
    def noise_floor_rms(self) -> float:
        with self._lock:
            return float(self.detector.noise_floor_rms)

    @property
    def effective_threshold(self) -> float:
        with self._lock:
            return float(self.detector.effective_threshold)

    def update_config(self, cfg: CallModeConfig) -> None:
        with self._lock:
            self.config = cfg
            self.detector.speech_threshold = max(0.001, float(cfg.hands_free_speech_threshold))
            self.detector.silence_sec = max(0.15, float(cfg.hands_free_silence_sec))
            self.detector.max_utterance_sec = max(1.0, float(cfg.hands_free_max_utterance_sec))
            self.detector.barge_in_enabled = bool(cfg.barge_in_enabled)
            self.detector.barge_in_multiplier = max(1.1, float(cfg.barge_in_multiplier))

    def set_barge_in(self, enabled: bool) -> bool:
        with self._lock:
            self.config.barge_in_enabled = bool(enabled)
            self.detector.barge_in_enabled = bool(enabled)
            return self.detector.barge_in_enabled

    def _open_stream(self, sd_module: Any, callback: Callable[..., Any]) -> Any:
        chosen = self._get_input_device_fn()
        block_size = max(320, int(self.sample_rate * 0.04))  # 40ms chunks
        kwargs: dict[str, Any] = {
            "samplerate": self.sample_rate,
            "channels": 1,
            "dtype": "float32",
            "blocksize": block_size,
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
                        stream.close()
                    except Exception:
                        pass
                logger.warning(
                    "Hands-free mic %r unavailable (%s) — falling back to default device.",
                    chosen,
                    exc,
                )
        stream = sd_module.InputStream(**kwargs)
        stream.start()
        return stream

    def _close_stream_unlocked(self) -> None:
        stream = self._stream
        self._stream = None
        if stream is not None:
            try:
                stream.abort()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass

    def _emit_level(self, level: float) -> None:
        if self._on_level is not None:
            try:
                self._on_level(max(0.0, min(1.0, float(level))))
            except Exception:
                pass

    def _make_callback(self) -> Callable[..., Any]:
        def _callback(indata: np.ndarray, frames: int, time_info: Any, status: Any) -> None:
            del frames, time_info, status
            if not self.is_active or self._is_ptt_active_fn():
                return

            mono = indata[:, 0].copy()
            tts_now = bool(self._is_tts_speaking_fn())
            with self._lock:
                if not self._active or self._paused_for_ptt:
                    return
                event = self.detector.process_chunk(mono, is_tts_speaking=tts_now)
                self._smoothed_level = (0.35 * self._smoothed_level) + (
                    0.65 * event.normalized_level
                )
                level_to_emit = self._smoothed_level

            self._emit_level(level_to_emit)

            if event.kind == "barge_in":
                if self._on_barge_in is not None:
                    try:
                        self._on_barge_in()
                    except Exception:
                        logger.debug("Hands-free on_barge_in failed", exc_info=True)
                if self._on_speech_state is not None:
                    try:
                        self._on_speech_state(True)
                    except Exception:
                        pass
            elif event.kind == "speech_start":
                if self._on_speech_state is not None:
                    try:
                        self._on_speech_state(True)
                    except Exception:
                        pass
            elif event.kind == "commit_utterance" and event.audio is not None:
                self._emit_level(0.0)
                if self._on_speech_state is not None:
                    try:
                        self._on_speech_state(False)
                    except Exception:
                        pass
                if self._on_utterance is not None:
                    audio_copy = event.audio
                    threading.Thread(
                        target=self._on_utterance,
                        args=(audio_copy,),
                        name="agy-hands-free-turn",
                        daemon=True,
                    ).start()

        return _callback

    def start(self) -> bool:
        """Start continuous hands-free VAD microphone listening."""
        import sounddevice as sd

        with self._lock:
            if self._active:
                return True
            self.detector.reset()
            self._smoothed_level = 0.0
            self._paused_for_ptt = False
            try:
                self._stream = self._open_stream(sd, self._make_callback())
                self._active = True
                return True
            except Exception as exc:
                self._close_stream_unlocked()
                self._active = False
                logger.error("Failed to start Hands-Free stream: %s", exc)
                raise

    def pause_for_ptt(self) -> None:
        """Yield the microphone cleanly while user holds Push-to-Talk (F9)."""
        with self._lock:
            if not self._active or self._paused_for_ptt:
                return
            self._paused_for_ptt = True
            self.detector.reset()
            self._close_stream_unlocked()

    def resume_after_ptt(self) -> None:
        """Resume Hands-Free stream once Push-to-Talk (F9) finishes."""
        with self._lock:
            if not self._active or not self._paused_for_ptt:
                return
            self._paused_for_ptt = False
            try:
                import sounddevice as sd

                self._stream = self._open_stream(sd, self._make_callback())
            except Exception as exc:
                logger.warning("Failed to resume Hands-Free after PTT: %s", exc)
                self._active = False

    def stop(self) -> None:
        """Immediately halt Hands-Free listening and release microphone stream (wired to E-Stop)."""
        with self._lock:
            was_active = self._active
            self._active = False
            self._paused_for_ptt = False
            self.detector.reset()
            self._smoothed_level = 0.0
            self._close_stream_unlocked()

        if was_active:
            self._emit_level(0.0)
            if self._on_speech_state is not None:
                try:
                    self._on_speech_state(False)
                except Exception:
                    pass
