"""pythonw.exe-safe entrypoint: Win32 single-instance mutex, global hotkeys, and clean shutdown."""

from __future__ import annotations

import argparse
import ctypes
import logging
import os
import signal
import sys
import threading
from collections.abc import Callable, Sequence
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from .antigravity_client import AntigravityClient
from .config import AppConfig, ensure_utf8_stdio, load_config
from .stt_tts import AudioRecorder, TTSEngine, WhisperSTTEngine

logger = logging.getLogger(__name__)

_MUTEX_NAME = "Local\\AGYVoicePilotV2Mutex"
_SHOW_EVENT_NAME = "Local\\AGYVoicePilotV2ShowEvent"
_ERROR_ALREADY_EXISTS = 183
_EVENT_MODIFY_STATE = 0x0002
_WAIT_OBJECT_0 = 0x00000000
_WM_HOTKEY = 0x0312
_HOTKEY_ID_TOGGLE = 0xA910
_MOD_ALT = 0x0001
_MOD_CONTROL = 0x0002
_MOD_SHIFT = 0x0004
_MOD_WIN = 0x0008
_MOD_NOREPEAT = 0x4000

_DEVNULL_HANDLES: list[Any] = []


def ensure_pythonw_safe_stdio() -> None:
    """Redirect None stdout/stderr to os.devnull so pythonw.exe never crashes on writes."""
    for attr in ("stdout", "stderr"):
        if getattr(sys, attr, None) is None:
            handle = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
            _DEVNULL_HANDLES.append(handle)
            setattr(sys, attr, handle)
    ensure_utf8_stdio()


def configure_logging(temp_dir: Path, verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    handlers: list[logging.Handler] = []
    try:
        temp_dir.mkdir(parents=True, exist_ok=True)
        log_path = temp_dir / "agy_voice_pilot.log"
        handlers.append(
            RotatingFileHandler(log_path, maxBytes=1_000_000, backupCount=2, encoding="utf-8")
        )
    except OSError:
        pass
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler(sys.stderr))
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )


class SingleInstanceGuard:
    """Win32 named mutex + named wakeup event to re-show the existing pill on second launch."""

    def __init__(
        self,
        mutex_name: str = _MUTEX_NAME,
        event_name: str = _SHOW_EVENT_NAME,
    ) -> None:
        self._mutex_name = mutex_name
        self._event_name = event_name
        self._mutex_handle: int | None = None
        self._event_handle: int | None = None
        self._stop_event = threading.Event()
        self._watch_thread: threading.Thread | None = None

    def acquire(self) -> bool:
        """Acquire primary instance lock; if already running, signal it to re-show and return False."""
        if sys.platform != "win32":
            return True

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        kernel32.CreateEventW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_bool,
            ctypes.c_bool,
            ctypes.c_wchar_p,
        ]
        kernel32.CreateEventW.restype = ctypes.c_void_p
        kernel32.OpenEventW.argtypes = [ctypes.c_uint32, ctypes.c_bool, ctypes.c_wchar_p]
        kernel32.OpenEventW.restype = ctypes.c_void_p
        kernel32.SetEvent.argtypes = [ctypes.c_void_p]
        kernel32.SetEvent.restype = ctypes.c_bool
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_bool

        handle = kernel32.CreateMutexW(None, False, self._mutex_name)
        err = ctypes.get_last_error()
        if not handle:
            logger.warning("CreateMutexW failed with error %d", err)
            return True

        if err == _ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            ev = kernel32.OpenEventW(_EVENT_MODIFY_STATE, False, self._event_name)
            if ev:
                kernel32.SetEvent(ev)
                kernel32.CloseHandle(ev)
            return False

        self._mutex_handle = int(handle)
        ev_handle = kernel32.CreateEventW(None, False, False, self._event_name)
        if ev_handle:
            self._event_handle = int(ev_handle)
        return True

    def start_wakeup_listener(self, on_wakeup: Callable[[], None]) -> None:
        """Listen for second-launch signals and invoke `on_wakeup`."""
        if sys.platform != "win32" or not self._event_handle:
            return
        self._stop_event.clear()
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel32.WaitForSingleObject.restype = ctypes.c_uint32

        def _watch() -> None:
            while not self._stop_event.is_set() and self._event_handle:
                rc = kernel32.WaitForSingleObject(ctypes.c_void_p(self._event_handle), 250)
                if rc == _WAIT_OBJECT_0 and not self._stop_event.is_set():
                    try:
                        on_wakeup()
                    except Exception:
                        logger.exception("Wakeup callback failed")

        self._watch_thread = threading.Thread(
            target=_watch, name="agy-instance-wakeup", daemon=True
        )
        self._watch_thread.start()

    def release(self) -> None:
        self._stop_event.set()
        if self._watch_thread is not None and self._watch_thread.is_alive():
            self._watch_thread.join(timeout=0.5)
        if sys.platform != "win32":
            return
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        for attr in ("_event_handle", "_mutex_handle"):
            handle = getattr(self, attr, None)
            if handle:
                try:
                    kernel32.CloseHandle(ctypes.c_void_p(handle))
                except Exception:
                    pass
                setattr(self, attr, None)


def _parse_win32_hotkey(combo: str) -> tuple[int, int] | None:
    """Parse combos like 'alt+space' or 'ctrl+shift+k' into (win32_mods, virtual_key)."""
    parts = [p.strip().lower() for p in combo.split("+") if p.strip()]
    if not parts:
        return None
    mods = 0
    key_token: str | None = None
    for part in parts:
        if part in {"alt", "option"}:
            mods |= _MOD_ALT
        elif part in {"ctrl", "control"}:
            mods |= _MOD_CONTROL
        elif part == "shift":
            mods |= _MOD_SHIFT
        elif part in {"win", "cmd", "super", "meta"}:
            mods |= _MOD_WIN
        else:
            key_token = part

    if not key_token:
        return None

    special_vk: dict[str, int] = {
        "space": 0x20,
        "tab": 0x09,
        "enter": 0x0D,
        "esc": 0x1B,
        "escape": 0x1B,
    }
    for fn in range(1, 25):
        special_vk[f"f{fn}"] = 0x6F + fn

    if key_token in special_vk:
        return mods, special_vk[key_token]
    if len(key_token) == 1 and key_token.isalnum():
        return mods, ord(key_token.upper())
    return None


def _normalize_pynput_key(key: Any) -> str:
    """Convert a pynput Key / KeyCode into a lowercase token string."""
    name = getattr(key, "name", None)
    if isinstance(name, str) and name:
        low = name.lower()
        if low in {"alt_l", "alt_r", "alt_gr"}:
            return "alt"
        if low in {"ctrl_l", "ctrl_r"}:
            return "ctrl"
        if low in {"shift_l", "shift_r"}:
            return "shift"
        if low in {"cmd", "cmd_l", "cmd_r"}:
            return "win"
        return low
    char = getattr(key, "char", None)
    if isinstance(char, str) and char:
        if char == " ":
            return "space"
        return char.lower()
    vk = getattr(key, "vk", None)
    if isinstance(vk, int):
        if vk == 0x20:
            return "space"
        if 0x70 <= vk <= 0x87:
            return f"f{vk - 0x6F}"
        if 0x30 <= vk <= 0x5A:
            return chr(vk).lower()
    return ""


class GlobalHotkeyManager:
    """Registers Alt+Space toggle (Win32 RegisterHotKey + pynput fallback) and F9 push-to-talk."""

    def __init__(
        self,
        toggle_hotkey: str,
        ptt_hotkey: str,
        on_toggle: Callable[[], None],
        on_ptt_press: Callable[[], None],
        on_ptt_release: Callable[[], None],
    ) -> None:
        self._toggle_combo = {
            "ctrl" if p in {"control"} else p
            for p in (tok.strip().lower() for tok in toggle_hotkey.split("+"))
            if p
        }
        self._toggle_raw = toggle_hotkey
        self._ptt_token = ptt_hotkey.strip().lower()
        self._on_toggle = on_toggle
        self._on_ptt_press = on_ptt_press
        self._on_ptt_release = on_ptt_release

        self._lock = threading.Lock()
        self._pressed: set[str] = set()
        self._ptt_down = False
        self._toggle_fired = False
        self._win32_registered = False
        self._native_filter: Any = None
        self._qt_app: Any = None
        self._listener: Any = None

    def start(self, qt_app: Any = None) -> None:
        self._qt_app = qt_app
        self._try_register_win32_toggle(qt_app)
        self._start_pynput_listener()

    def _try_register_win32_toggle(self, qt_app: Any) -> None:
        if sys.platform != "win32" or qt_app is None:
            return
        parsed = _parse_win32_hotkey(self._toggle_raw)
        if parsed is None:
            return
        mods, vk = parsed
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            if not user32.RegisterHotKey(None, _HOTKEY_ID_TOGGLE, mods | _MOD_NOREPEAT, vk):
                logger.info(
                    "Win32 RegisterHotKey(%s) unavailable (err=%d) — falling back to pynput.",
                    self._toggle_raw,
                    ctypes.get_last_error(),
                )
                return

            from ctypes import wintypes

            from PySide6.QtCore import QAbstractNativeEventFilter

            on_toggle = self._on_toggle

            class _Win32HotkeyFilter(QAbstractNativeEventFilter):
                def nativeEventFilter(self, event_type: Any, message: Any) -> tuple[bool, int]:
                    if event_type in (b"windows_generic_MSG", "windows_generic_MSG"):
                        try:
                            msg = wintypes.MSG.from_address(int(message))
                            if msg.message == _WM_HOTKEY and msg.wParam == _HOTKEY_ID_TOGGLE:
                                on_toggle()
                                return True, 0
                        except Exception:
                            pass
                    return False, 0

            self._native_filter = _Win32HotkeyFilter()
            qt_app.installNativeEventFilter(self._native_filter)
            self._win32_registered = True
            logger.info("Registered Win32 global hotkey: %s", self._toggle_raw)
        except Exception as exc:
            logger.warning("Win32 RegisterHotKey setup failed (%s) — using pynput.", exc)

    def _start_pynput_listener(self) -> None:
        try:
            from pynput import keyboard
        except Exception as exc:
            logger.warning("pynput unavailable: %s", exc)
            return

        def _on_press(key: Any) -> None:
            token = _normalize_pynput_key(key)
            if not token:
                return
            fire_ptt = False
            fire_toggle = False
            with self._lock:
                self._pressed.add(token)
                if token == self._ptt_token and not self._ptt_down:
                    self._ptt_down = True
                    fire_ptt = True
                if (
                    not self._win32_registered
                    and self._toggle_combo
                    and self._toggle_combo.issubset(self._pressed)
                    and not self._toggle_fired
                ):
                    self._toggle_fired = True
                    fire_toggle = True
            if fire_ptt:
                self._on_ptt_press()
            if fire_toggle:
                self._on_toggle()

        def _on_release(key: Any) -> None:
            token = _normalize_pynput_key(key)
            if not token:
                return
            release_ptt = False
            with self._lock:
                self._pressed.discard(token)
                if token == self._ptt_token and self._ptt_down:
                    self._ptt_down = False
                    release_ptt = True
                if self._toggle_fired and not self._toggle_combo.issubset(self._pressed):
                    self._toggle_fired = False
            if release_ptt:
                self._on_ptt_release()

        try:
            self._listener = keyboard.Listener(on_press=_on_press, on_release=_on_release)
            self._listener.daemon = True
            self._listener.start()
        except Exception as exc:
            logger.warning("Failed to start pynput global listener: %s", exc)

    def stop(self) -> None:
        if self._listener is not None:
            try:
                self._listener.stop()
            except Exception:
                pass
            self._listener = None

        if self._native_filter is not None and self._qt_app is not None:
            try:
                self._qt_app.removeNativeEventFilter(self._native_filter)
            except Exception:
                pass
            self._native_filter = None

        if self._win32_registered and sys.platform == "win32":
            try:
                ctypes.WinDLL("user32", use_last_error=True).UnregisterHotKey(
                    None, _HOTKEY_ID_TOGGLE
                )
            except Exception:
                pass
            self._win32_registered = False


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agy-voice-pilot",
        description="Ultra-minimal floating Copilot pill for Antigravity + /computer-use.",
    )
    parser.add_argument("--hidden", action="store_true", help="Start minimized to system tray.")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging.")
    parser.add_argument("--app", action="store_true", help=argparse.SUPPRESS)
    return parser


def run_app(config: AppConfig, *, start_hidden: bool = False) -> int:
    from PySide6.QtCore import QObject, QTimer, Signal
    from PySide6.QtWidgets import QApplication

    from .pill_ui import PillWindow

    app = QApplication.instance() or QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("AGY Voice Pilot")
    app.setApplicationVersion("2.0.0")

    class _SignalBridge(QObject):
        toggle_pill = Signal()
        show_pill = Signal()
        ptt_down = Signal()
        ptt_up = Signal()

    bridge = _SignalBridge()
    client = AntigravityClient()
    stt = WhisperSTTEngine(config)
    tts = TTSEngine(config)
    recorder = AudioRecorder(
        sample_rate=config.stt.sample_rate,
        input_device=config.stt.input_device,
    )

    hotkeys: GlobalHotkeyManager | None = None
    guard = SingleInstanceGuard()
    if not guard.acquire():
        logger.info("Another instance is already running — requested pill focus and exiting.")
        return 0

    cleaned_up = False

    def _cleanup() -> None:
        nonlocal cleaned_up
        if cleaned_up:
            return
        cleaned_up = True
        if hotkeys is not None:
            hotkeys.stop()
        pill.shutdown()
        guard.release()

    def _quit_app() -> None:
        _cleanup()
        app.quit()

    pill = PillWindow(
        config=config,
        client=client,
        stt=stt,
        tts=tts,
        recorder=recorder,
        on_quit=_quit_app,
    )

    bridge.toggle_pill.connect(pill.toggle_visibility)
    bridge.show_pill.connect(pill.show_and_focus)
    bridge.ptt_down.connect(pill.start_ptt_recording)
    bridge.ptt_up.connect(pill.stop_ptt_recording)

    guard.start_wakeup_listener(bridge.show_pill.emit)

    hotkeys = GlobalHotkeyManager(
        toggle_hotkey=config.toggle_hotkey,
        ptt_hotkey=config.ptt_hotkey,
        on_toggle=bridge.toggle_pill.emit,
        on_ptt_press=bridge.ptt_down.emit,
        on_ptt_release=bridge.ptt_up.emit,
    )
    hotkeys.start(app)

    app.aboutToQuit.connect(_cleanup)

    # Allow Ctrl+C graceful exit when launched from terminal
    sigint_timer = QTimer()
    sigint_timer.setInterval(250)
    sigint_timer.timeout.connect(lambda: None)
    sigint_timer.start()
    try:
        signal.signal(signal.SIGINT, lambda *_: _quit_app())
    except (ValueError, OSError):
        pass

    if not start_hidden:
        pill.show_and_focus()

    try:
        return int(app.exec())
    finally:
        sigint_timer.stop()
        _cleanup()


def main(argv: Sequence[str] | None = None) -> int:
    ensure_pythonw_safe_stdio()
    args = build_arg_parser().parse_args(argv)
    config = load_config()
    configure_logging(config.temp_dir, verbose=args.verbose)
    return run_app(config, start_hidden=args.hidden)


if __name__ == "__main__":
    raise SystemExit(main())
