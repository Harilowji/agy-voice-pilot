"""DPI-aware click-through PySide6 overlay for UIA screen numbers & Skydive-style highlights."""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Sequence
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QRect, QRectF, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QGuiApplication,
    QPainter,
    QPaintEvent,
    QPen,
)
from PySide6.QtWidgets import QWidget

from .ui_inspector import UIElement


@dataclass(frozen=True)
class ScreenMapping:
    phys_left: float
    phys_top: float
    phys_right: float
    phys_bottom: float
    log_x: float
    log_y: float
    dpr: float


def _find_screen_for_point(
    px: float, py: float, screens: Sequence[ScreenMapping]
) -> ScreenMapping | None:
    if not screens:
        return None
    for scr in screens:
        if scr.phys_left <= px < scr.phys_right and scr.phys_top <= py < scr.phys_bottom:
            return scr

    # Nearest monitor center fallback for edge/border pixels
    def _dist_sq(scr: ScreenMapping) -> float:
        cx = (scr.phys_left + scr.phys_right) / 2.0
        cy = (scr.phys_top + scr.phys_bottom) / 2.0
        return (px - cx) ** 2 + (py - cy) ** 2

    return min(screens, key=_dist_sq)


def physical_to_logical(
    px: float, py: float, screens: Sequence[ScreenMapping]
) -> tuple[float, float]:
    """Map physical UIA pixel coordinates to Qt logical coordinates (2K & mixed-DPI safe)."""
    scr = _find_screen_for_point(px, py, screens)
    if scr is None:
        return (float(px), float(py))
    dpr = scr.dpr if scr.dpr > 0 else 1.0
    return (
        scr.log_x + (px - scr.phys_left) / dpr,
        scr.log_y + (py - scr.phys_top) / dpr,
    )


def physical_rect_to_logical(
    left: int,
    top: int,
    right: int,
    bottom: int,
    screens: Sequence[ScreenMapping],
) -> tuple[float, float, float, float]:
    """Map a physical UIA rectangle to Qt logical (x, y, width, height) using its monitor's DPR."""
    cx = (left + right) / 2.0
    cy = (top + bottom) / 2.0
    scr = _find_screen_for_point(cx, cy, screens)
    if scr is None:
        return (float(left), float(top), float(max(0, right - left)), float(max(0, bottom - top)))
    dpr = scr.dpr if scr.dpr > 0 else 1.0
    lx = scr.log_x + (left - scr.phys_left) / dpr
    ly = scr.log_y + (top - scr.phys_top) / dpr
    lw = max(0.0, (right - left) / dpr)
    lh = max(0.0, (bottom - top) / dpr)
    return (lx, ly, lw, lh)


def _query_win32_monitor_rects() -> dict[str, tuple[int, int, int, int]]:
    """Query true physical monitor bounds keyed by Win32 device name (e.g. '\\\\.\\DISPLAY1')."""
    if sys.platform != "win32":
        return {}
    result: dict[str, tuple[int, int, int, int]] = {}
    try:

        class _RECT(ctypes.Structure):
            _fields_ = [
                ("left", wintypes.LONG),
                ("top", wintypes.LONG),
                ("right", wintypes.LONG),
                ("bottom", wintypes.LONG),
            ]

        class _MONITORINFOEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", _RECT),
                ("rcWork", _RECT),
                ("dwFlags", wintypes.DWORD),
                ("szDevice", wintypes.WCHAR * 32),
            ]

        monitor_enum_proc = ctypes.WINFUNCTYPE(
            wintypes.BOOL,
            wintypes.HMONITOR,
            wintypes.HDC,
            ctypes.POINTER(_RECT),
            wintypes.LPARAM,
        )

        user32 = ctypes.windll.user32

        def _cb(hmon: Any, _hdc: Any, _lprect: Any, _lparam: Any) -> bool:
            info = _MONITORINFOEXW()
            info.cbSize = ctypes.sizeof(_MONITORINFOEXW)
            if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
                r = info.rcMonitor
                result[str(info.szDevice)] = (int(r.left), int(r.top), int(r.right), int(r.bottom))
            return True

        user32.EnumDisplayMonitors(None, None, monitor_enum_proc(_cb), 0)
    except Exception:
        return {}
    return result


def collect_screen_mappings() -> list[ScreenMapping]:
    """Collect physical-to-logical ScreenMapping entries for all connected displays."""
    qt_screens = QGuiApplication.screens()
    if not qt_screens:
        return []
    win32_rects = _query_win32_monitor_rects()
    mappings: list[ScreenMapping] = []
    for scr in qt_screens:
        geo = scr.geometry()
        dpr = float(scr.devicePixelRatio() or 1.0)
        win_rect = win32_rects.get(scr.name())
        if win_rect is not None:
            pl, pt, pr, pb = win_rect
        else:
            pl = geo.x() * dpr
            pt = geo.y() * dpr
            pr = pl + geo.width() * dpr
            pb = pt + geo.height() * dpr
        mappings.append(
            ScreenMapping(
                phys_left=float(pl),
                phys_top=float(pt),
                phys_right=float(pr),
                phys_bottom=float(pb),
                log_x=float(geo.x()),
                log_y=float(geo.y()),
                dpr=dpr,
            )
        )
    return mappings


class ScreenOverlay(QWidget):
    """Frameless, transparent, click-through overlay spanning the full virtual desktop."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        self._mode: str = ""  # "" | "numbers" | "highlight"
        self._elements: list[UIElement] = []
        self._highlight_el: UIElement | None = None
        self._mappings: list[ScreenMapping] = []

        self._auto_hide_timer = QTimer(self)
        self._auto_hide_timer.setSingleShot(True)
        self._auto_hide_timer.timeout.connect(self.clear)

    @property
    def is_active(self) -> bool:
        return bool(self._mode) and self.isVisible()

    @property
    def mode(self) -> str:
        return self._mode

    def _sync_virtual_geometry(self) -> None:
        screens = QGuiApplication.screens()
        if not screens:
            return
        combined = QRect()
        for scr in screens:
            combined = combined.united(scr.geometry())
        if not combined.isEmpty():
            self.setGeometry(combined)
        self._mappings = collect_screen_mappings()

    def show_numbers(self, elements: Sequence[UIElement]) -> None:
        """Display 1-based dark-indigo/cyan badges at each control's top-left corner."""
        self._auto_hide_timer.stop()
        self._elements = list(elements)
        self._highlight_el = None
        if not self._elements:
            self.clear()
            return
        self._mode = "numbers"
        self._sync_virtual_geometry()
        self.show()
        self.raise_()
        self.update()

    def show_highlight(self, el: UIElement, duration_ms: int = 4000) -> None:
        """Display glowing cyan box + floating label pill for `el`, auto-hiding after duration."""
        self._auto_hide_timer.stop()
        self._elements = []
        self._highlight_el = el
        self._mode = "highlight"
        self._sync_virtual_geometry()
        self.show()
        self.raise_()
        self.update()
        if duration_ms > 0:
            self._auto_hide_timer.start(int(duration_ms))

    def clear(self) -> None:
        """Hide overlay and clear active elements/timers."""
        self._auto_hide_timer.stop()
        self._mode = ""
        self._elements = []
        self._highlight_el = None
        self.hide()
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        if not self._mode:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        origin_x = float(self.geometry().x())
        origin_y = float(self.geometry().y())
        max_w = float(self.width())
        max_h = float(self.height())
        mappings = self._mappings or collect_screen_mappings()

        if self._mode == "numbers":
            self._paint_numbers(painter, origin_x, origin_y, max_w, max_h, mappings)
        elif self._mode == "highlight" and self._highlight_el is not None:
            self._paint_highlight(painter, origin_x, origin_y, max_w, max_h, mappings)

        painter.end()

    def _paint_numbers(
        self,
        painter: QPainter,
        origin_x: float,
        origin_y: float,
        max_w: float,
        max_h: float,
        mappings: Sequence[ScreenMapping],
    ) -> None:
        font = QFont("Segoe UI", 9)
        font.setBold(True)
        painter.setFont(font)
        metrics = QFontMetricsF(font)

        bg = QColor("#1e1b4b")
        bg.setAlpha(235)
        border_pen = QPen(QColor("#38bdf8"), 1.5)
        text_pen = QPen(QColor("#FFFFFF"))

        for el in self._elements:
            lx, ly, _lw, _lh = physical_rect_to_logical(
                el.left, el.top, el.right, el.bottom, mappings
            )
            label = str(el.index)
            text_w = metrics.horizontalAdvance(label)
            pill_w = max(20.0, text_w + 10.0)
            pill_h = 18.0

            x = max(2.0, min(lx - origin_x, max_w - pill_w - 2.0))
            y = max(2.0, min(ly - origin_y, max_h - pill_h - 2.0))
            badge = QRectF(x, y, pill_w, pill_h)

            painter.setBrush(bg)
            painter.setPen(border_pen)
            painter.drawRoundedRect(badge, 6.0, 6.0)

            painter.setPen(text_pen)
            painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, label)

    def _paint_highlight(
        self,
        painter: QPainter,
        origin_x: float,
        origin_y: float,
        max_w: float,
        max_h: float,
        mappings: Sequence[ScreenMapping],
    ) -> None:
        el = self._highlight_el
        if el is None:
            return
        lx, ly, lw, lh = physical_rect_to_logical(el.left, el.top, el.right, el.bottom, mappings)
        box = QRectF(lx - origin_x, ly - origin_y, max(16.0, lw), max(16.0, lh))

        # Soft cyan ambient glow rings
        for extra, alpha in ((6.0, 50), (3.0, 110)):
            glow_color = QColor(56, 189, 248, alpha)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(glow_color, 3.0))
            painter.drawRoundedRect(box.adjusted(-extra, -extra, extra, extra), 10.0, 10.0)

        # Crisp cyan highlight frame + subtle translucent fill
        painter.setBrush(QColor(56, 189, 248, 28))
        painter.setPen(QPen(QColor("#38bdf8"), 2.5))
        painter.drawRoundedRect(box, 8.0, 8.0)

        # Floating label pill above (or below if near top edge)
        label_text = (el.name or el.control_type).strip()
        if len(label_text) > 42:
            label_text = f"{label_text[:39]}..."

        font = QFont("Segoe UI", 10)
        font.setBold(True)
        painter.setFont(font)
        metrics = QFontMetricsF(font)
        pill_w = max(44.0, metrics.horizontalAdvance(label_text) + 18.0)
        pill_h = 24.0

        px = max(4.0, min(box.left(), max_w - pill_w - 4.0))
        py = box.top() - pill_h - 6.0
        if py < 4.0:
            py = min(box.bottom() + 6.0, max_h - pill_h - 4.0)

        label_rect = QRectF(px, py, pill_w, pill_h)
        pill_bg = QColor("#1e1b4b")
        pill_bg.setAlpha(242)
        painter.setBrush(pill_bg)
        painter.setPen(QPen(QColor("#38bdf8"), 1.6))
        painter.drawRoundedRect(label_rect, 8.0, 8.0)

        painter.setPen(QPen(QColor("#FFFFFF")))
        painter.drawText(label_rect, Qt.AlignmentFlag.AlignCenter, label_text)
