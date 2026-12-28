"""3-layer OS-level Emergency Stop system for agy-voice-pilot.

Triggers:
  1. Global hard hotkey (default F12)
  2. Mouse Corner Failsafe: top-left corner (x <= 5, y <= 5) held continuously for 0.25s
  3. Voice Stop Intercept + optional Voice Guard hands-free background listener

Actions (< 100ms):
  - Abort active microphone recording, cancel pending dispatches, cut TTS output immediately
  - Locate and terminate (fallback kill) ONLY windows-mcp processes via psutil
    (strictly protecting Antigravity, VS Code, terminals, and OS shells)
  - Optionally send Ctrl+C to a whitelisted Antigravity/Terminal foreground window
  - Play short non-blocking confirmation beep and switch HUD to STOPPED (MCP CUT)
"""

from __future__ import annotations

import ctypes
import logging
import os
import re
import sys
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psutil

from .config import EmergencyStopConfig

logger = logging.getLogger(__name__)

PROTECTED_PROCESS_NAMES: frozenset[str] = frozenset(
    {
        "antigravity",
        "code",
        "code - insiders",
        "windowsterminal",
        "wt",
        "pwsh",
        "powershell",
        "cmd",
        "explorer",
        "conhost",
        "openconsole",
        "agy-voice-pilot",
        "system",
        "svchost",
        "csrss",
        "wininit",
        "lsass",
        "dwm",
    }
)

LAUNCHER_OR_INTERPRETER_NAMES: frozenset[str] = frozenset(
    {
        "uv",
        "uvx",
        "python",
        "pythonw",
        "python3",
        "python3.11",
        "python3.12",
        "python3.13",
        "python3.14",
    }
)

EXCLUDED_CMDLINE_MARKERS: tuple[str, ...] = (
    "pytest",
    "toggle_mcp",
    "agy_voice_pilot",
    "agy-voice-pilot",
)

STOP_SUFFIX_PARTICLES: frozenset[str] = frozenset(
    {
        "đi",
        "ngay",
        "nha",
        "nhé",
        "giúp",
        "nào",
        "lập",
        "tức",
        "now",
        "please",
        "immediately",
        "right",
    }
)

_STRIP_PUNCT_RE = re.compile(r"[^\w\sÀ-ỹ]", re.UNICODE)


def normalize_voice_text(text: str) -> str:
    """Lowercase, remove punctuation, and collapse whitespace for command matching."""
    cleaned = _STRIP_PUNCT_RE.sub(" ", text.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def is_stop_command(text: str, stop_keywords: Sequence[str]) -> bool:
    """Return True if transcribed speech is an emergency stop command.

    Designed to reliably intercept short urgent commands like 'dừng lại', 'stop',
    'hủy ngay', 'tắt ngay', 'abort', without false-triggering on long coding prompts
    such as 'hãy sửa màu nút stop trong css'.
    """
    normalized = normalize_voice_text(text)
    if not normalized:
        return False

    normalized_keywords = [normalize_voice_text(k) for k in stop_keywords if k and k.strip()]
    normalized_keywords = [k for k in normalized_keywords if k]
    if not normalized_keywords:
        return False

    # 1. Exact match
    if normalized in normalized_keywords:
        return True

    tokens = normalized.split()

    # 2. Starts with stop keyword followed solely by urgency/politeness particles
    for kw in sorted(normalized_keywords, key=len, reverse=True):
        if normalized.startswith(f"{kw} "):
            remainder = normalized[len(kw) :].strip().split()
            if remainder and all(tok in STOP_SUFFIX_PARTICLES for tok in remainder):
                return True

    # 3. Very short utterance (<= 3 words) containing a stop keyword on word boundaries
    if len(tokens) <= 3:
        for kw in normalized_keywords:
            pattern = rf"(?:^|\s){re.escape(kw)}(?:$|\s)"
            if re.search(pattern, normalized):
                return True

    return False


def _stem_lower(name: str | None) -> str:
    if not name:
        return ""
    base = Path(name).name.lower()
    if base.endswith(".exe"):
        return base[:-4]
    return base


def _token_targets_windows_mcp(token: str) -> bool:
    raw = token.strip().strip('"').strip("'").lower()
    if not raw:
        return False
    if raw in {"windows-mcp", "windows_mcp", "windows-mcp.exe", "windows_mcp.main"}:
        return True
    # Handle full script/executable paths like ...\Scripts\windows-mcp.exe
    normalized_path = raw.replace("\\", "/")
    base = normalized_path.rsplit("/", 1)[-1]
    if base in {"windows-mcp", "windows-mcp.exe", "windows_mcp", "windows_mcp.py"}:
        return True
    if "/windows-mcp/" in normalized_path or "/windows_mcp/" in normalized_path:
        return True
    return False


def is_windows_mcp_process(
    pid: int,
    name: str | None,
    cmdline: Sequence[str] | None,
    current_pid: int | None = None,
) -> bool:
    """Return True strictly for windows-mcp automation processes, never host apps/shells."""
    my_pid = os.getpid() if current_pid is None else current_pid
    if pid == my_pid:
        return False

    stem = _stem_lower(name)
    if stem in PROTECTED_PROCESS_NAMES:
        return False

    args = [str(arg) for arg in (cmdline or []) if arg is not None]
    joined_lower = " ".join(args).lower()
    if any(marker in joined_lower for marker in EXCLUDED_CMDLINE_MARKERS):
        return False

    if stem in {"windows-mcp", "windows_mcp"}:
        return True

    if stem in LAUNCHER_OR_INTERPRETER_NAMES:
        return any(_token_targets_windows_mcp(arg) for arg in args)

    return False


def terminate_windows_mcp_processes(
    process_iter_fn: Callable[[Sequence[str]], Iterable[Any]] | None = None,
    timeout_sec: float = 0.04,
    current_pid: int | None = None,
) -> list[int]:
    """Terminate (with kill fallback) ONLY running windows-mcp processes and their children."""
    iterator_fn = process_iter_fn or psutil.process_iter
    my_pid = os.getpid() if current_pid is None else current_pid
    matched_parents: list[Any] = []

    for proc in iterator_fn(["pid", "name", "cmdline"]):
        try:
            info = getattr(proc, "info", None)
            if isinstance(info, dict):
                pid = int(info.get("pid", -1))
                name = info.get("name")
                cmdline = info.get("cmdline")
            else:
                pid = int(proc.pid)
                name = proc.name()
                cmdline = proc.cmdline()
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, ValueError):
            continue

        if is_windows_mcp_process(pid=pid, name=name, cmdline=cmdline, current_pid=my_pid):
            matched_parents.append(proc)

    if not matched_parents:
        return []

    # Collect recursive children BEFORE their parents, skipping protected host processes
    ordered_targets: list[Any] = []
    seen_pids: set[int] = set()

    for parent in matched_parents:
        children_fn = getattr(parent, "children", None)
        if callable(children_fn):
            try:
                children = list(children_fn(recursive=True))
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                children = []
            for child in reversed(children):
                try:
                    c_pid = int(child.pid)
                    c_name = child.name()
                except (
                    psutil.NoSuchProcess,
                    psutil.AccessDenied,
                    psutil.ZombieProcess,
                    ValueError,
                ):
                    continue
                if c_pid == my_pid or c_pid in seen_pids:
                    continue
                if _stem_lower(c_name) in PROTECTED_PROCESS_NAMES:
                    continue
                seen_pids.add(c_pid)
                ordered_targets.append(child)

        try:
            p_pid = int(parent.pid)
        except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError):
            continue
        if p_pid not in seen_pids and p_pid != my_pid:
            seen_pids.add(p_pid)
            ordered_targets.append(parent)

    terminated_pids: list[int] = []
    alive: list[Any] = []

    for proc in ordered_targets:
        try:
            pid = int(proc.pid)
            proc.terminate()
            terminated_pids.append(pid)
            alive.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    if alive and timeout_sec > 0:
        deadline = time.monotonic() + timeout_sec
        for proc in alive:
            remaining = max(0.0, deadline - time.monotonic())
            try:
                proc.wait(timeout=remaining)
            except psutil.TimeoutExpired:
                try:
                    proc.kill()
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
            except Exception:
                # Support lightweight mocks whose wait() raises TimeoutError
                try:
                    proc.kill()
                except Exception:
                    pass

    return terminated_pids


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


_PRIVATE_USER32: Any | None = None


def _get_private_user32() -> Any:
    """Return a module-private user32 WinDLL isolated from shared ctypes.windll mutations."""
    global _PRIVATE_USER32
    if _PRIVATE_USER32 is None:
        dll = ctypes.WinDLL("user32", use_last_error=True)
        dll.GetCursorPos.argtypes = [ctypes.POINTER(_POINT)]
        dll.GetCursorPos.restype = ctypes.c_int
        _PRIVATE_USER32 = dll
    return _PRIVATE_USER32


def get_cursor_position() -> tuple[int, int]:
    """Read current Windows screen cursor coordinates via a private Win32 user32 handle."""
    if sys.platform != "win32":
        return (9999, 9999)

    pt = _POINT()
    if _get_private_user32().GetCursorPos(ctypes.byref(pt)):
        return int(pt.x), int(pt.y)
    return (9999, 9999)


def play_emergency_beep_async() -> None:
    """Play a brief non-blocking confirmation beep on Windows."""
    if sys.platform != "win32":
        return

    def _beep() -> None:
        try:
            import winsound

            winsound.Beep(920, 110)
        except Exception:
            pass

    threading.Thread(target=_beep, name="agy-estop-beep", daemon=True).start()


class MouseCornerFailsafe:
    """Detects holding cursor inside primary top-left corner (0 <= x <= threshold, 0 <= y <= threshold)."""

    def __init__(
        self,
        threshold_px: int = 5,
        hold_sec: float = 0.25,
        poll_interval_sec: float = 0.025,
        enabled: bool = True,
        on_trigger: Callable[[str], Any] | None = None,
        cursor_pos_fn: Callable[[], tuple[int, int]] = get_cursor_position,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.threshold_px = threshold_px
        self.hold_sec = hold_sec
        self.poll_interval_sec = max(0.01, poll_interval_sec)
        self.enabled = enabled
        self.on_trigger = on_trigger
        self._cursor_pos_fn = cursor_pos_fn
        self._clock_fn = clock_fn

        self._entered_at: float | None = None
        self._latched = False
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def evaluate_position(self, x: int, y: int, now: float | None = None) -> bool:
        """Pure state-machine evaluation; returns True on the exact tick failsafe fires."""
        if not self.enabled:
            self._entered_at = None
            self._latched = False
            return False

        timestamp = self._clock_fn() if now is None else now
        in_corner = (0 <= x <= self.threshold_px) and (0 <= y <= self.threshold_px)

        if not in_corner:
            self._entered_at = None
            self._latched = False
            return False

        if self._latched:
            return False

        if self._entered_at is None:
            self._entered_at = timestamp
            if self.hold_sec <= 0:
                self._latched = True
                return True
            return False

        if (timestamp - self._entered_at) >= self.hold_sec:
            self._latched = True
            return True

        return False

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()

        def _loop() -> None:
            while not self._stop_event.is_set():
                if self.enabled:
                    x, y = self._cursor_pos_fn()
                    if self.evaluate_position(x, y):
                        logger.warning(
                            "Mouse Corner Failsafe triggered at (%d, %d)",
                            x,
                            y,
                        )
                        if self.on_trigger is not None:
                            try:
                                self.on_trigger("mouse_corner")
                            except Exception:
                                logger.exception("MouseCornerFailsafe callback failed")
                time.sleep(self.poll_interval_sec)

        self._thread = threading.Thread(target=_loop, name="agy-corner-failsafe", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None


@dataclass(frozen=True)
class EmergencyStopResult:
    source: str
    killed_pids: list[int]
    ctrl_c_sent: bool
    elapsed_ms: float


class EmergencyStopController:
    """Coordinates all 3 emergency-stop layers and executes OS-level cut in < 100ms."""

    def __init__(
        self,
        config: EmergencyStopConfig,
        on_cancel_recording: Callable[[], None] | None = None,
        on_cancel_dispatch: Callable[[], None] | None = None,
        on_stop_tts: Callable[[], None] | None = None,
        on_stopped: Callable[[EmergencyStopResult], None] | None = None,
        is_ctrl_c_target_fn: Callable[[], bool] | None = None,
        send_ctrl_c_fn: Callable[[], bool] | None = None,
        process_iter_fn: Callable[[Sequence[str]], Iterable[Any]] | None = None,
        beep_fn: Callable[[], None] | None = None,
    ) -> None:
        self.config = config
        self.on_cancel_recording = on_cancel_recording
        self.on_cancel_dispatch = on_cancel_dispatch
        self.on_stop_tts = on_stop_tts
        self.on_stopped = on_stopped
        self.is_ctrl_c_target_fn = is_ctrl_c_target_fn
        self.send_ctrl_c_fn = send_ctrl_c_fn
        self._process_iter_fn = process_iter_fn
        self._beep_fn = beep_fn or play_emergency_beep_async
        self._lock = threading.Lock()
        self.last_result: EmergencyStopResult | None = None

    def check_voice_transcript(self, text: str) -> EmergencyStopResult | None:
        """Intercept stop keywords before any text reaches the dispatcher/chat."""
        if is_stop_command(text, self.config.stop_keywords):
            return self.trigger(source=f"voice:{normalize_voice_text(text)}")
        return None

    def trigger(self, source: str = "manual") -> EmergencyStopResult:
        """Execute full emergency stop sequence immediately."""
        started = time.perf_counter()
        with self._lock:
            # 1. Cut recording, queued sends, and TTS output immediately
            for action_name, action in (
                ("cancel_recording", self.on_cancel_recording),
                ("cancel_dispatch", self.on_cancel_dispatch),
                ("stop_tts", self.on_stop_tts),
            ):
                if action is not None:
                    try:
                        action()
                    except Exception:
                        logger.exception("Emergency stop hook '%s' failed", action_name)

            # 2. Terminate windows-mcp automation processes at OS level
            killed_pids = terminate_windows_mcp_processes(
                process_iter_fn=self._process_iter_fn,
                timeout_sec=0.04,
            )

            # 3. Optionally send Ctrl+C only if a whitelisted target window is active
            ctrl_c_sent = False
            if self.config.send_ctrl_c_on_stop and self.send_ctrl_c_fn is not None:
                try:
                    should_send = (
                        True
                        if self.is_ctrl_c_target_fn is None
                        else bool(self.is_ctrl_c_target_fn())
                    )
                    if should_send:
                        ctrl_c_sent = bool(self.send_ctrl_c_fn())
                except Exception:
                    logger.exception("Emergency stop Ctrl+C failed")

            # 4. Non-blocking audible feedback
            if self.config.beep_on_stop and self._beep_fn is not None:
                try:
                    self._beep_fn()
                except Exception:
                    pass

            elapsed_ms = (time.perf_counter() - started) * 1000.0
            result = EmergencyStopResult(
                source=source,
                killed_pids=killed_pids,
                ctrl_c_sent=ctrl_c_sent,
                elapsed_ms=elapsed_ms,
            )
            self.last_result = result

        logger.warning(
            "EMERGENCY STOP [%s] completed in %.1fms | killed windows-mcp PIDs=%s | ctrl_c=%s",
            source,
            elapsed_ms,
            killed_pids,
            ctrl_c_sent,
        )

        if self.on_stopped is not None:
            try:
                self.on_stopped(result)
            except Exception:
                logger.exception("on_stopped HUD callback failed")

        return result
