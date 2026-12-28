"""Main runtime orchestrator & CLI entrypoint for agy-voice-pilot."""

from __future__ import annotations

import argparse
import logging
import logging.handlers
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np

from .config import AppConfig, ensure_utf8_stdio, load_config
from .desktop_commander import DesktopCommander
from .dispatcher import SafeDispatcher, get_clipboard_text, send_ctrl_c
from .emergency_stop import EmergencyStopController, EmergencyStopResult, MouseCornerFailsafe
from .hands_free import HandsFreeCallController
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
            input_device=config.stt.input_device,
            on_device_fallback=self._on_mic_device_fallback,
        )
        self.stt = WhisperSTTEngine(config)
        self.post_processor = LocalLLMPostProcessor(config.post_process)
        self.voice_macro_router = VoiceMacroRouter(
            config.voice_macros,
            base_dir=config.project_root,
        )
        self.desktop_commander = DesktopCommander(
            config=config.desktop_commander,
            post_process_config=config.post_process,
            on_countdown=self._on_dispatch_countdown,
        )
        self.hotkey_matcher = HotkeyMatcher(
            bindings={
                "emergency_stop": config.hotkeys.emergency_stop,
                "push_to_talk": config.hotkeys.push_to_talk,
                "read_clipboard": config.hotkeys.read_clipboard,
            },
        )
        self.tts = TTSEngine(
            config,
            on_speaking_change=self._on_speaking_change,
            on_level=self._on_tts_level,
        )
        self.hands_free = HandsFreeCallController(
            config=config.call_mode,
            sample_rate=config.stt.sample_rate,
            get_input_device_fn=lambda: self.recorder.input_device,
            is_tts_speaking_fn=lambda: self.tts.is_speaking,
            is_ptt_active_fn=lambda: self._ptt_active,
            on_utterance=self._process_recorded_audio,
            on_barge_in=self._on_hands_free_barge_in,
            on_level=self._on_audio_level,
            on_speech_state=self._on_hands_free_speech_state,
        )
        self.dispatcher = SafeDispatcher(
            config.dispatcher,
            on_status=self._set_hud_status,
            on_countdown=self._on_dispatch_countdown,
        )
        self.emergency_stop = EmergencyStopController(
            config=config.emergency_stop,
            on_cancel_recording=self._abort_all_recording,
            on_cancel_dispatch=self._cancel_pending_actions,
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
        self._web_controller: Any = None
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

    def attach_web_controller(self, controller: Any) -> None:
        """Attach Desktop Web Chatbot controller to mirror live telemetry and voice routing."""
        self._web_controller = controller

    def _cancel_pending_actions(self) -> None:
        self.dispatcher.cancel_pending()
        self.desktop_commander.cancel_pending()

    def _abort_all_recording(self) -> None:
        self.recorder.abort()
        self.hands_free.stop()

    def _on_tts_level(self, level: float) -> None:
        if self._web_controller is not None:
            self._web_controller.on_pilot_tts_level(level)

    def _on_hands_free_barge_in(self) -> None:
        self.tts.stop_immediately()
        if self._web_controller is not None:
            self._web_controller.cancel_generation()

    def _on_hands_free_speech_state(self, speaking_user: bool) -> None:
        if speaking_user:
            self._set_hud_status("LISTENING", "Hands-Free listening...")
        elif not self._ptt_active and self.hands_free.is_active and not self.tts.is_speaking:
            self._set_hud_status("IDLE", "Hands-Free Call active")

    def set_hands_free(self, enabled: bool) -> bool:
        if enabled:
            self.hands_free.start()
            self._set_hud_status("IDLE", "Hands-Free Call active")
        else:
            self.hands_free.stop()
            self._set_hud_status("IDLE", f"Ready ({self.stt.backend_label})")
        if self._web_controller is not None:
            self._web_controller.on_pilot_call_state_change()
        return self.hands_free.is_active

    def set_barge_in(self, enabled: bool) -> bool:
        val = self.hands_free.set_barge_in(enabled)
        if self._web_controller is not None:
            self._web_controller.on_pilot_call_state_change()
        return val

    def _set_hud_status(self, status: str, detail: str = "") -> None:
        if self.hud is not None:
            self.hud.set_status(status, detail)
        if self._web_controller is not None:
            self._web_controller.on_pilot_status(status, detail)

    def _on_audio_level(self, level: float) -> None:
        if self.hud is not None:
            self.hud.set_audio_level(level)
        if self._web_controller is not None:
            self._web_controller.on_pilot_rms(level)

    def _on_mic_device_fallback(self, failed_device: int | str, err: str) -> None:
        del failed_device, err
        if self._web_controller is not None:
            self._web_controller.broadcast(
                {
                    "type": "toast",
                    "message": "Microphone disconnected — switched to system default",
                }
            )

    def _on_dispatch_countdown(self, preview: str, remaining: float, total: float) -> None:
        if self.hud is not None:
            self.hud.set_countdown(preview, remaining, total)
        if self._web_controller is not None:
            self._web_controller.on_pilot_countdown(preview, remaining, total)

    def _on_speaking_change(self, speaking: bool) -> None:
        if self._web_controller is not None:
            self._web_controller.on_pilot_speaking(speaking)
        if speaking:
            self._set_hud_status("SPEAKING", "Reading response via edge-tts")
        elif not self._ptt_active:
            self._set_hud_status("IDLE", f"Ready ({self.stt.backend_label})")

    def _on_new_reply(self, text: str) -> None:
        logger.info(
            "New reply detected in %s (%d chars)", self.config.paths.reply_file_path, len(text)
        )
        if self._web_controller is not None:
            self._web_controller.on_antigravity_reply(text)
            return
        self.tts.speak(text)

    def _on_emergency_stopped(self, result: EmergencyStopResult) -> None:
        self._ptt_active = False
        self.hands_free.stop()
        self._on_audio_level(0.0)
        self._on_tts_level(0.0)
        if self._web_controller is not None:
            self._web_controller.on_pilot_call_state_change()
            self._web_controller.on_pilot_emergency_stop(result)
        killed_info = f"killed={len(result.killed_pids)}" if result.killed_pids else "no mcp proc"
        self._set_hud_status(
            "STOPPED (MCP CUT)",
            f"Cut via {result.source} ({result.elapsed_ms:.0f}ms, {killed_info})",
        )

    def toggle_mode(self) -> str:
        new_mode = self.dispatcher.toggle_mode()
        if self._web_controller is not None:
            self._web_controller.on_pilot_mode_change(new_mode)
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
        if self._web_controller is not None:
            self._web_controller.on_pilot_voice_guard_change(enabled)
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

        # Cut TTS if speaking so mic does not record TTS echo; yield Hands-Free stream cleanly
        self.tts.stop_immediately()
        self.hands_free.pause_for_ptt()
        try:
            self.recorder.start()
            ptt_label = self.config.hotkeys.push_to_talk.upper()
            self._set_hud_status("LISTENING", f"Release {ptt_label} to transcribe...")
        except Exception as exc:
            with self._lock:
                self._ptt_active = False
            self._on_audio_level(0.0)
            self.hands_free.resume_after_ptt()
            logger.error("Failed to start audio capture: %s", exc)
            self._set_hud_status("BLOCKED", f"Mic error: {exc}")

    def handle_push_to_talk_release(self) -> None:
        with self._lock:
            if not self._ptt_active:
                return
            self._ptt_active = False

        audio = self.recorder.stop()
        self._on_audio_level(0.0)
        self.hands_free.resume_after_ptt()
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
            if self._web_controller is not None:
                self._web_controller.on_pilot_mode_change("SAFE_PASTE")
            self._set_hud_status("IDLE", "Dispatch mode -> SAFE_PASTE")
            return None
        if match.action == "set_mode_auto":
            self.dispatcher.set_mode("AUTO_SEND")
            if self.hud is not None:
                self.hud.set_mode_label("AUTO_SEND")
            if self._web_controller is not None:
                self._web_controller.on_pilot_mode_change("AUTO_SEND")
            self._set_hud_status("IDLE", "Dispatch mode -> AUTO_SEND")
            return None
        if match.action == "expand_prompt":
            return match.payload
        return None

    def _process_recorded_audio(self, audio: np.ndarray) -> None:
        self._set_hud_status("THINKING", f"Transcribing ({self.stt.backend_label})...")
        ws_dir: Path | None = None
        recent_ctx: list[str] = []
        if self._web_controller is not None:
            ws_dir = self._web_controller._effective_workspace_dir()
            if hasattr(self.stt, "set_workspace_dir"):
                self.stt.set_workspace_dir(ws_dir)
            if hasattr(self._web_controller, "get_recent_context_snippets"):
                recent_ctx = self._web_controller.get_recent_context_snippets(limit=3)
        try:
            self.stt.last_result = None
            raw_transcript = self.stt.transcribe(audio)
            stt_res = self.stt.last_result
        except Exception as exc:
            logger.error("STT failed: %s", exc)
            self._set_hud_status("BLOCKED", f"STT error: {exc}")
            return

        if not raw_transcript:
            filtered_reason = stt_res.filtered_reason if stt_res is not None else None
            detail = (
                f"Filtered noise ({filtered_reason})" if filtered_reason else "No speech detected"
            )
            self._set_hud_status("IDLE", detail)
            return

        # 1. Layer 3 Voice Stop Intercept MUST run FIRST!
        if self.emergency_stop.check_voice_transcript(raw_transcript) is not None:
            return

        replay_id = ""
        if self._web_controller is not None and hasattr(self._web_controller, "store_voice_audio"):
            try:
                replay_id = self._web_controller.store_voice_audio(
                    audio, sample_rate=self.config.stt.sample_rate
                )
            except Exception:
                replay_id = ""

        # 2. Local Voice Macros / Control Intent Router (bypass LLM rewriting)
        macro_match = self.voice_macro_router.match(raw_transcript)
        if macro_match is not None:
            expanded = self._execute_macro(macro_match)
            if expanded is None:
                return
            if self._web_controller is not None:
                self._web_controller.handle_voice_transcript(
                    raw_transcript, expanded, replay_id=replay_id
                )
                return
            result = self.dispatcher.dispatch(expanded)
            if result.status in {"PASTED", "SENT"}:
                self._set_hud_status("IDLE", f"{result.status}: {expanded[:44]}")
            return

        # 3. v0.6.0 Scored Multi-Tier Desktop Automation Router (Fast Path -> Confirm -> GUI Handoff -> Chat)
        route_res = self.desktop_commander.route(
            raw_transcript,
            game_blocklist=self.config.dispatcher.game_blocklist,
            workspace_dir=ws_dir,
            mcp_enabled=(
                getattr(self._web_controller, "mcp_enabled", None)
                if self._web_controller is not None
                else None
            ),
        )
        if route_res.route == "fast_path" and route_res.fast_result is not None:
            desktop_res = route_res.fast_result
            self._set_hud_status("IDLE", f"Desktop: {desktop_res.summary[:56]}")
            if self._web_controller is not None:
                self._web_controller.on_desktop_command_executed(
                    raw_transcript,
                    desktop_res,
                    stt_ms=(stt_res.elapsed_ms if stt_res is not None else 0.0),
                    route_confidence=route_res.confidence,
                    replay_id=replay_id,
                )
            elif self.config.tts.enabled and desktop_res.summary:
                self.tts.speak(desktop_res.summary)
            return

        if route_res.route == "confirm_required":
            if self._web_controller is not None:
                self._web_controller.request_action_confirmation(
                    raw_transcript=raw_transcript,
                    route_res=route_res,
                    source="voice_confirm",
                )
                return
            self._set_hud_status("BLOCKED", f"Confirmation required: {route_res.reason}")
            return

        if route_res.route == "save_memory" and route_res.memory_content:
            if self._web_controller is not None:
                self._web_controller.handle_save_memory_voice(
                    raw_transcript=raw_transcript,
                    memory_content=route_res.memory_content,
                )
                return
            self._set_hud_status("IDLE", f"Noted: {route_res.memory_content[:44]}")
            return

        if route_res.route == "vision_chat":
            if self._web_controller is not None:
                self._web_controller.handle_vision_voice_command(
                    raw_transcript=raw_transcript,
                    vision_mode=route_res.vision_mode,
                    source="voice_vision",
                )
                return
            self._set_hud_status("IDLE", "Vision capture requires Desktop App mode")
            return

        if route_res.route == "gui_handoff":
            if self._web_controller is not None:
                self._web_controller.handle_gui_handoff(
                    raw_transcript=raw_transcript,
                    handoff_prompt=route_res.handoff_prompt,
                    desktop_context=route_res.desktop_context,
                    source="voice_gui",
                )
                return
            result = self.dispatcher.dispatch(route_res.handoff_prompt)
            if result.status in {"PASTED", "SENT"}:
                self._set_hud_status("IDLE", f"GUI Handoff ({result.status})")
            return

        # 4. Optional local LLM post-processing -> Web Chatbot or SafeDispatcher
        final_text = raw_transcript
        post_ms = 0.0
        stt_ms = stt_res.elapsed_ms if stt_res is not None else 0.0
        low_conf = bool(stt_res is not None and stt_res.avg_logprob < -0.65)
        if self.config.post_process.enabled:
            self._set_hud_status("THINKING", "Polishing transcript (local LLM)...")
            if "process" in self.post_processor.__dict__:
                post_res = self.post_processor.process(
                    raw_transcript, language=self.config.language
                )
            else:
                merged_glossary = self.stt.get_merged_glossary(workspace_dir=ws_dir)
                post_res = self.post_processor.process(
                    raw_transcript,
                    language=self.config.language,
                    recent_context=recent_ctx,
                    low_confidence=low_conf,
                    extra_glossary=merged_glossary,
                )
            final_text = post_res.text
            post_ms = post_res.elapsed_ms

        if self._web_controller is not None:
            self._web_controller.handle_voice_transcript(
                raw_transcript,
                final_text,
                stt_ms=stt_ms,
                post_process_ms=post_ms,
                route_tier="chat",
                route_confidence=1.0,
                replay_id=replay_id,
            )
            return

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
            if key == keyboard.Key.esc and (
                self.dispatcher.is_countdown_active or self.desktop_commander.is_countdown_active
            ):
                self._cancel_pending_actions()
                self._set_hud_status("IDLE", "Cancelled pending action (Esc)")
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
                    if self._web_controller is not None:
                        self._web_controller.on_pilot_stt_loaded(
                            self.stt.active_device,
                            self.stt.active_compute_type,
                        )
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
        self.hands_free.stop()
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
        description="Windows Desktop Voice Chatbot & 3-layer OS emergency stop for Antigravity.",
    )
    parser.add_argument(
        "--config-local", type=Path, default=None, help="Path to local override JSON."
    )
    parser.add_argument(
        "--mode", choices=["SAFE_PASTE", "AUTO_SEND"], default=None, help="Override dispatch mode."
    )
    parser.add_argument(
        "--app", action="store_true", help="Launch Desktop Voice Chatbot App (default)."
    )
    parser.add_argument(
        "--hud", action="store_true", help="Launch classic floating tkinter HUD only."
    )
    parser.add_argument(
        "--web-only", action="store_true", help="Run local chatbot server without opening a window."
    )
    parser.add_argument(
        "--mini-hud", action="store_true", help="Also show floating mini-HUD alongside Desktop App."
    )
    parser.add_argument(
        "--port", type=int, default=None, help="Preferred localhost port for Desktop App server."
    )
    parser.add_argument(
        "--no-hud", action="store_true", help="Run classic pilot headless without floating HUD."
    )
    parser.add_argument(
        "--no-preload", action="store_true", help="Skip background Whisper preload on startup."
    )
    parser.add_argument(
        "--smoke-hud", action="store_true", help="Launch HUD and auto-close after 1s."
    )
    parser.add_argument(
        "--check-stt", action="store_true", help="Load faster-whisper and print backend info."
    )
    parser.add_argument(
        "--allow-multiple", action="store_true", help="Allow multiple concurrent instances."
    )
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging.")
    return parser


def _run_desktop_chatbot_app(
    config: AppConfig,
    config_local_path: Path | None,
    open_window: bool,
    show_mini_hud: bool,
    port_override: int | None,
    preload_stt: bool,
) -> int:
    import uvicorn

    from .antigravity_runner import AntigravityCliRunner
    from .chat_store import ChatStore
    from .dispatcher import focus_target_window
    from .tray_icon import TrayCallbacks, WindowsTrayIcon
    from .web_server import (
        VoiceChatbotController,
        create_app,
        launch_desktop_app_window,
        pick_available_port,
        remove_runtime_instance,
        write_runtime_instance,
    )

    host = "127.0.0.1"
    preferred_port = port_override or config.ui.port
    port = pick_available_port(host=host, preferred_port=preferred_port)

    env_db_path = os.environ.get("AGY_VOICE_DB_PATH", "").strip()
    db_path = Path(env_db_path).resolve() if env_db_path else (config.paths.temp_dir / "chat_history.db")
    store = ChatStore(db_path)
    pilot = VoicePilotApp(config=config, use_hud=show_mini_hud)
    antigravity_runner = AntigravityCliRunner()

    # Wire CLI subprocess kill directly into 3-Layer Emergency Stop
    orig_cancel_dispatch = pilot.emergency_stop.on_cancel_dispatch

    def _cancel_dispatch_and_cli() -> None:
        if orig_cancel_dispatch is not None:
            orig_cancel_dispatch()
        antigravity_runner.kill_active()

    pilot.emergency_stop.on_cancel_dispatch = _cancel_dispatch_and_cli

    server_ref: dict[str, Any] = {"server": None}

    def _handle_shutdown_request() -> None:
        srv = server_ref.get("server")
        if srv is not None:
            srv.should_exit = True
        if pilot.hud is not None:
            pilot.hud.close()
        remove_runtime_instance(config.paths.temp_dir, expected_pid=os.getpid())
        pilot.stop_background_services()

    env_auth_token = os.environ.get("AGY_VOICE_AUTH_TOKEN", "").strip() or None
    controller = VoiceChatbotController(
        pilot_app=pilot,
        chat_store=store,
        config_local_path=config_local_path or (config.project_root / "config.local.json"),
        auth_token=env_auth_token,
        antigravity_runner=antigravity_runner,
        focus_window_fn=focus_target_window,
        on_shutdown_requested=_handle_shutdown_request,
    )
    fastapi_app = create_app(controller)
    app_url = f"http://{host}:{port}/?token={controller.auth_token}"

    uv_config = uvicorn.Config(
        app=fastapi_app,
        host=host,
        port=port,
        log_level="warning",
        access_log=False,
        log_config=None,
    )
    server = uvicorn.Server(uv_config)
    server_ref["server"] = server

    write_runtime_instance(config.paths.temp_dir, pid=os.getpid(), url=app_url, port=port)
    pilot.start_background_services(preload_stt=preload_stt)

    # Native Windows System Tray (gracefully no-op in --web-only / non-Windows / pytest)
    tray = WindowsTrayIcon(
        callbacks=TrayCallbacks(
            on_open_app=lambda: launch_desktop_app_window(
                url=app_url,
                app_window_mode=config.ui.app_window_mode,
            ),
            on_toggle_call_mode=lambda: controller.broadcast({"type": "toggle_call_mode"}),
            on_toggle_hands_free=lambda: pilot.set_hands_free(not pilot.hands_free.is_active),
            on_toggle_mcp=lambda: controller.toggle_mcp(None),
            on_emergency_stop=lambda: pilot.emergency_stop.trigger(source="system_tray"),
            on_quit=controller.request_server_shutdown,
            get_mcp_enabled=lambda: controller.mcp_enabled,
            get_hands_free=lambda: bool(pilot.hands_free.is_active),
        ),
        headless=not open_window,
    )
    controller.attach_tray_icon(tray)
    tray.start()

    print(f"agy-voice-pilot Desktop App listening at http://{host}:{port}", flush=True)
    logger.info("Desktop Voice Chatbot listening on http://%s:%d", host, port)

    if open_window:

        def _open_when_ready() -> None:
            for _ in range(40):
                if server.started:
                    break
                time.sleep(0.05)
            launch_mode = launch_desktop_app_window(
                url=app_url,
                app_window_mode=config.ui.app_window_mode,
            )
            logger.info("Launched Desktop UI (%s)", launch_mode)

        threading.Thread(target=_open_when_ready, name="agy-open-ui", daemon=True).start()

    try:
        if show_mini_hud and pilot.hud is not None:
            server_thread = threading.Thread(target=server.run, name="agy-uvicorn", daemon=True)
            server_thread.start()
            try:
                pilot.hud.run()
            finally:
                server.should_exit = True
                server_thread.join(timeout=3.0)
        else:
            server.run()
    except KeyboardInterrupt:
        pass
    finally:
        tray.stop()
        remove_runtime_instance(config.paths.temp_dir, expected_pid=os.getpid())
        controller.shutdown()
        pilot.stop_background_services()
        store.close()
    return 0


def _ensure_non_null_stdio() -> None:
    """Redirect None stdio streams (e.g. under pythonw.exe) to os.devnull."""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115


def main(argv: list[str] | None = None) -> int:
    _ensure_non_null_stdio()
    ensure_utf8_stdio()
    args = build_arg_parser().parse_args(argv)

    env_config_local = os.environ.get("AGY_VOICE_CONFIG_LOCAL", "").strip()
    effective_config_local = (
        args.config_local
        if args.config_local is not None
        else (Path(env_config_local) if env_config_local else None)
    )
    config = load_config(local_path=effective_config_local)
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
            is_desktop_app = not (args.hud or (args.no_hud and not args.app and not args.web_only))
            if is_desktop_app and not args.web_only:
                from .web_server import reopen_existing_instance

                if reopen_existing_instance(
                    config.paths.temp_dir,
                    app_window_mode=config.ui.app_window_mode,
                ):
                    logger.info("Re-opened existing agy-voice-pilot Desktop App window.")
                    return 0
            logger.warning("Another agy-voice-pilot instance is already running. Exiting cleanly.")
            return 0

    try:
        # Classic tkinter HUD or headless pilot mode
        if args.hud or (args.no_hud and not args.app and not args.web_only):
            app = VoicePilotApp(config=config, use_hud=not args.no_hud)
            app.run(preload_stt=not args.no_preload)
            return 0

        # Default v0.3.0 Desktop Voice Chatbot App (--app / --web-only / no flags)
        open_window = (not args.web_only) and bool(config.ui.auto_open_browser)
        show_mini_hud = bool(args.mini_hud or config.ui.show_mini_hud) and not args.no_hud
        return _run_desktop_chatbot_app(
            config=config,
            config_local_path=effective_config_local,
            open_window=open_window,
            show_mini_hud=show_mini_hud,
            port_override=args.port,
            preload_stt=not args.no_preload,
        )
    finally:
        if guard is not None:
            guard.release()


if __name__ == "__main__":
    raise SystemExit(main())
