"""Instant (<25ms, 0-token) local Windows command router with strict AI-passthrough guard."""

from __future__ import annotations

import ctypes
import os
import re
import sys
import time
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .quick_launch import FastAppLauncher
from .ui_inspector import (
    UIElement,
    click_element,
    find_element_by_name,
    get_foreground_hwnd,
    inspect_window,
)

# Win32 SendInput constants
_INPUT_MOUSE = 0
_INPUT_KEYBOARD = 1
_MOUSEEVENTF_WHEEL = 0x0800
_WHEEL_DELTA = 120
_KEYEVENTF_EXTENDEDKEY = 0x0001
_KEYEVENTF_KEYUP = 0x0002

# Win32 Virtual-Key codes for Volume & Media
VK_VOLUME_MUTE = 0xAD
VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF
VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_PLAY_PAUSE = 0xB3

_VK_MAP: dict[str, int] = {
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "shift": 0x10,
    "win": 0x5B,
    "windows": 0x5B,
    "meta": 0x5B,
    "super": 0x5B,
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "backspace": 0x08,
    "bksp": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "insert": 0x2D,
    "ins": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pgup": 0x21,
    "pagedown": 0x22,
    "pgdn": 0x22,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
    **{chr(c): c - 32 for c in range(ord("a"), ord("z") + 1)},
    **{str(d): 0x30 + d for d in range(10)},
}

_CANONICAL_MODS: dict[str, str] = {
    "ctrl": "ctrl",
    "control": "ctrl",
    "alt": "alt",
    "shift": "shift",
    "win": "win",
    "windows": "win",
    "meta": "win",
    "super": "win",
}

_EXTENDED_VKS: frozenset[int] = frozenset(
    {0x5B, 0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E}
)

_BLOCKED_COMBOS: frozenset[frozenset[str]] = frozenset(
    {
        frozenset({"ctrl", "alt", "delete"}),
        frozenset({"ctrl", "alt", "del"}),
        frozenset({"alt", "f4"}),
        frozenset({"win", "l"}),
    }
)

# Strict exclusion guard: multi-step, questions, coding requests, slash prefixes fall through to AI
_EXCLUDE_PUNCT_RE = re.compile(r"[?？,;\n]|->")
_EXCLUDE_PHRASE_RE = re.compile(
    r"\b(?:"
    r"rồi|sau\s+đó|and\s+then|then|"
    r"là\s+gì|như\s+thế\s+nào|tại\s+sao|how\s+to|what\s+is|why|explain|giải\s+thích|hướng\s+dẫn|"
    r"viết|code|script|python|debug|fix|sửa|tạo|write|create|"
    r"và\s+(?:tìm|gõ|mở|nhắn|chụp|cuộn|bấm|nhấn|play|open|scroll|press)"
    r")\b",
    re.IGNORECASE,
)

# Command matchers (VN + EN, clean single-intent only)
_SCREENSHOT_RE = re.compile(
    r"^(?:(?:take\s+(?:a\s+)?)?screenshot|capture\s+screen|chụp\s+(?:ảnh\s+)?màn\s+hình)$",
    re.IGNORECASE,
)
_FOLDER_RE = re.compile(
    r"^(?:open|mở)\s+(?:(?:folder|thư\s+mục)\s+)?"
    r"(downloads|tải\s+xuống|desktop|màn\s+hình\s+chính|documents|tài\s+liệu|"
    r"pictures|hình\s+ảnh|ảnh|videos|video)$",
    re.IGNORECASE,
)
_VOL_UP_RE = re.compile(
    r"^(?:vol(?:ume)?\s+up|tăng\s+âm(?:\s+lượng)?|to\s+tiếng(?:\s+lên)?)(?:\s+(\d+))?$",
    re.IGNORECASE,
)
_VOL_DOWN_RE = re.compile(
    r"^(?:vol(?:ume)?\s+down|giảm\s+âm(?:\s+lượng)?|nhỏ\s+tiếng(?:\s+lại)?)(?:\s+(\d+))?$",
    re.IGNORECASE,
)
_MUTE_RE = re.compile(
    r"^(?:mute|unmute|toggle\s+mute|tắt\s+tiếng|bật\s+tiếng|tắt\s+âm|bật\s+âm)$",
    re.IGNORECASE,
)
_PLAY_PAUSE_RE = re.compile(
    r"^(?:play\s*/?\s*pause|play|pause|tạm\s+dừng|phát\s+nhạc|dừng\s+nhạc)$",
    re.IGNORECASE,
)
_NEXT_TRACK_RE = re.compile(
    r"^(?:next\s+(?:track|song)|bài\s+(?:tiếp|sau)|chuyển\s+bài)$",
    re.IGNORECASE,
)
_PREV_TRACK_RE = re.compile(
    r"^(?:prev(?:ious)?\s+(?:track|song)|bài\s+trước)$",
    re.IGNORECASE,
)
_SCROLL_RE = re.compile(
    r"^(?:scroll\s+(down|up)|cuộn\s+(xuống|lên))(?:\s+(\d+))?$",
    re.IGNORECASE,
)
_HOTKEY_RE = re.compile(
    r"^(?:press|bấm|nhấn)\s+([a-z0-9_+ -]+)$",
    re.IGNORECASE,
)
_SHOW_NUMBERS_RE = re.compile(
    r"^(?:show\s+numbers?|hiện\s+số|đánh\s+số)$",
    re.IGNORECASE,
)
_HIDE_NUMBERS_RE = re.compile(
    r"^(?:hide\s+numbers?|ẩn\s+số|tắt\s+số)$",
    re.IGNORECASE,
)
_DOUBLE_CLICK_NUM_RE = re.compile(
    r"^(?:double\s+click|nhấp\s+đúp)\s+#?(\d+)$",
    re.IGNORECASE,
)
_RIGHT_CLICK_NUM_RE = re.compile(
    r"^(?:right\s+click|chuột\s+phải)\s+#?(\d+)$",
    re.IGNORECASE,
)
_CLICK_NUM_RE = re.compile(
    r"^(?:click|bấm|nhấp)\s+#?(\d+)$",
    re.IGNORECASE,
)
_HIGHLIGHT_RE = re.compile(
    r"^(?:highlight|chỉ|tìm\s+nút)\s+(.+)$",
    re.IGNORECASE,
)

_FOLDER_MAP: dict[str, str] = {
    "downloads": "Downloads",
    "tải xuống": "Downloads",
    "desktop": "Desktop",
    "màn hình chính": "Desktop",
    "documents": "Documents",
    "tài liệu": "Documents",
    "pictures": "Pictures",
    "hình ảnh": "Pictures",
    "ảnh": "Pictures",
    "videos": "Videos",
    "video": "Videos",
}

# Win32 SendInput structs (safe on 32-bit and 64-bit Windows)
_ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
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


def _make_key_input(vk: int, key_up: bool = False) -> _INPUT:
    flags = _KEYEVENTF_KEYUP if key_up else 0
    if vk in _EXTENDED_VKS:
        flags |= _KEYEVENTF_EXTENDEDKEY
    inp = _INPUT()
    inp.type = _INPUT_KEYBOARD
    inp.union.ki = _KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=0)
    return inp


def _send_inputs(items: list[_INPUT]) -> None:
    if sys.platform != "win32" or not items:
        return
    arr = (_INPUT * len(items))(*items)
    ctypes.windll.user32.SendInput(len(items), arr, ctypes.sizeof(_INPUT))


def _win32_send_vk(vk: int, count: int = 1) -> None:
    items: list[_INPUT] = []
    for _ in range(max(1, count)):
        items.append(_make_key_input(vk, key_up=False))
        items.append(_make_key_input(vk, key_up=True))
    _send_inputs(items)


def _win32_send_hotkey(vks: list[int]) -> None:
    items = [_make_key_input(vk, key_up=False) for vk in vks]
    items.extend(_make_key_input(vk, key_up=True) for vk in reversed(vks))
    _send_inputs(items)


def _win32_scroll(direction: str, ticks: int) -> None:
    if sys.platform != "win32":
        return
    sign = 1 if direction == "up" else -1
    delta = sign * _WHEEL_DELTA * max(1, ticks)
    inp = _INPUT()
    inp.type = _INPUT_MOUSE
    inp.union.mi = _MOUSEINPUT(
        dx=0,
        dy=0,
        mouseData=ctypes.c_uint32(delta & 0xFFFFFFFF).value,
        dwFlags=_MOUSEEVENTF_WHEEL,
        time=0,
        dwExtraInfo=0,
    )
    _send_inputs([inp])


def _default_open_path(path: Path) -> None:
    starter = getattr(os, "startfile", None)
    if callable(starter):
        starter(str(path))


def _default_take_screenshot(save_dir: Path) -> Path:
    from PySide6.QtGui import QGuiApplication

    screen = QGuiApplication.primaryScreen()
    if screen is None:
        raise RuntimeError("No primary screen available for screenshot")
    pixmap = screen.grabWindow(0)
    if pixmap.isNull():
        raise RuntimeError("Failed to capture screen image")

    save_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    out_path = save_dir / f"screenshot_{stamp}.png"
    counter = 1
    while out_path.exists():
        out_path = save_dir / f"screenshot_{stamp}_{counter}.png"
        counter += 1

    if not pixmap.save(str(out_path), "PNG"):
        raise RuntimeError(f"Could not save screenshot to {out_path.name}")

    clipboard = QGuiApplication.clipboard()
    if clipboard is not None:
        clipboard.setPixmap(pixmap)
    return out_path


def is_excluded_from_local(prompt: str) -> bool:
    """Return True if prompt must bypass local commands and fall through to AI."""
    raw = (prompt or "").strip()
    if not raw or raw.startswith("/"):
        return True
    if _EXCLUDE_PUNCT_RE.search(raw):
        return True
    if len(raw.split()) > 8:
        return True
    return bool(_EXCLUDE_PHRASE_RE.search(raw))


def parse_hotkey_combo(raw_combo: str) -> tuple[str, list[int]] | None:
    """Parse safe hotkey combo (e.g. 'ctrl+c', 'alt+tab', 'win+d', 'enter') into label + VK list."""
    cleaned = re.sub(r"\s*\+\s*", "+", raw_combo.strip().lower())
    tokens = [t for t in re.split(r"[+\s]+", cleaned) if t]
    if not tokens or len(tokens) > 4:
        return None

    normalized: list[str] = []
    vks: list[int] = []
    seen_vks: set[int] = set()
    non_mod_count = 0

    for tok in tokens:
        vk = _VK_MAP.get(tok)
        if vk is None:
            return None
        canon = _CANONICAL_MODS.get(tok, tok)
        if canon not in _CANONICAL_MODS:
            non_mod_count += 1
        if vk in seen_vks:
            continue
        seen_vks.add(vk)
        normalized.append(canon)
        vks.append(vk)

    if non_mod_count > 1:
        return None
    if frozenset(normalized) in _BLOCKED_COMBOS:
        return None
    return "+".join(normalized), vks


@dataclass(frozen=True)
class LocalCommandResult:
    kind: str
    message: str
    elapsed_ms: float
    hide_before: bool = False
    keep_hidden_after: bool = False


class LocalCommandRouter:
    """Zero-token instant router for Windows folders, media/volume, scroll, hotkeys, screenshots & apps."""

    def __init__(
        self,
        launcher: FastAppLauncher | None = None,
        *,
        home_dir: Path | None = None,
        open_folder_fn: Callable[[Path], Any] | None = None,
        send_vk_fn: Callable[[int, int], Any] | None = None,
        scroll_fn: Callable[[str, int], Any] | None = None,
        hotkey_fn: Callable[[list[int]], Any] | None = None,
        screenshot_fn: Callable[[Path], Path] | None = None,
        inspect_fn: Callable[[int], list[UIElement]] | None = None,
        click_fn: Callable[..., Any] | None = None,
        overlay: Any | None = None,
        get_target_hwnd_fn: Callable[[], int] | None = None,
    ) -> None:
        self.launcher = launcher if launcher is not None else FastAppLauncher()
        self._home_dir = home_dir or Path.home()
        self._open_folder = open_folder_fn or _default_open_path
        self._send_vk = send_vk_fn or _win32_send_vk
        self._scroll = scroll_fn or _win32_scroll
        self._send_hotkey = hotkey_fn or _win32_send_hotkey
        self._take_screenshot = screenshot_fn or _default_take_screenshot
        self._inspect = inspect_fn or inspect_window
        self._click_element = click_fn or click_element
        self._overlay = overlay
        self._get_target_hwnd = get_target_hwnd_fn or get_foreground_hwnd
        self._cached_elements: list[UIElement] = []

    @property
    def cached_elements(self) -> list[UIElement]:
        return list(self._cached_elements)

    def _clear_overlay(self) -> None:
        if self._overlay is not None and callable(getattr(self._overlay, "clear", None)):
            self._overlay.clear()

    def _click_numbered(
        self,
        index: int,
        *,
        button: str = "left",
        double: bool = False,
        before_input: Callable[[], None] | None = None,
    ) -> LocalCommandResult:
        self._clear_overlay()
        target = next((el for el in self._cached_elements if el.index == index), None)
        if target is None:
            return LocalCommandResult(
                kind="uia_click",
                message=f"No numbered control #{index}. Say 'show numbers' first.",
                elapsed_ms=0.0,
            )
        if before_input is not None:
            before_input()
        t0 = time.perf_counter()
        self._click_element(target, button=button, double=double)
        ms = (time.perf_counter() - t0) * 1000.0
        label = target.name or target.control_type
        if double:
            verb = "Double-clicked"
        elif button == "right":
            verb = "Right-clicked"
        else:
            verb = "Clicked"
        return LocalCommandResult(
            kind="uia_click",
            message=f"{verb} #{target.index} ({label}) ({ms:.0f}ms)",
            elapsed_ms=ms,
            hide_before=True,
            keep_hidden_after=True,
        )

    def _resolve_folder(self, folder_name: str) -> Path:
        primary = self._home_dir / folder_name
        if primary.is_dir():
            return primary
        onedrive = self._home_dir / "OneDrive" / folder_name
        if onedrive.is_dir():
            return onedrive
        return primary

    def _screenshots_dir(self) -> Path:
        pictures = self._resolve_folder("Pictures")
        return pictures / "Screenshots"

    def try_execute(
        self,
        prompt: str,
        *,
        before_input: Callable[[], None] | None = None,
    ) -> LocalCommandResult | None:
        """Execute a single-intent local command in <25ms, or return None to pass to AI."""
        raw = " ".join((prompt or "").strip().split())
        if is_excluded_from_local(raw):
            return None

        # 0. UI Automation screen numbering & highlight (0 tokens, VN + EN)
        if _SHOW_NUMBERS_RE.match(raw):
            hwnd = int(self._get_target_hwnd() or 0)
            if not hwnd:
                return LocalCommandResult(
                    kind="uia_numbers",
                    message="No target window detected for UI numbering.",
                    elapsed_ms=0.0,
                )
            t0 = time.perf_counter()
            elements = list(self._inspect(hwnd))
            ms = (time.perf_counter() - t0) * 1000.0
            self._cached_elements = elements
            if elements:
                if self._overlay is not None and callable(
                    getattr(self._overlay, "show_numbers", None)
                ):
                    self._overlay.show_numbers(elements)
                msg = f"Showing {len(elements)} numbered controls ({ms:.0f}ms)"
            else:
                self._clear_overlay()
                msg = f"No interactive controls found ({ms:.0f}ms)"
            return LocalCommandResult(kind="uia_numbers", message=msg, elapsed_ms=ms)

        if _HIDE_NUMBERS_RE.match(raw):
            t0 = time.perf_counter()
            self._clear_overlay()
            ms = (time.perf_counter() - t0) * 1000.0
            return LocalCommandResult(
                kind="uia_hide",
                message=f"Hidden numbers ({ms:.0f}ms)",
                elapsed_ms=ms,
            )

        dbl_match = _DOUBLE_CLICK_NUM_RE.match(raw)
        if dbl_match:
            return self._click_numbered(
                int(dbl_match.group(1)),
                button="left",
                double=True,
                before_input=before_input,
            )

        rclick_match = _RIGHT_CLICK_NUM_RE.match(raw)
        if rclick_match:
            return self._click_numbered(
                int(rclick_match.group(1)),
                button="right",
                double=False,
                before_input=before_input,
            )

        click_match = _CLICK_NUM_RE.match(raw)
        if click_match:
            return self._click_numbered(
                int(click_match.group(1)),
                button="left",
                double=False,
                before_input=before_input,
            )

        hl_match = _HIGHLIGHT_RE.match(raw)
        if hl_match:
            query = hl_match.group(1).strip()
            hwnd = int(self._get_target_hwnd() or 0)
            t0 = time.perf_counter()
            elements = list(self._inspect(hwnd)) if hwnd else list(self._cached_elements)
            if elements:
                self._cached_elements = elements
            found = find_element_by_name(elements, query)
            ms = (time.perf_counter() - t0) * 1000.0
            if found is None:
                return LocalCommandResult(
                    kind="uia_highlight",
                    message=f"No control matching '{query}' ({ms:.0f}ms)",
                    elapsed_ms=ms,
                )
            if self._overlay is not None and callable(
                getattr(self._overlay, "show_highlight", None)
            ):
                self._overlay.show_highlight(found, duration_ms=4000)
            return LocalCommandResult(
                kind="uia_highlight",
                message=f"Highlighted #{found.index} ({found.name or found.control_type}) ({ms:.0f}ms)",
                elapsed_ms=ms,
            )

        # 1. Screenshot
        if _SCREENSHOT_RE.match(raw):
            if before_input is not None:
                before_input()
            t0 = time.perf_counter()
            saved_path = self._take_screenshot(self._screenshots_dir())
            ms = (time.perf_counter() - t0) * 1000.0
            return LocalCommandResult(
                kind="screenshot",
                message=f"Saved {saved_path.name} ({ms:.0f}ms) — copied to clipboard",
                elapsed_ms=ms,
                hide_before=True,
                keep_hidden_after=False,
            )

        # 2. Quick folders
        folder_match = _FOLDER_RE.match(raw)
        if folder_match:
            key = " ".join(folder_match.group(1).lower().split())
            folder_name = _FOLDER_MAP[key]
            target = self._resolve_folder(folder_name)
            t0 = time.perf_counter()
            self._open_folder(target)
            ms = (time.perf_counter() - t0) * 1000.0
            return LocalCommandResult(
                kind="folder",
                message=f"Opened {folder_name} ({ms:.0f}ms)",
                elapsed_ms=ms,
            )

        # 3. Volume & Media keys
        vol_up = _VOL_UP_RE.match(raw)
        if vol_up:
            steps = max(1, min(20, int(vol_up.group(1)))) if vol_up.group(1) else 2
            t0 = time.perf_counter()
            self._send_vk(VK_VOLUME_UP, steps)
            ms = (time.perf_counter() - t0) * 1000.0
            return LocalCommandResult(
                kind="volume",
                message=f"Volume up ×{steps} ({ms:.0f}ms)",
                elapsed_ms=ms,
            )

        vol_down = _VOL_DOWN_RE.match(raw)
        if vol_down:
            steps = max(1, min(20, int(vol_down.group(1)))) if vol_down.group(1) else 2
            t0 = time.perf_counter()
            self._send_vk(VK_VOLUME_DOWN, steps)
            ms = (time.perf_counter() - t0) * 1000.0
            return LocalCommandResult(
                kind="volume",
                message=f"Volume down ×{steps} ({ms:.0f}ms)",
                elapsed_ms=ms,
            )

        if _MUTE_RE.match(raw):
            t0 = time.perf_counter()
            self._send_vk(VK_VOLUME_MUTE, 1)
            ms = (time.perf_counter() - t0) * 1000.0
            return LocalCommandResult(
                kind="volume",
                message=f"Toggled mute ({ms:.0f}ms)",
                elapsed_ms=ms,
            )

        if _PLAY_PAUSE_RE.match(raw):
            t0 = time.perf_counter()
            self._send_vk(VK_MEDIA_PLAY_PAUSE, 1)
            ms = (time.perf_counter() - t0) * 1000.0
            return LocalCommandResult(
                kind="media",
                message=f"Play/Pause ({ms:.0f}ms)",
                elapsed_ms=ms,
            )

        if _NEXT_TRACK_RE.match(raw):
            t0 = time.perf_counter()
            self._send_vk(VK_MEDIA_NEXT_TRACK, 1)
            ms = (time.perf_counter() - t0) * 1000.0
            return LocalCommandResult(
                kind="media",
                message=f"Next track ({ms:.0f}ms)",
                elapsed_ms=ms,
            )

        if _PREV_TRACK_RE.match(raw):
            t0 = time.perf_counter()
            self._send_vk(VK_MEDIA_PREV_TRACK, 1)
            ms = (time.perf_counter() - t0) * 1000.0
            return LocalCommandResult(
                kind="media",
                message=f"Previous track ({ms:.0f}ms)",
                elapsed_ms=ms,
            )

        # 4. Scroll
        scroll_match = _SCROLL_RE.match(raw)
        if scroll_match:
            raw_dir = (scroll_match.group(1) or scroll_match.group(2) or "").lower()
            direction = "up" if raw_dir in {"up", "lên"} else "down"
            ticks = max(1, min(20, int(scroll_match.group(3)))) if scroll_match.group(3) else 3
            if before_input is not None:
                before_input()
            t0 = time.perf_counter()
            self._scroll(direction, ticks)
            ms = (time.perf_counter() - t0) * 1000.0
            return LocalCommandResult(
                kind="scroll",
                message=f"Scrolled {direction} ×{ticks} ({ms:.0f}ms)",
                elapsed_ms=ms,
                hide_before=True,
                keep_hidden_after=True,
            )

        # 5. Hotkeys
        hotkey_match = _HOTKEY_RE.match(raw)
        if hotkey_match:
            parsed = parse_hotkey_combo(hotkey_match.group(1))
            if parsed is not None:
                label, vks = parsed
                if before_input is not None:
                    before_input()
                t0 = time.perf_counter()
                self._send_hotkey(vks)
                ms = (time.perf_counter() - t0) * 1000.0
                return LocalCommandResult(
                    kind="hotkey",
                    message=f"Pressed {label} ({ms:.0f}ms)",
                    elapsed_ms=ms,
                    hide_before=True,
                    keep_hidden_after=True,
                )
            return None

        # 6. Delegate app launching to FastAppLauncher
        launched = self.launcher.try_launch(raw)
        if launched is not None:
            app_name, ms = launched
            return LocalCommandResult(
                kind="app",
                message=f"Opened {app_name} ({ms:.0f}ms)",
                elapsed_ms=ms,
            )

        return None
