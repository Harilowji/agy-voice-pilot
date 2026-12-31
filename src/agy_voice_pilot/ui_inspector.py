"""DPI-safe Windows UI Automation inspector, accent-insensitive fuzzy matcher & physical clicker."""

from __future__ import annotations

import ctypes
import difflib
import math
import re
import sys
import time
import unicodedata
from collections import deque
from collections.abc import Callable, Sequence
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any

INTERACTIVE_CONTROL_TYPES: frozenset[str] = frozenset(
    {
        "ButtonControl",
        "HyperlinkControl",
        "EditControl",
        "MenuItemControl",
        "TabItemControl",
        "ListItemControl",
        "CheckBoxControl",
        "RadioButtonControl",
        "ComboBoxControl",
    }
)

_INPUT_MOUSE = 0
_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004
_MOUSEEVENTF_RIGHTDOWN = 0x0008
_MOUSEEVENTF_RIGHTUP = 0x0010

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


@dataclass(frozen=True)
class UIElement:
    index: int
    name: str
    control_type: str
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)

    @property
    def center(self) -> tuple[int, int]:
        return ((self.left + self.right) // 2, (self.top + self.bottom) // 2)


def get_foreground_hwnd() -> int:
    """Return the active Win32 foreground window handle (0 if unavailable)."""
    if sys.platform != "win32":
        return 0
    try:
        return int(ctypes.windll.user32.GetForegroundWindow())
    except Exception:
        return 0


def _get_virtual_screen_bounds() -> tuple[int, int, int, int] | None:
    if sys.platform != "win32":
        return None
    try:
        user32 = ctypes.windll.user32
        vx = int(user32.GetSystemMetrics(76))
        vy = int(user32.GetSystemMetrics(77))
        vw = int(user32.GetSystemMetrics(78))
        vh = int(user32.GetSystemMetrics(79))
        if vw > 0 and vh > 0:
            return (vx, vy, vx + vw, vy + vh)
    except Exception:
        pass
    return None


def _extract_rect(control: Any) -> tuple[int, int, int, int] | None:
    try:
        rect = control.BoundingRectangle
    except Exception:
        return None
    if rect is None:
        return None
    left = getattr(rect, "left", getattr(rect, "Left", None))
    top = getattr(rect, "top", getattr(rect, "Top", None))
    right = getattr(rect, "right", getattr(rect, "Right", None))
    bottom = getattr(rect, "bottom", getattr(rect, "Bottom", None))
    if None in (left, top, right, bottom):
        return None
    return (int(left), int(top), int(right), int(bottom))


def _iter_children(control: Any, deadline: float) -> list[Any]:
    """Enumerate direct children while honoring the strict timeout deadline."""
    get_first = getattr(control, "GetFirstChildControl", None)
    if callable(get_first):
        children: list[Any] = []
        try:
            child = get_first()
        except Exception:
            return children
        while child is not None:
            if time.perf_counter() >= deadline:
                break
            children.append(child)
            get_next = getattr(child, "GetNextSiblingControl", None)
            if not callable(get_next):
                break
            try:
                child = get_next()
            except Exception:
                break
        return children

    get_children = getattr(control, "GetChildren", None)
    if callable(get_children):
        try:
            return list(get_children() or ())
        except Exception:
            return []
    return []


def inspect_window(
    hwnd: int,
    max_items: int = 60,
    max_depth: int = 10,
    timeout_ms: int = 350,
    *,
    control_from_handle_fn: Callable[[int], Any] | None = None,
    virtual_bounds: tuple[int, int, int, int] | None = None,
) -> list[UIElement]:
    """Inspect visible, enabled interactive UIA controls in `hwnd` within `timeout_ms`."""
    if not hwnd or max_items <= 0 or timeout_ms <= 0:
        return []

    budget_ms = max(10, timeout_ms - 15) if timeout_ms > 50 else timeout_ms
    deadline = time.perf_counter() + (budget_ms / 1000.0)
    bounds = virtual_bounds if virtual_bounds is not None else _get_virtual_screen_bounds()

    if control_from_handle_fn is not None:
        try:
            root = control_from_handle_fn(hwnd)
        except Exception:
            return []
    else:
        if sys.platform != "win32":
            return []
        try:
            import uiautomation as auto

            root = auto.ControlFromHandle(hwnd)
        except Exception:
            return []

    if root is None:
        return []

    raw_items: list[UIElement] = []
    centers: list[tuple[int, int]] = []
    queue: deque[tuple[Any, int]] = deque([(root, 0)])

    while queue and len(raw_items) < max_items and time.perf_counter() < deadline:
        control, depth = queue.popleft()
        try:
            ctrl_type = str(getattr(control, "ControlTypeName", "") or "")
        except Exception:
            ctrl_type = ""

        if ctrl_type in INTERACTIVE_CONTROL_TYPES:
            try:
                enabled = bool(getattr(control, "IsEnabled", True))
                offscreen = bool(getattr(control, "IsOffscreen", False))
            except Exception:
                enabled = False
                offscreen = True

            if enabled and not offscreen:
                coords = _extract_rect(control)
                if coords is not None:
                    left, top, right, bottom = coords
                    w = right - left
                    h = bottom - top
                    on_screen = True
                    if bounds is not None:
                        vl, vt, vr, vb = bounds
                        if right <= vl or left >= vr or bottom <= vt or top >= vb:
                            on_screen = False
                    if w > 2 and h > 2 and on_screen:
                        cx = (left + right) // 2
                        cy = (top + bottom) // 2
                        if not any(math.hypot(cx - ox, cy - oy) < 12.0 for ox, oy in centers):
                            try:
                                name = str(getattr(control, "Name", "") or "").strip()
                            except Exception:
                                name = ""
                            centers.append((cx, cy))
                            raw_items.append(
                                UIElement(
                                    index=0,
                                    name=name,
                                    control_type=ctrl_type,
                                    left=left,
                                    top=top,
                                    right=right,
                                    bottom=bottom,
                                )
                            )

        if len(raw_items) >= max_items or depth >= max_depth or time.perf_counter() >= deadline:
            continue

        for child in _iter_children(control, deadline):
            if time.perf_counter() >= deadline:
                break
            queue.append((child, depth + 1))

    raw_items.sort(key=lambda el: (el.top, el.left))
    return [
        UIElement(
            index=idx,
            name=el.name,
            control_type=el.control_type,
            left=el.left,
            top=el.top,
            right=el.right,
            bottom=el.bottom,
        )
        for idx, el in enumerate(raw_items[:max_items], start=1)
    ]


def normalize_text(text: str) -> str:
    """Lowercase and strip accents (including Vietnamese đ/Đ -> d) for fuzzy matching."""
    raw = str(text or "").replace("đ", "d").replace("Đ", "D")
    decomposed = unicodedata.normalize("NFD", raw)
    no_marks = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return re.sub(r"\s+", " ", no_marks.lower()).strip()


def find_element_by_name(elements: Sequence[UIElement], query: str) -> UIElement | None:
    """Accent-insensitive fuzzy match: exact -> substring (shortest) -> SequenceMatcher >= 0.6."""
    q_norm = normalize_text(query)
    if not q_norm:
        return None

    named = [(el, normalize_text(el.name)) for el in elements if el.name.strip()]
    if not named:
        return None

    # 1. Exact match
    for el, n_norm in named:
        if n_norm == q_norm:
            return el

    # 2. Substring match (prefer shortest containing name, then query containing name)
    sub_hits = [(len(n_norm), el) for el, n_norm in named if q_norm in n_norm]
    if sub_hits:
        sub_hits.sort(key=lambda pair: pair[0])
        return sub_hits[0][1]

    rev_hits = [(len(n_norm), el) for el, n_norm in named if n_norm and n_norm in q_norm]
    if rev_hits:
        rev_hits.sort(key=lambda pair: -pair[0])
        return rev_hits[0][1]

    # 3. SequenceMatcher fuzzy ratio >= 0.6
    best_score = 0.0
    best_el: UIElement | None = None
    for el, n_norm in named:
        score = difflib.SequenceMatcher(None, q_norm, n_norm).ratio()
        if score >= 0.6 and score > best_score:
            best_score = score
            best_el = el
    return best_el


def _win32_set_cursor(x: int, y: int) -> None:
    if sys.platform == "win32":
        ctypes.windll.user32.SetCursorPos(int(x), int(y))


def _win32_mouse_click(button: str, double: bool) -> None:
    if sys.platform != "win32":
        return
    if button == "right":
        down_flag, up_flag = _MOUSEEVENTF_RIGHTDOWN, _MOUSEEVENTF_RIGHTUP
    else:
        down_flag, up_flag = _MOUSEEVENTF_LEFTDOWN, _MOUSEEVENTF_LEFTUP

    def _send_once() -> None:
        down = _INPUT()
        down.type = _INPUT_MOUSE
        down.union.mi = _MOUSEINPUT(
            dx=0, dy=0, mouseData=0, dwFlags=down_flag, time=0, dwExtraInfo=0
        )
        up = _INPUT()
        up.type = _INPUT_MOUSE
        up.union.mi = _MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=up_flag, time=0, dwExtraInfo=0)
        arr = (_INPUT * 2)(down, up)
        ctypes.windll.user32.SendInput(2, arr, ctypes.sizeof(_INPUT))

    _send_once()
    if double:
        time.sleep(0.05)
        _send_once()


def click_element(
    el: UIElement,
    button: str = "left",
    double: bool = False,
    *,
    set_cursor_fn: Callable[[int, int], Any] | None = None,
    send_mouse_fn: Callable[[str, bool], Any] | None = None,
) -> None:
    """Perform a DPI-safe physical-pixel click at the center of `el`."""
    cx, cy = el.center
    mover = set_cursor_fn or _win32_set_cursor
    clicker = send_mouse_fn or _win32_mouse_click
    mover(cx, cy)
    clicker(button, bool(double))
