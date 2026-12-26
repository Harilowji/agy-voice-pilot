"""Main runtime orchestrator & CLI entrypoint for agy-voice-pilot."""

from __future__ import annotations

import argparse
import logging
import logging.handlers
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np

from .config import AppConfig, ensure_utf8_stdio, load_config
from .dispatcher import SafeDispatcher, get_clipboard_text, send_ctrl_c
from .emergency_stop import EmergencyStopController, EmergencyStopResult, MouseCornerFailsafe
from .hotkeys import HotkeyMatcher
from .hud import VoicePilotHUD
from .instance_guard import SingleInstanceGuard
from .post_processor import LocalLLMPostProcessor
from .stt_engine import AudioRecorder, WhisperSTTEngine
from .tts_engine import ReplyFileWatcher, TTSEngine
from .voice_macros import MacroMatch, VoiceMacroRouter

logger = logging.getLogger(__name__)


def setup_logging(temp_dir: Path, verbose: bool = False) -> logging.Logger:
    """Configure console + 2MB rotating UTF-8 file logging without duplicate handlers."""
    temp_dir.mkdir(parents=True, exist_ok=True)
    log_path = (temp_dir / "agy-voice-pilot.log").resolve()
    level = logging.DEBUG if verbose else logging.INFO
    formatter = logging.Formatter("[%(asctime)s] %(levelname)s %(name)s: %(message)s")

    root_logger = logging.getLogger()
    root_logger.setLevel(level)

    has_console = False
    existing_file_handler: logging.Handler | None = None

    for handler in list(root_logger.handlers):
        kind = getattr(handler, "_agy_handler_kind", None)
        if kind == "console":
            has_console = True
            handler.setLevel(level)
        elif kind == "rotating_file":
            existing_path = getattr(handler, "_agy_log_path", None)
            if existing_path == log_path:
                existing_file_handler = handler
                handler.setLevel(level)
            else:
                root_logger.removeHandler(handler)
                try:
                    handler.close()
                except Exception:
                    pass

    if not has_console:
        console_handler = logging.StreamHandler()
        console_handler.setLevel(level)
        console_handler.setFormatter(formatter)
        console_handler._agy_handler_kind = "console"  # type: ignore[attr-defined]
        root_logger.addHandler(console_handler)

    if existing_file_handler is None:
        file_handler = logging.handlers.RotatingFileHandler(
            filename=str(log_path),
            maxBytes=2 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        file_handler.setLevel(level)
        file_handler.setFormatter(formatter)
        file_handler._agy_handler_kind = "rotating_file"  # type: ignore[attr-defined]
        file_handler._agy_log_path = log_path  # type: ignore[attr-defined]
        root_logger.addHandler(file_handler)

    return root_logger


class VoicePilotApp:
    """Connects global hotkeys, STT, TTS, reply watcher, Voice Guard, 3-layer E-stop, and HUD."""

    def __init__(self, config: AppConfig, use_hud: bool = True) -> None:
        self.config = config
        self.use_hud = use_hud

        self.recorder = AudioRecorder(
            sample_rate=config.stt.sample_rate,
            on_level=self._on_audio_level,
        )
        self.stt = WhisperSTTEngine(config)
        self.post_processor = LocalLLMPostProcessor(config.post_process)
        self.voice_macro_router = VoiceMacroRouter(
            config.voice_macros,
            base_dir=config.project_root,
        )
        self.hotkey_matcher = HotkeyMatcher(
            bindings={
                "emergency_stop": config.hotkeys.emergency_stop,
                "push_to_talk": config.hotkeys.push_to_talk,
                "read_clipboard": config.hotkeys.read_clipboard,
            },
        )
        self.tts = TTSEngine(config, on_speaking_change=self._on_speaking_change)
        self.dispatcher = SafeDispatcher(
            config.dispatcher,
            on_status=self._set_hud_status,
            on_countdown=self._on_dispatch_countdown,
        )
        self.emergency_stop = EmergencyStopController(
            config=config.emergency_stop,
            on_cancel_recording=self.recorder.abort,
            on_cancel_dispatch=self.dispatcher.cancel_pending,
            on_stop_tts=self.tts.stop_immediately,
            on_stopped=self._on_emergency_stopped,
            is_ctrl_c_target_fn=self.dispatcher.is_whitelisted_window,
            send_ctrl_c_fn=send_ctrl_c,
        )
        self.corner_failsafe = MouseCornerFailsafe(
            threshold_px=config.emergency_stop.corner_threshold_px,
            hold_sec=config.emergency_stop.corner_hold_sec,
            poll_interval_sec=config.emergency_stop.corner_poll_interval_sec,
            enabled=config.emergency_stop.mouse_corner_failsafe,
            on_trigger=lambda src: self.emergency_stop.trigger(source=src),
        )
        self.reply_watcher = ReplyFileWatcher(
            reply_path=config.paths.reply_file_path,
            on_new_reply=self._on_new_reply,
            poll_interval_sec=config.tts.reply_poll_interval_sec,
        )

        self._voice_guard_enabled = bool(config.emergency_stop.voice_guard_default_enabled)
        self._voice_guard_cancel = threading.Event()
        self._voice_guard_thread: threading.Thread | None = None
        self._shutdown_event = threading.Event()
        self._kb_listener: Any = None
        self._ptt_active = False
        self._lock = threading.Lock()

        self.hud: VoicePilotHUD | None = None
        if use_hud:
            self.hud = VoicePilotHUD(
                config=config.hud,
                initial_mode=self.dispatcher.mode,
                initial_voice_guard=self._voice_guard_enabled,
                on_toggle_mode=self.toggle_mode,
                on_toggle_voice_guard=self.toggle_voice_guard,
                on_emergency_stop=lambda: self.emergency_stop.trigger(source="hud_button"),
                on_close=self.stop_background_services,
            )

    def _set_hud_status(self, status: str, detail: str = "") -> None:
        if self.hud is not None:
            self.hud.set_status(status, detail)

    def _on_audio_level(self, level: float) -> None:
        if self.hud is not None:
            self.hud.set_audio_level(level)

    def _on_dispatch_countdown(self, preview: str, remaining: float, total: float) -> None:
        if self.hud is not None:
            self.hud.set_countdown(preview, remaining, total)

    def _on_speaking_change(self, speaking: bool) -> None:
        if speaking:
            self._set_hud_status("SPEAKING", "Reading response via edge-tts")
        elif not self._ptt_active:
            self._set_hud_status("IDLE", f"Ready ({self.stt.backend_label})")

    def _on_new_reply(self, text: str) -> None:
        logger.info("New reply detected in %s (%d chars)", self.config.paths.reply_file_path, len(text))
        self.tts.speak(text)

    def _on_emergency_stopped(self, result: EmergencyStopResult) -> None:
        self._ptt_active = False
        self._on_audio_level(0.0)
        killed_info = f"killed={len(result.killed_pids)}" if result.killed_pids else "no mcp proc"
        self._set_hud_status(
            "STOPPED (MCP CUT)",
            f"Cut via {result.source} ({result.elapsed_ms:.0f}ms, {killed_info})",
        )

    def toggle_mode(self) -> str:
        new_mode = self.dispatcher.toggle_mode()
        self._set_hud_status("IDLE", f"Dispatch mode -> {new_mode}")
        return new_mode

    def toggle_voice_guard(self) -> bool:
        with self._lock:
            self._voice_guard_enabled = not self._voice_guard_enabled
            enabled = self._voice_guard_enabled
        if enabled:
            self._start_voice_guard_thread()
            self._set_hud_status("IDLE", "Voice Guard ARMED (say 'dừng lại' / 'stop')")
        else:
            self._stop_voice_guard_thread()
            self._set_hud_status("IDLE", "Voice Guard OFF")
        return enabled

    def _start_voice_guard_thread(self) -> None:
        if self._voice_guard_thread is not None and self._voice_guard_thread.is_alive():
            return
        self._voice_guard_cancel.clear()

        def _guard_loop() -> None:
            threshold = float(self.config.emergency_stop.voice_guard_rms_threshold)
            chunk_sec = float(self.config.emergency_stop.voice_guard_chunk_sec)
            while not self._shutdown_event.is_set() and not self._voice_guard_cancel.is_set():
                if self._ptt_active or self.tts.is_speaking:
                    time.sleep(0.1)
                    continue
                audio = self.recorder.capture_chunk(chunk_sec, self._voice_guard_cancel)
                if audio.size == 0 or self._voice_guard_cancel.is_set():
                    continue
                rms = float(np.sqrt(np.mean(np.square(audio))))
                if rms < threshold:
                    continue
                try:
                    transcript = self.stt.transcribe(audio, vad_filter=False)
                    if transcript:
                        self.emergency_stop.check_voice_transcript(transcript)
                except Exception:
                    logger.debug("Voice Guard transcription error", exc_info=True)

        self._voice_guard_thread = threading.Thread(
            target=_guard_loop,
            name="agy-voice-guard",
            daemon=True,
        )
        self._voice_guard_thread.start()

    def _stop_voice_guard_thread(self) -> None:
        self._voice_guard_cancel.set()
        if self._voice_guard_thread is not None:
            self._voice_guard_thread.join(timeout=1.0)
            self._voice_guard_thread = None

    def handle_push_to_talk_press(self) -> None:
        with self._lock:
            if self._ptt_active:
                return
            self._ptt_active = True

        # Cut TTS if speaking so mic does not record TTS echo
        self.tts.stop_immediately()
        try:
            self.recorder.start()
            ptt_label = self.config.hotkeys.push_to_talk.upper()
            self._set_hud_status("LISTENING", f"Release {ptt_label} to transcribe...")
        except Exception as exc:
            with self._lock:
                self._ptt_active = False
            self._on_audio_level(0.0)
            logger.error("Failed to start audio capture: %s", exc)
            self._set_hud_status("BLOCKED", f"Mic error: {exc}")

    def handle_push_to_talk_release(self) -> None:
        with self._lock:
            if not self._ptt_active:
                return
            self._ptt_active = False

        audio = self.recorder.stop()
        self._on_audio_level(0.0)
        if audio.size < int(self.config.stt.sample_rate * 0.15):
            self._set_hud_status("IDLE", "Too short — ignored")
            return

        threading.Thread(
            target=self._process_recorded_audio,
            args=(audio,),
            name="agy-stt-dispatch",
            daemon=True,
        ).start()

    def _execute_macro(self, match: MacroMatch) -> str | None:
        """Execute a built-in control intent, or return expanded prompt text for dispatch."""
        if match.action == "mute_tts":
            self.tts.stop_immediately()
            self._set_hud_status("IDLE", "TTS muted")
            return None
        if match.action == "read_clipboard":
            self.handle_read_clipboard()
            return None
        if match.action == "set_mode_safe":
            self.dispatcher.set_mode("SAFE_PASTE")
            if self.hud is not None:
                self.hud.set_mode_label("SAFE_PASTE")
            self._set_hud_status("IDLE", "Dispatch mode -> SAFE_PASTE")
            return None
        if match.action == "set_mode_auto":
            self.dispatcher.set_mode("AUTO_SEND")
            if self.hud is not None:
                self.hud.set_mode_label("AUTO_SEND")
            self._set_hud_status("IDLE", "Dispatch mode -> AUTO_SEND")
            return None
        if match.action == "expand_prompt":
            return match.payload
        return None

    def _process_recorded_audio(self, audio: np.ndarray) -> None:
        self._set_hud_status("THINKING", f"Transcribing ({self.stt.backend_label})...")
        try:
            raw_transcript = self.stt.transcribe(audio)
        except Exception as exc:
            logger.error("STT failed: %s", exc)
            self._set_hud_status("BLOCKED", f"STT error: {exc}")
            return

        if not raw_transcript:
            self._set_hud_status("IDLE", "No speech detected")
            return

        # 1. Layer 3 Voice Stop Intercept MUST run FIRST!
        if self.emergency_stop.check_voice_transcript(raw_transcript) is not None:
            return

        # 2. Local Voice Macros / Control Intent Router (bypass LLM rewriting)
        macro_match = self.voice_macro_router.match(raw_transcript)
        if macro_match is not None:
            expanded = self._execute_macro(macro_match)
            if expanded is None:
                return
            result = self.dispatcher.dispatch(expanded)
            if result.status in {"PASTED", "SENT"}:
                self._set_hud_status("IDLE", f"{result.status}: {expanded[:44]}")
            return

        # 3. Optional local LLM post-processing -> SafeDispatcher
        final_text = raw_transcript
        if self.config.post_process.enabled:
            self._set_hud_status("THINKING", "Polishing transcript (local LLM)...")
            post_res = self.post_processor.process(raw_transcript, language=self.config.language)
            final_text = post_res.text

        result = self.dispatcher.dispatch(final_text)
        if result.status in {"PASTED", "SENT"}:
            self._set_hud_status("IDLE", f"{result.status}: {final_text[:44]}")

    def handle_read_clipboard(self) -> None:
        clip = get_clipboard_text().strip()
        if not clip:
            self._set_hud_status("IDLE", "Clipboard is empty")
            return
        self.tts.speak(clip)

    def _start_keyboard_listener(self) -> None:
        from pynput import keyboard

        stop_label = self.config.hotkeys.emergency_stop.upper()

        def _on_press(key: Any) -> None:
            if key == keyboard.Key.esc and self.dispatcher.is_countdown_active:
                self.dispatcher.cancel_pending()
                self._set_hud_status("IDLE", "Cancelled auto-send (Esc)")
                return

            action = self.hotkey_matcher.on_press(key)
            if action == "emergency_stop":
                self.emergency_stop.trigger(source=f"hotkey:{stop_label}")
            elif action == "push_to_talk":
                self.handle_push_to_talk_press()
            elif action == "read_clipboard":
                threading.Thread(
                    target=self.handle_read_clipboard,
                    name="agy-read-clipboard",
                    daemon=True,
                ).start()

        def _on_release(key: Any) -> None:
            action = self.hotkey_matcher.on_release(key)
            if action == "push_to_talk":
                self.handle_push_to_talk_release()

        listener = keyboard.Listener(on_press=_on_press, on_release=_on_release)
        listener.daemon = True
        listener.start()
        self._kb_listener = listener

    def start_background_services(self, preload_stt: bool = True) -> None:
        """Start failsafe, reply watcher, keyboard hooks, and optional STT preload."""
        self.corner_failsafe.start()
        if self.config.tts.watch_reply_file:
            self.reply_watcher.start()
        if self._voice_guard_enabled:
            self._start_voice_guard_thread()
        self._start_keyboard_listener()

        if preload_stt:
            def _load() -> None:
                self._set_hud_status("THINKING", "Loading Whisper model...")
                try:
                    backend = self.stt.load()
                    self._set_hud_status("IDLE", f"Ready ({backend})")
                except Exception as exc:
                    logger.error("Failed to preload Whisper: %s", exc)
                    self._set_hud_status("BLOCKED", f"Whisper load failed: {exc}")

            threading.Thread(target=_load, name="agy-stt-loader", daemon=True).start()

    def stop_background_services(self) -> None:
        self._shutdown_event.set()
        self._stop_voice_guard_thread()
        self.corner_failsafe.stop()
        self.reply_watcher.stop()
        self.recorder.abort()
        self.tts.stop_immediately()
        if self._kb_listener is not None:
            try:
                self._kb_listener.stop()
            except Exception:
                pass
            self._kb_listener = None

    def run(self, auto_close_ms: int | None = None, preload_stt: bool = True) -> None:
        self.start_background_services(preload_stt=preload_stt)
        try:
            if self.hud is not None:
                self.hud.run(auto_close_ms=auto_close_ms)
            else:
                logger.info("Running headless (Ctrl+C to exit)...")
                while not self._shutdown_event.is_set():
                    time.sleep(0.2)
        except KeyboardInterrupt:
            pass
        finally:
            self.stop_background_services()


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agy-voice-pilot",
        description="Two-way voice assistant & 3-layer OS emergency stop for Antigravity.",
    )
    parser.add_argument("--config-local", type=Path, default=None, help="Path to local override JSON.")
    parser.add_argument("--mode", choices=["SAFE_PASTE", "AUTO_SEND"], default=None, help="Override dispatch mode.")
    parser.add_argument("--no-hud", action="store_true", help="Run without floating HUD window.")
    parser.add_argument("--smoke-hud", action="store_true", help="Launch HUD and auto-close after 1s.")
    parser.add_argument("--check-stt", action="store_true", help="Load faster-whisper and print backend info.")
    parser.add_argument("--allow-multiple", action="store_true", help="Allow multiple concurrent instances.")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging.")
    return parser


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    args = build_arg_parser().parse_args(argv)

    config = load_config(local_path=args.config_local)
    setup_logging(config.paths.temp_dir, verbose=args.verbose)
    if args.mode:
        config.dispatcher.default_mode = args.mode

    if args.check_stt:
        engine = WhisperSTTEngine(config)
        backend = engine.load()
        print(f"Whisper backend: {backend} | model_dir={config.paths.whisper_model_dir}")
        if engine.fallback_reason:
            print(f"Fallback reason: {engine.fallback_reason}")
        return 0

    if args.smoke_hud:
        hud = VoicePilotHUD(config=config.hud)
        hud.set_status("IDLE", "HUD smoke check OK")
        hud.run(auto_close_ms=1000)
        return 0

    guard: SingleInstanceGuard | None = None
    if not args.allow_multiple:
        guard = SingleInstanceGuard()
        if not guard.acquire():
            logger.warning("Another agy-voice-pilot instance is already running. Exiting cleanly.")
            return 0

    try:
        app = VoicePilotApp(config=config, use_hud=not args.no_hud)
        app.run()
    finally:
        if guard is not None:
            guard.release()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
