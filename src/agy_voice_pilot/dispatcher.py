"""Safe text dispatcher with window whitelist, anti-cheat game hard-block, and cancellable AUTO_SEND."""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import psutil

from .config import DispatcherConfig

logger = logging.getLogger(__name__)

DispatchMode = Literal["SAFE_PASTE", "AUTO_SEND"]

# Win32 constants
_CF_UNICODETEXT = 13
_GMEM_MOVEABLE = 0x0002
_INPUT_KEYBOARD = 1
_KEYEVENTF_KEYUP = 0x0002
_SW_SHOW = 5
_SW_RESTORE = 9
_VK_CONTROL = 0x11
_VK_RETURN = 0x0D
_VK_C = 0x43
_VK_V = 0x56
_VK_SHIFT = 0x10
_VK_MENU = 0x12


@dataclass(frozen=True)
class WindowInfo:
    pid: int
    process_name: str
    title: str
    hwnd: int = 0

    @property
    def process_stem(self) -> str:
        base = Path(self.process_name).name.lower() if self.process_name else ""
        return base[:-4] if base.endswith(".exe") else base


@dataclass(frozen=True)
class DispatchDecision:
    allowed: bool
    reason: str
    mode: DispatchMode
    window: WindowInfo


@dataclass(frozen=True)
class DispatchResult:
    status: Literal["SENT", "PASTED", "BLOCKED", "CANCELLED", "EMPTY"]
    reason: str
    window: WindowInfo | None = None


# ---- Win32 ctypes helpers (only executed on Windows) ----

if sys.platform == "win32":
    from ctypes import wintypes

    ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32

    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class _HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", wintypes.DWORD),
            ("wParamL", wintypes.WORD),
            ("wParamH", wintypes.WORD),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [
            ("mi", _MOUSEINPUT),
            ("ki", _KEYBDINPUT),
            ("hi", _HARDWAREINPUT),
        ]

    class _INPUT(ctypes.Structure):
        _fields_ = [
            ("type", wintypes.DWORD),
            ("union", _INPUT_UNION),
        ]

    _user32 = ctypes.windll.user32
    _kernel32 = ctypes.windll.kernel32

    _kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    _kernel32.GlobalAlloc.restype = ctypes.c_void_p
    _kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    _kernel32.GlobalLock.restype = ctypes.c_void_p
    _kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    _kernel32.GlobalUnlock.restype = wintypes.BOOL
    _kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    _kernel32.GlobalFree.restype = ctypes.c_void_p

    _user32.OpenClipboard.argtypes = [wintypes.HWND]
    _user32.OpenClipboard.restype = wintypes.BOOL
    _user32.CloseClipboard.argtypes = []
    _user32.CloseClipboard.restype = wintypes.BOOL
    _user32.EmptyClipboard.argtypes = []
    _user32.EmptyClipboard.restype = wintypes.BOOL
    _user32.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
    _user32.SetClipboardData.restype = ctypes.c_void_p
    _user32.GetClipboardData.argtypes = [wintypes.UINT]
    _user32.GetClipboardData.restype = ctypes.c_void_p
    _user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
    _user32.SendInput.restype = wintypes.UINT


def get_foreground_window_info() -> WindowInfo:
    """Return foreground window HWND, title, PID, and executable name on Windows."""
    if sys.platform != "win32":
        return WindowInfo(pid=0, process_name="", title="", hwnd=0)

    hwnd = int(_user32.GetForegroundWindow())
    if not hwnd:
        return WindowInfo(pid=0, process_name="", title="", hwnd=0)

    length = int(_user32.GetWindowTextLengthW(hwnd))
    title = ""
    if length > 0:
        buf = ctypes.create_unicode_buffer(length + 1)
        _user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value

    pid_val = wintypes.DWORD(0)
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
    pid = int(pid_val.value)

    proc_name = ""
    if pid > 0:
        try:
            proc_name = psutil.Process(pid).name()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            proc_name = ""

    return WindowInfo(pid=pid, process_name=proc_name, title=title, hwnd=hwnd)


def _enum_visible_windows() -> list[WindowInfo]:
    """Enumerate visible top-level Windows desktop windows with titles and process names."""
    if sys.platform != "win32":
        return []

    windows: list[WindowInfo] = []
    enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _callback(hwnd: int, _lparam: int) -> bool:
        if not _user32.IsWindowVisible(hwnd):
            return True
        length = int(_user32.GetWindowTextLengthW(hwnd))
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        _user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title:
            return True

        pid_val = wintypes.DWORD(0)
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
        pid = int(pid_val.value)
        proc_name = ""
        if pid > 0:
            try:
                proc_name = psutil.Process(pid).name()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                proc_name = ""
        windows.append(WindowInfo(pid=pid, process_name=proc_name, title=title, hwnd=int(hwnd)))
        return True

    _user32.EnumWindows(enum_proc_type(_callback), 0)
    return windows


def _activate_hwnd(hwnd: int) -> bool:
    """Restore (if minimized) and bring a Windows HWND to foreground."""
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        if _user32.IsIconic(hwnd):
            _user32.ShowWindow(hwnd, _SW_RESTORE)
        else:
            _user32.ShowWindow(hwnd, _SW_SHOW)
        _user32.BringWindowToTop(hwnd)
        return bool(_user32.SetForegroundWindow(hwnd))
    except Exception:
        logger.debug("Failed to activate HWND %s", hwnd, exc_info=True)
        return False


def focus_target_window(
    preferred_stems: tuple[str, ...] = ("antigravity", "code", "windowsterminal"),
    exclude_title_substrings: tuple[str, ...] = ("agy-voice-pilot", "antigravity voice chatbot"),
    enum_windows_fn: Callable[[], list[WindowInfo]] | None = None,
    activate_hwnd_fn: Callable[[int], bool] | None = None,
) -> WindowInfo | None:
    """Focus the best matching Antigravity / IDE / Terminal window, excluding the voice pilot UI."""
    enumerator = enum_windows_fn or _enum_visible_windows
    activator = activate_hwnd_fn or _activate_hwnd

    my_pid = os.getpid()
    excluded = tuple(s.strip().lower() for s in exclude_title_substrings if s and s.strip())
    browser_stems = {"msedge", "chrome", "firefox", "brave", "opera", "chromium"}
    self_ui_stems = browser_stems | {"python", "pythonw"}

    candidates: list[WindowInfo] = []
    for win in enumerator():
        if win.pid == my_pid:
            continue
        title_lower = (win.title or "").lower()
        if "antigravity voice chatbot" in title_lower:
            continue
        if win.process_stem in self_ui_stems and any(ex in title_lower for ex in excluded):
            continue
        candidates.append(win)

    normalized_stems = tuple(_normalize_match_entry(s) for s in preferred_stems if s and s.strip())

    # 1. Exact process_stem priority match
    for target_stem in normalized_stems:
        for win in candidates:
            if win.process_stem == target_stem:
                activator(win.hwnd)
                return win

    # 2. Fallback: non-browser window whose title contains "antigravity"
    if "antigravity" in normalized_stems:
        for win in candidates:
            if win.process_stem not in browser_stems and "antigravity" in (win.title or "").lower():
                activator(win.hwnd)
                return win

    return None


def get_clipboard_text() -> str:
    """Read Unicode text from the Windows clipboard safely."""
    if sys.platform != "win32":
        return ""

    for _ in range(5):
        if _user32.OpenClipboard(None):
            try:
                handle = _user32.GetClipboardData(_CF_UNICODETEXT)
                if not handle:
                    return ""
                ptr = _kernel32.GlobalLock(handle)
                if not ptr:
                    return ""
                try:
                    return ctypes.wstring_at(ptr)
                finally:
                    _kernel32.GlobalUnlock(handle)
            finally:
                _user32.CloseClipboard()
        time.sleep(0.02)
    return ""


def set_clipboard_text(text: str) -> bool:
    """Write Unicode text into the Windows clipboard safely."""
    if sys.platform != "win32":
        return False

    encoded = (text + "\0").encode("utf-16-le")
    for _ in range(5):
        if _user32.OpenClipboard(None):
            hglobal = None
            try:
                _user32.EmptyClipboard()
                hglobal = _kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(encoded))
                if not hglobal:
                    return False
                ptr = _kernel32.GlobalLock(hglobal)
                if not ptr:
                    _kernel32.GlobalFree(hglobal)
                    return False
                try:
                    ctypes.memmove(ptr, encoded, len(encoded))
                finally:
                    _kernel32.GlobalUnlock(hglobal)
                if not _user32.SetClipboardData(_CF_UNICODETEXT, hglobal):
                    _kernel32.GlobalFree(hglobal)
                    return False
                # Ownership transferred to OS on success
                hglobal = None
                return True
            finally:
                _user32.CloseClipboard()
        time.sleep(0.02)
    return False


def _make_key_input(vk: int, key_up: bool = False) -> _INPUT:
    flags = _KEYEVENTF_KEYUP if key_up else 0
    return _INPUT(
        type=_INPUT_KEYBOARD,
        union=_INPUT_UNION(ki=_KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=0)),
    )


def _send_key_sequence(events: list[tuple[int, bool]]) -> bool:
    if sys.platform != "win32":
        return False
    arr = (_INPUT * len(events))(*(_make_key_input(vk, up) for vk, up in events))
    sent = _user32.SendInput(len(events), arr, ctypes.sizeof(_INPUT))
    return int(sent) == len(events)


def send_ctrl_v() -> bool:
    return _send_key_sequence(
        [
            (_VK_CONTROL, False),
            (_VK_V, False),
            (_VK_V, True),
            (_VK_CONTROL, True),
        ]
    )


def send_enter() -> bool:
    return _send_key_sequence([(_VK_RETURN, False), (_VK_RETURN, True)])


def send_ctrl_c() -> bool:
    return _send_key_sequence(
        [
            (_VK_SHIFT, True),
            (_VK_MENU, True),
            (_VK_CONTROL, False),
            (_VK_C, False),
            (_VK_C, True),
            (_VK_CONTROL, True),
        ]
    )


def _normalize_match_entry(entry: str) -> str:
    cleaned = entry.strip().lower()
    return cleaned[:-4] if cleaned.endswith(".exe") else cleaned


def matches_window_list(window: WindowInfo, entries: list[str]) -> str | None:
    """Return the first matching entry by exact process stem, or multi-word title substring."""
    stem = window.process_stem
    proc_lower = (window.process_name or "").lower()
    title_lower = (window.title or "").lower()

    for raw_entry in entries:
        target = _normalize_match_entry(raw_entry)
        if not target:
            continue
        if stem == target or proc_lower == target or proc_lower == f"{target}.exe":
            return raw_entry
        if " " in target and target in title_lower:
            return raw_entry
    return None


class SafeDispatcher:
    """Controls pasting/sending transcribed voice text with strict game-block & whitelist guards."""

    def __init__(
        self,
        config: DispatcherConfig,
        get_window_fn: Callable[[], WindowInfo] = get_foreground_window_info,
        set_clipboard_fn: Callable[[str], bool] = set_clipboard_text,
        get_clipboard_fn: Callable[[], str] = get_clipboard_text,
        paste_fn: Callable[[], bool] = send_ctrl_v,
        enter_fn: Callable[[], bool] = send_enter,
        on_status: Callable[[str, str], None] | None = None,
        on_countdown: Callable[[str, float, float], None] | None = None,
    ) -> None:
        self.config = config
        self._get_window_fn = get_window_fn
        self._set_clipboard_fn = set_clipboard_fn
        self._get_clipboard_fn = get_clipboard_fn
        self._paste_fn = paste_fn
        self._enter_fn = enter_fn
        self._on_status = on_status
        self._on_countdown = on_countdown

        default_mode = config.default_mode.upper()
        self._mode: DispatchMode = "AUTO_SEND" if default_mode == "AUTO_SEND" else "SAFE_PASTE"
        self._cancel_event = threading.Event()
        self._countdown_active = False
        self._lock = threading.Lock()

    @property
    def mode(self) -> DispatchMode:
        with self._lock:
            return self._mode

    @property
    def is_countdown_active(self) -> bool:
        with self._lock:
            return self._countdown_active

    def set_mode(self, mode: DispatchMode) -> None:
        with self._lock:
            self._mode = "AUTO_SEND" if mode == "AUTO_SEND" else "SAFE_PASTE"

    def toggle_mode(self) -> DispatchMode:
        with self._lock:
            self._mode = "AUTO_SEND" if self._mode == "SAFE_PASTE" else "SAFE_PASTE"
            return self._mode

    def cancel_pending(self) -> None:
        """Immediately cancel any active AUTO_SEND countdown or queued dispatch."""
        self._cancel_event.set()

    def is_whitelisted_window(self, window: WindowInfo | None = None) -> bool:
        win = window or self._get_window_fn()
        if matches_window_list(win, self.config.game_blocklist):
            return False
        return matches_window_list(win, self.config.window_whitelist) is not None

    def evaluate_window(
        self,
        window: WindowInfo,
        mode: DispatchMode | None = None,
    ) -> DispatchDecision:
        """Determine whether dispatching into `window` is safe under the active mode."""
        active_mode = mode or self.mode

        # 1. Hard-block anti-cheat games in ALL modes (SAFE_PASTE and AUTO_SEND)
        blocked_game = matches_window_list(window, self.config.game_blocklist)
        if blocked_game is not None:
            return DispatchDecision(
                allowed=False,
                reason=f"BLOCKED_GAME:{blocked_game}",
                mode=active_mode,
                window=window,
            )

        # 2. Enforce whitelist in AUTO_SEND (and optionally SAFE_PASTE if strict)
        whitelisted = matches_window_list(window, self.config.window_whitelist)
        if active_mode == "AUTO_SEND" and whitelisted is None:
            return DispatchDecision(
                allowed=False,
                reason="OUTSIDE_WHITELIST",
                mode=active_mode,
                window=window,
            )

        if (
            active_mode == "SAFE_PASTE"
            and self.config.strict_whitelist_in_safe_paste
            and whitelisted is None
        ):
            return DispatchDecision(
                allowed=False,
                reason="OUTSIDE_WHITELIST",
                mode=active_mode,
                window=window,
            )

        return DispatchDecision(
            allowed=True,
            reason=f"ALLOWED:{whitelisted or 'SAFE_PASTE'}",
            mode=active_mode,
            window=window,
        )

    def _emit_status(self, state: str, detail: str = "") -> None:
        if self._on_status is not None:
            try:
                self._on_status(state, detail)
            except Exception:
                logger.exception("Dispatcher status callback failed")

    def _emit_countdown(self, preview: str, remaining: float, total: float) -> None:
        if self._on_countdown is not None:
            try:
                self._on_countdown(preview, remaining, total)
            except Exception:
                logger.exception("Dispatcher countdown callback failed")

    def dispatch(self, text: str) -> DispatchResult:
        """Paste or auto-send `text` into the focused window after safety checks."""
        cleaned = text.strip()
        if not cleaned:
            return DispatchResult(status="EMPTY", reason="EMPTY_TEXT")

        self._cancel_event.clear()
        window = self._get_window_fn()
        decision = self.evaluate_window(window)

        if not decision.allowed:
            self._emit_status(
                "BLOCKED", f"{decision.reason} ({window.process_name or window.title})"
            )
            return DispatchResult(status="BLOCKED", reason=decision.reason, window=window)

        if decision.mode == "AUTO_SEND":
            countdown = max(0.0, float(self.config.auto_send_countdown_sec))
            if countdown > 0:
                with self._lock:
                    self._countdown_active = True
                try:
                    self._emit_status("THINKING", "")
                    deadline = time.monotonic() + countdown
                    while True:
                        if self._cancel_event.is_set():
                            return DispatchResult(
                                status="CANCELLED",
                                reason="EMERGENCY_CANCELLED",
                                window=window,
                            )
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        self._emit_countdown(cleaned, remaining, countdown)
                        if self._cancel_event.wait(timeout=min(0.05, remaining)):
                            return DispatchResult(
                                status="CANCELLED",
                                reason="EMERGENCY_CANCELLED",
                                window=window,
                            )
                finally:
                    with self._lock:
                        self._countdown_active = False
                    self._emit_countdown("", 0.0, countdown)

            # Re-verify foreground window after countdown to prevent Alt-Tab race conditions
            window = self._get_window_fn()
            decision = self.evaluate_window(window, mode="AUTO_SEND")
            if not decision.allowed:
                self._emit_status("BLOCKED", f"Focus changed: {decision.reason}")
                return DispatchResult(status="BLOCKED", reason=decision.reason, window=window)

        if self._cancel_event.is_set():
            return DispatchResult(status="CANCELLED", reason="EMERGENCY_CANCELLED", window=window)

        previous_clip = self._get_clipboard_fn() if self.config.restore_clipboard else ""
        if not self._set_clipboard_fn(cleaned):
            return DispatchResult(status="BLOCKED", reason="CLIPBOARD_WRITE_FAILED", window=window)

        self._paste_fn()
        if decision.mode == "AUTO_SEND":
            time.sleep(0.05)
            if self._cancel_event.is_set():
                return DispatchResult(
                    status="CANCELLED", reason="EMERGENCY_CANCELLED", window=window
                )
            self._enter_fn()
            result_status: Literal["SENT", "PASTED"] = "SENT"
        else:
            result_status = "PASTED"

        if self.config.restore_clipboard and previous_clip:
            time.sleep(0.06)
            self._set_clipboard_fn(previous_clip)

        return DispatchResult(status=result_status, reason=decision.reason, window=window)
