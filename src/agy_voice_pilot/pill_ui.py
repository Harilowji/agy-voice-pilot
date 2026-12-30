"""PySide6 Copilot/Spotlight-style floating pill UI with Drag & Drop, live waveform, response card & tray."""

from __future__ import annotations

import logging
import math
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QPoint,
    QPropertyAnimation,
    QRectF,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QDragEnterEvent,
    QDragLeaveEvent,
    QDragMoveEvent,
    QDropEvent,
    QIcon,
    QImage,
    QKeyEvent,
    QKeySequence,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
    QPixmap,
    QRadialGradient,
    QResizeEvent,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSystemTrayIcon,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .antigravity_client import AntigravityClient
from .config import AppConfig
from .quick_launch import FastAppLauncher
from .stt_tts import AudioRecorder, TTSEngine, WhisperSTTEngine

logger = logging.getLogger(__name__)

APP_ICON_PATH = Path(__file__).resolve().parent / "assets" / "app_icon.ico"

PILL_WIDTH = 560
PILL_HEIGHT = 56
CARD_MAX_HEIGHT = 320

PILL_QSS = """
QFrame#PillBar {
    background-color: rgba(28, 28, 31, 240);
    border: 1px solid #323238;
    border-radius: 28px;
}
QFrame#PillBar[dragActive="true"] {
    background-color: rgba(34, 38, 48, 245);
    border: 1px solid #60A5FA;
}
QLineEdit#PromptInput {
    background: transparent;
    border: none;
    color: #F4F4F5;
    selection-background-color: #3B82F6;
    font-family: "Segoe UI Variable", "Segoe UI", sans-serif;
    font-size: 14px;
    padding: 0 6px;
}
QToolButton#HidePillBtn {
    background-color: rgba(39, 39, 44, 235);
    border: 1px solid #3F3F46;
    border-radius: 9px;
    color: #A1A1AA;
    font-size: 11px;
    font-weight: 600;
}
QToolButton#HidePillBtn:hover {
    background-color: #3F3F46;
    color: #FFFFFF;
}
QFrame#ChipTray {
    background: transparent;
    border: none;
}
QFrame#AttachmentChip {
    background-color: rgba(39, 39, 44, 238);
    border: 1px solid #3F3F46;
    border-radius: 12px;
}
QLabel#ChipLabel {
    color: #D4D4D8;
    font-size: 12px;
    background: transparent;
}
QToolButton#ChipRemoveBtn {
    background: transparent;
    border: none;
    color: #A1A1AA;
    font-size: 12px;
}
QToolButton#ChipRemoveBtn:hover {
    color: #F87171;
}
QFrame#ResponseCard {
    background-color: rgba(24, 24, 27, 244);
    border: 1px solid #323238;
    border-radius: 18px;
}
QLabel#StatusLabel {
    color: #A1A1AA;
    font-size: 12px;
    font-weight: 600;
    background: transparent;
}
QPlainTextEdit#ResponseText {
    background: transparent;
    border: none;
    color: #E4E4E7;
    font-family: "Segoe UI", "Cascadia Mono", sans-serif;
    font-size: 13px;
}
QScrollBar:vertical {
    width: 6px;
    margin: 0px 0px 0px 0px;
}
QScrollBar::handle:vertical {
    background: #3F3F46;
    min-height: 20px;
    border-radius: 3px;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    background: transparent;
    height: 0px;
    width: 0px;
    border: none;
}
QPushButton#CardActionBtn {
    background-color: #27272C;
    border: 1px solid #3A3A42;
    border-radius: 8px;
    color: #E4E4E7;
    padding: 4px 10px;
    font-size: 12px;
}
QPushButton#CardActionBtn:hover {
    background-color: #34343B;
}
QPushButton#StopBtn {
    background-color: rgba(127, 29, 29, 200);
    border: 1px solid #EF4444;
    border-radius: 8px;
    color: #FEE2E2;
    padding: 4px 10px;
    font-size: 12px;
    font-weight: 600;
}
QPushButton#StopBtn:hover {
    background-color: rgba(185, 28, 28, 230);
}
QToolButton#DismissCardBtn {
    background: transparent;
    border: none;
    color: #A1A1AA;
    font-size: 13px;
}
QToolButton#DismissCardBtn:hover {
    color: #FFFFFF;
}
QMenu {
    background-color: #1C1C1F;
    border: 1px solid #323238;
    border-radius: 10px;
    padding: 4px;
    color: #E4E4E7;
}
QMenu::item {
    padding: 6px 14px;
    border-radius: 6px;
}
QMenu::item:selected {
    background-color: #2D2D35;
}
"""


def _build_fallback_icon() -> QIcon:
    pixmap = QPixmap(32, 32)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    grad = QLinearGradient(2, 2, 30, 30)
    grad.setColorAt(0.0, QColor("#38BDF8"))
    grad.setColorAt(1.0, QColor("#818CF8"))
    painter.setBrush(grad)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawEllipse(2, 2, 28, 28)
    painter.setBrush(QColor("#18181B"))
    painter.drawEllipse(10, 10, 12, 12)
    painter.end()
    return QIcon(pixmap)


def load_app_icon() -> QIcon:
    if APP_ICON_PATH.is_file():
        icon = QIcon(str(APP_ICON_PATH))
        if not icon.isNull():
            return icon
    return _build_fallback_icon()


class ComputerUseButton(QAbstractButton):
    """Left circular button toggling /computer-use with a Copilot-style ambient glow."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setFixedSize(38, 38)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._hovered = False

    def enterEvent(self, event: QEvent) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = QRectF(self.rect())
        cx, cy = rect.center().x(), rect.center().y()
        active = self.isChecked()

        if active:
            glow = QRadialGradient(cx, cy, 19.0)
            glow.setColorAt(0.0, QColor(56, 189, 248, 105 if self._hovered else 80))
            glow.setColorAt(0.65, QColor(129, 140, 248, 45))
            glow.setColorAt(1.0, QColor(129, 140, 248, 0))
            painter.setBrush(glow)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(rect.adjusted(0.5, 0.5, -0.5, -0.5))

            ring_grad = QLinearGradient(4, 4, 34, 34)
            ring_grad.setColorAt(0.0, QColor("#38BDF8"))
            ring_grad.setColorAt(1.0, QColor("#818CF8"))
            painter.setBrush(QColor(30, 41, 59, 215))
            painter.setPen(QPen(ring_grad, 1.5))
            painter.drawEllipse(QRectF(4.0, 4.0, 30.0, 30.0))
        else:
            bg = QColor("#32323A") if self._hovered else QColor("#27272D")
            painter.setBrush(bg)
            painter.setPen(QPen(QColor("#3F3F46"), 1.0))
            painter.drawEllipse(QRectF(4.0, 4.0, 30.0, 30.0))

        # Crisp minimalist monitor + spark glyph
        stroke = QColor("#E0F2FE") if active else QColor("#A1A1AA")
        painter.setPen(
            QPen(
                stroke,
                1.6,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
        )
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRectF(11.5, 12.5, 15.0, 10.5), 2.5, 2.5)
        painter.drawLine(QPoint(16, 25), QPoint(22, 25))

        # Accent spark dot inside screen when active
        if active:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#38BDF8"))
            painter.drawEllipse(QRectF(17.2, 16.0, 3.6, 3.6))

        painter.end()


class WaveformButton(QAbstractButton):
    """Right circular voice button showing subtle live audio bars while dictating."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(38, 38)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._hovered = False
        self._state = "idle"  # idle | recording | transcribing
        self._level = 0.0
        self._phase = 0.0
        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(33)
        self._anim_timer.timeout.connect(self._tick)

    @property
    def state(self) -> str:
        return self._state

    def set_state(self, state: str) -> None:
        self._state = state
        if state in {"recording", "transcribing"}:
            if not self._anim_timer.isActive():
                self._anim_timer.start()
        else:
            self._anim_timer.stop()
            self._level = 0.0
        self.update()

    def set_level(self, level: float) -> None:
        clamped = max(0.0, min(1.0, float(level)))
        self._level = (0.4 * self._level) + (0.6 * clamped)
        if self._state == "recording":
            self.update()

    def _tick(self) -> None:
        self._phase += 0.28
        self.update()

    def enterEvent(self, event: QEvent) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = QRectF(self.rect())
        if self._state == "recording":
            pulse = 0.5 + 0.5 * math.sin(self._phase * 1.4)
            glow = QRadialGradient(rect.center(), 19.0)
            glow.setColorAt(0.0, QColor(239, 68, 68, int(90 + 45 * pulse)))
            glow.setColorAt(1.0, QColor(239, 68, 68, 0))
            painter.setBrush(glow)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(rect)

            painter.setBrush(QColor("#DC2626"))
            painter.setPen(QPen(QColor("#FCA5A5"), 1.2))
            painter.drawEllipse(QRectF(4.0, 4.0, 30.0, 30.0))
            bar_color = QColor("#FFFFFF")
        elif self._state == "transcribing":
            painter.setBrush(QColor("#4F46E5"))
            painter.setPen(QPen(QColor("#A5B4FC"), 1.2))
            painter.drawEllipse(QRectF(4.0, 4.0, 30.0, 30.0))
            bar_color = QColor("#EEF2FF")
        else:
            bg = QColor("#36363F") if self._hovered else QColor("#2B2B32")
            painter.setBrush(bg)
            painter.setPen(QPen(QColor("#44444F" if self._hovered else "#3A3A42"), 1.0))
            painter.drawEllipse(QRectF(4.0, 4.0, 30.0, 30.0))
            bar_color = QColor("#F4F4F5")

        # Draw 5 vertical rounded waveform bars
        base_heights = (6.0, 11.0, 15.0, 11.0, 6.0)
        bar_w = 2.2
        gap = 2.0
        total_w = (5 * bar_w) + (4 * gap)
        start_x = (rect.width() - total_w) / 2.0
        cy = rect.center().y()

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(bar_color)
        for idx, base_h in enumerate(base_heights):
            if self._state == "recording":
                wave = 0.5 + 0.5 * math.sin(self._phase + idx * 0.95)
                amp = max(0.18, self._level)
                h = 5.0 + (base_h * (0.45 + 0.95 * amp * (0.45 + 0.55 * wave)))
                h = min(19.0, h)
            elif self._state == "transcribing":
                wave = 0.5 + 0.5 * math.sin(self._phase * 1.3 + idx * 0.8)
                h = 5.0 + 10.0 * wave
            else:
                h = base_h
            x = start_x + idx * (bar_w + gap)
            painter.drawRoundedRect(QRectF(x, cy - (h / 2.0), bar_w, h), 1.1, 1.1)

        painter.end()


class PromptLineEdit(QLineEdit):
    """Borderless prompt input with file Drag & Drop, Ctrl+V image/file paste, Enter & Esc."""

    files_dropped = Signal(list)
    image_pasted = Signal(object)
    escape_pressed = Signal()
    submit_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("PromptInput")
        self.setPlaceholderText("Ask Antigravity or drag & drop files here...")
        self.setAcceptDrops(True)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.escape_pressed.emit()
            event.accept()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.submit_requested.emit()
            event.accept()
            return
        if event.matches(QKeySequence.StandardKey.Paste):
            if self._try_paste_media():
                event.accept()
                return
        super().keyPressEvent(event)

    def _try_paste_media(self) -> bool:
        clipboard = QApplication.clipboard()
        if clipboard is None:
            return False
        mime = clipboard.mimeData()
        if mime is None:
            return False
        if mime.hasImage():
            image = clipboard.image()
            if not image.isNull():
                self.image_pasted.emit(image)
                return True
        if mime.hasUrls():
            paths = [u.toLocalFile() for u in mime.urls() if u.isLocalFile() and u.toLocalFile()]
            if paths:
                self.files_dropped.emit(paths)
                return True
        return False

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        mime = event.mimeData()
        if mime is not None and (mime.hasUrls() or mime.hasImage()):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        mime = event.mimeData()
        if mime is not None and (mime.hasUrls() or mime.hasImage()):
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        mime = event.mimeData()
        if mime is not None:
            if mime.hasUrls():
                paths = [
                    u.toLocalFile() for u in mime.urls() if u.isLocalFile() and u.toLocalFile()
                ]
                if paths:
                    self.files_dropped.emit(paths)
                    event.acceptProposedAction()
                    return
            if mime.hasImage():
                image = mime.imageData()
                if isinstance(image, QImage) and not image.isNull():
                    self.image_pasted.emit(image)
                    event.acceptProposedAction()
                    return
        super().dropEvent(event)


class PillWindow(QWidget):
    """Frameless floating Copilot/Spotlight-style pill + compact response card + system tray."""

    _chunk_received = Signal(str)
    _stream_finished = Signal(bool)
    _stream_failed = Signal(str)
    _audio_level_signal = Signal(float)
    _stt_finished = Signal(str)
    _stt_failed = Signal(str)
    _tts_state_signal = Signal(bool)

    def __init__(
        self,
        config: AppConfig,
        client: AntigravityClient,
        stt: WhisperSTTEngine,
        tts: TTSEngine,
        recorder: AudioRecorder | None = None,
        on_quit: Callable[[], None] | None = None,
        launcher: FastAppLauncher | None = None,
    ) -> None:
        super().__init__()
        self.config = config
        self.client = client
        self.stt = stt
        self.tts = tts
        self.recorder = recorder or AudioRecorder(
            sample_rate=config.stt.sample_rate,
            input_device=config.stt.input_device,
        )
        self.launcher = launcher if launcher is not None else FastAppLauncher()
        self._on_quit = on_quit

        self._computer_use_enabled = bool(config.default_computer_use)
        self._attachments: list[Path] = []
        self._drag_offset: QPoint | None = None
        self._user_moved = False
        self._is_streaming = False
        self._run_started_at = 0.0
        self._run_status_prefix = "Working..."
        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.setInterval(100)
        self._elapsed_timer.timeout.connect(self._update_elapsed_status)
        self._cancel_event: threading.Event | None = None
        self._worker_thread: threading.Thread | None = None
        self._stt_thread: threading.Thread | None = None
        self._last_response = ""

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAcceptDrops(True)
        self.setWindowIcon(load_app_icon())
        self.setStyleSheet(PILL_QSS)

        self._build_ui()
        self._build_tray()
        self._wire_signals()
        self.set_computer_use(self._computer_use_enabled)

        # Wire live audio & TTS callbacks to Qt signals
        self.recorder._on_level = self._audio_level_signal.emit
        self.tts.on_speaking_change = self._tts_state_signal.emit

        self.adjustSize()
        self._position_hide_button()

    @property
    def computer_use_enabled(self) -> bool:
        return self._computer_use_enabled

    @property
    def attachments(self) -> list[Path]:
        return list(self._attachments)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 18)
        root.setSpacing(8)
        root.setSizeConstraint(QVBoxLayout.SizeConstraint.SetFixedSize)

        # 1. Floating Pill Bar (strictly 3 elements on the bar)
        self.pill_bar = QFrame(self)
        self.pill_bar.setObjectName("PillBar")
        self.pill_bar.setFixedSize(PILL_WIDTH, PILL_HEIGHT)
        self.pill_bar.setAcceptDrops(True)

        shadow = QGraphicsDropShadowEffect(self.pill_bar)
        shadow.setBlurRadius(24)
        shadow.setOffset(0, 6)
        shadow.setColor(QColor(0, 0, 0, 145))
        self.pill_bar.setGraphicsEffect(shadow)

        bar_layout = QHBoxLayout(self.pill_bar)
        bar_layout.setContentsMargins(9, 0, 9, 0)
        bar_layout.setSpacing(8)

        self.cu_button = ComputerUseButton(self.pill_bar)
        self.prompt_input = PromptLineEdit(self.pill_bar)
        self.wave_button = WaveformButton(self.pill_bar)
        self.wave_button.setToolTip(f"Click or hold {self.config.ptt_hotkey.upper()} to dictate")

        bar_layout.addWidget(self.cu_button)
        bar_layout.addWidget(self.prompt_input, 1)
        bar_layout.addWidget(self.wave_button)
        root.addWidget(self.pill_bar)

        # Tiny × hide button tucked at top-right corner of the pill (Copilot Quick Bar style)
        self.hide_button = QToolButton(self)
        self.hide_button.setObjectName("HidePillBtn")
        self.hide_button.setText("×")
        self.hide_button.setFixedSize(18, 18)
        self.hide_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hide_button.setToolTip("Hide (Esc)")
        self.hide_button.raise_()

        # 2. Removable Attachment Chip Tray (visible only when files/images are attached)
        self.chip_tray = QFrame(self)
        self.chip_tray.setObjectName("ChipTray")
        self.chip_tray.setFixedWidth(PILL_WIDTH)
        self._chip_layout = QHBoxLayout(self.chip_tray)
        self._chip_layout.setContentsMargins(8, 0, 8, 0)
        self._chip_layout.setSpacing(6)
        self._chip_layout.addStretch(1)
        self.chip_tray.setVisible(False)
        root.addWidget(self.chip_tray)

        # 3. Compact Dark Response Card (slides open below pill ONLY while running/replying)
        self.response_card = QFrame(self)
        self.response_card.setObjectName("ResponseCard")
        self.response_card.setFixedWidth(PILL_WIDTH)
        self.response_card.setMaximumHeight(0)
        self.response_card.setVisible(False)

        card_shadow = QGraphicsDropShadowEffect(self.response_card)
        card_shadow.setBlurRadius(22)
        card_shadow.setOffset(0, 6)
        card_shadow.setColor(QColor(0, 0, 0, 140))
        self.response_card.setGraphicsEffect(card_shadow)

        card_layout = QVBoxLayout(self.response_card)
        card_layout.setContentsMargins(14, 10, 14, 10)
        card_layout.setSpacing(8)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(6)

        self.status_label = QLabel("Ready", self.response_card)
        self.status_label.setObjectName("StatusLabel")
        self.stop_button = QPushButton("Stop (Esc)", self.response_card)
        self.stop_button.setObjectName("StopBtn")
        self.stop_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stop_button.setVisible(False)

        self.copy_button = QPushButton("Copy", self.response_card)
        self.copy_button.setObjectName("CardActionBtn")
        self.copy_button.setCursor(Qt.CursorShape.PointingHandCursor)

        self.speak_button = QPushButton("Speak", self.response_card)
        self.speak_button.setObjectName("CardActionBtn")
        self.speak_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.speak_button.setVisible(bool(self.config.tts.enabled))

        self.dismiss_card_button = QToolButton(self.response_card)
        self.dismiss_card_button.setObjectName("DismissCardBtn")
        self.dismiss_card_button.setText("×")
        self.dismiss_card_button.setToolTip("Close response")
        self.dismiss_card_button.setCursor(Qt.CursorShape.PointingHandCursor)

        header.addWidget(self.status_label)
        header.addStretch(1)
        header.addWidget(self.stop_button)
        header.addWidget(self.copy_button)
        header.addWidget(self.speak_button)
        header.addWidget(self.dismiss_card_button)
        card_layout.addLayout(header)

        self.response_text = QPlainTextEdit(self.response_card)
        self.response_text.setObjectName("ResponseText")
        self.response_text.setReadOnly(True)
        self.response_text.setMinimumHeight(84)
        self.response_text.setMaximumHeight(248)
        self.response_text.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        card_layout.addWidget(self.response_text)
        root.addWidget(self.response_card)

        self._card_anim = QPropertyAnimation(self.response_card, b"maximumHeight", self)
        self._card_anim.setDuration(160)
        self._card_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._card_anim.valueChanged.connect(lambda _v: self.adjustSize())

    def _build_tray(self) -> None:
        self.tray_icon = QSystemTrayIcon(load_app_icon(), self)
        self.tray_icon.setToolTip("AGY Voice Pilot")

        self.tray_menu = QMenu()
        hotkey_label = self.config.toggle_hotkey.upper()
        self.show_action = QAction(f"Show ({hotkey_label})", self)
        self.cu_action = QAction("Toggle /computer-use", self)
        self.cu_action.setCheckable(True)
        self.cu_action.setChecked(self._computer_use_enabled)
        self.quit_action = QAction("Quit", self)

        self.tray_menu.addAction(self.show_action)
        self.tray_menu.addAction(self.cu_action)
        self.tray_menu.addSeparator()
        self.tray_menu.addAction(self.quit_action)

        self.tray_icon.setContextMenu(self.tray_menu)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray_icon.show()

    def _wire_signals(self) -> None:
        self.cu_button.toggled.connect(self.set_computer_use)
        self.cu_action.toggled.connect(self.set_computer_use)
        self.hide_button.clicked.connect(self.hide_pill)
        self.wave_button.clicked.connect(self._toggle_dictation)

        self.prompt_input.submit_requested.connect(self.submit_prompt)
        self.prompt_input.escape_pressed.connect(self._handle_escape)
        self.prompt_input.files_dropped.connect(self._add_attachments)
        self.prompt_input.image_pasted.connect(self._save_and_attach_image)

        self.stop_button.clicked.connect(self.cancel_active)
        self.copy_button.clicked.connect(self._copy_response)
        self.speak_button.clicked.connect(self._toggle_speak)
        self.dismiss_card_button.clicked.connect(self._collapse_card)

        self.show_action.triggered.connect(self.show_and_focus)
        self.quit_action.triggered.connect(self._trigger_quit)
        self.tray_icon.activated.connect(self._on_tray_activated)

        self._chunk_received.connect(self._append_stream_chunk)
        self._stream_finished.connect(self._on_stream_finished)
        self._stream_failed.connect(self._on_stream_failed)
        self._audio_level_signal.connect(self.wave_button.set_level)
        self._stt_finished.connect(self._on_stt_finished)
        self._stt_failed.connect(self._on_stt_failed)
        self._tts_state_signal.connect(self._on_tts_state_changed)

    def _position_hide_button(self) -> None:
        bar_geo = self.pill_bar.geometry()
        x = bar_geo.right() - 10
        y = max(2, bar_geo.top() - 6)
        self.hide_button.move(x, y)
        self.hide_button.raise_()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._position_hide_button()

    def _center_on_screen(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        x = geo.x() + (geo.width() - self.width()) // 2
        y = geo.y() + int(geo.height() * 0.20)
        self.move(x, y)

    def show_and_focus(self) -> None:
        self.adjustSize()
        if not self._user_moved:
            self._center_on_screen()
        self.show()
        self.raise_()
        self.activateWindow()
        self.prompt_input.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
        self.prompt_input.setCursorPosition(len(self.prompt_input.text()))
        self._position_hide_button()

    def hide_pill(self) -> None:
        self.hide()

    def toggle_visibility(self) -> None:
        if self.isVisible():
            self.hide_pill()
        else:
            self.show_and_focus()

    def set_computer_use(self, enabled: bool) -> None:
        state = bool(enabled)
        self._computer_use_enabled = state
        if self.cu_button.isChecked() != state:
            self.cu_button.blockSignals(True)
            self.cu_button.setChecked(state)
            self.cu_button.blockSignals(False)
        if self.cu_action.isChecked() != state:
            self.cu_action.blockSignals(True)
            self.cu_action.setChecked(state)
            self.cu_action.blockSignals(False)
        tip = "Computer Use: ON (/computer-use)" if state else "Computer Use: OFF"
        self.cu_button.setToolTip(tip)
        self.cu_button.update()

    def toggle_computer_use(self) -> None:
        self.set_computer_use(not self._computer_use_enabled)

    # --- Attachments (Drag & Drop + Ctrl+V image paste) ---

    def _set_drag_highlight(self, active: bool) -> None:
        self.pill_bar.setProperty("dragActive", active)
        self.pill_bar.style().unpolish(self.pill_bar)
        self.pill_bar.style().polish(self.pill_bar)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        mime = event.mimeData()
        if mime is not None and (mime.hasUrls() or mime.hasImage()):
            self._set_drag_highlight(True)
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        mime = event.mimeData()
        if mime is not None and (mime.hasUrls() or mime.hasImage()):
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:
        self._set_drag_highlight(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        self._set_drag_highlight(False)
        mime = event.mimeData()
        if mime is not None:
            if mime.hasUrls():
                paths = [
                    u.toLocalFile() for u in mime.urls() if u.isLocalFile() and u.toLocalFile()
                ]
                if paths:
                    self._add_attachments(paths)
                    event.acceptProposedAction()
                    return
            if mime.hasImage():
                image = mime.imageData()
                if isinstance(image, QImage) and not image.isNull():
                    self._save_and_attach_image(image)
                    event.acceptProposedAction()
                    return
        super().dropEvent(event)

    def add_attachment(self, path: Path | str) -> bool:
        p = Path(path)
        if not str(p).strip():
            return False
        if any(str(existing).lower() == str(p).lower() for existing in self._attachments):
            return False
        self._attachments.append(p)
        self._rebuild_chips()
        return True

    def _add_attachments(self, paths: list[str]) -> None:
        for raw in paths:
            self.add_attachment(raw)

    def remove_attachment(self, path: Path | str) -> None:
        target = str(Path(path)).lower()
        self._attachments = [p for p in self._attachments if str(p).lower() != target]
        self._rebuild_chips()

    def clear_attachments(self) -> None:
        self._attachments.clear()
        self._rebuild_chips()

    def _save_and_attach_image(self, image: QImage) -> Path | None:
        if image.isNull():
            return None
        self.config.temp_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        out_path = self.config.temp_dir / f"clipboard_{stamp}_{uuid.uuid4().hex[:6]}.png"
        if image.save(str(out_path), "PNG"):
            self.add_attachment(out_path)
            return out_path
        return None

    def paste_clipboard_content(self) -> bool:
        return self.prompt_input._try_paste_media()

    def _rebuild_chips(self) -> None:
        while self._chip_layout.count() > 1:
            item = self._chip_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

        for path in self._attachments:
            chip = QFrame(self.chip_tray)
            chip.setObjectName("AttachmentChip")
            chip_layout = QHBoxLayout(chip)
            chip_layout.setContentsMargins(8, 3, 6, 3)
            chip_layout.setSpacing(4)

            label_text = path.name or str(path)
            if len(label_text) > 26:
                label_text = f"{label_text[:23]}..."
            lbl = QLabel(label_text, chip)
            lbl.setObjectName("ChipLabel")
            lbl.setToolTip(str(path))

            rm_btn = QToolButton(chip)
            rm_btn.setObjectName("ChipRemoveBtn")
            rm_btn.setText("×")
            rm_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            rm_btn.clicked.connect(lambda _checked=False, p=path: self.remove_attachment(p))

            chip_layout.addWidget(lbl)
            chip_layout.addWidget(rm_btn)
            self._chip_layout.insertWidget(self._chip_layout.count() - 1, chip)

        self.chip_tray.setVisible(bool(self._attachments))
        self.adjustSize()

    # --- Antigravity Streaming ---

    def _expand_card(self) -> None:
        if not self.response_card.isVisible():
            self.response_card.setVisible(True)
        self._card_anim.stop()
        self._card_anim.setStartValue(self.response_card.maximumHeight())
        self._card_anim.setEndValue(CARD_MAX_HEIGHT)
        self._card_anim.start()

    def _update_elapsed_status(self) -> None:
        if self._is_streaming:
            elapsed = max(0.0, time.monotonic() - self._run_started_at)
            self.status_label.setText(f"{self._run_status_prefix} {elapsed:.1f}s")

    def _collapse_card(self) -> None:
        self._elapsed_timer.stop()
        if self._is_streaming:
            self.cancel_active()
        self.tts.stop_immediately()
        self._card_anim.stop()
        self.response_card.setMaximumHeight(0)
        self.response_card.setVisible(False)
        self.adjustSize()

    def submit_prompt(self) -> bool:
        raw_text = self.prompt_input.text().strip()
        attached = list(self._attachments)
        if not raw_text and not attached:
            return False

        if self._is_streaming:
            self.cancel_active()
        self.tts.stop_immediately()

        self.prompt_input.clear()
        self.clear_attachments()

        # Zero-latency Fast App Launcher for simple single-step launch requests
        if not attached and raw_text:
            try:
                launched = self.launcher.try_launch(raw_text)
            except Exception as exc:
                logger.warning("FastAppLauncher failed for %r: %s", raw_text, exc)
                launched = None
            if launched is not None:
                app_name, elapsed_ms = launched
                msg = f"Opened {app_name} ({elapsed_ms:.0f}ms)"
                self._is_streaming = False
                self._last_response = msg
                self.response_text.setPlainText(msg)
                self.status_label.setText("Done")
                self.stop_button.setVisible(False)
                self.copy_button.setText("Copy")
                self._expand_card()
                return True

        use_cu = self._computer_use_enabled or raw_text.lower().startswith(("/cu", "/computer-use"))
        self._is_streaming = True
        self._last_response = ""
        self._run_started_at = time.monotonic()
        self._run_status_prefix = "Working (/computer-use)..." if use_cu else "Working..."
        self.response_text.clear()
        self.status_label.setText(f"{self._run_status_prefix} 0.0s")
        self.stop_button.setVisible(True)
        self.copy_button.setText("Copy")
        self._expand_card()
        self._elapsed_timer.start()

        cancel_ev = threading.Event()
        self._cancel_event = cancel_ev

        def _worker() -> None:
            try:
                for chunk in self.client.stream_prompt(
                    raw_text,
                    computer_use=self._computer_use_enabled,
                    attachments=attached,
                    workspace_dir=self.config.workspace_dir,
                    cancel_event=cancel_ev,
                ):
                    if cancel_ev.is_set():
                        break
                    self._chunk_received.emit(chunk)
                self._stream_finished.emit(cancel_ev.is_set())
            except Exception as exc:
                self._stream_failed.emit(str(exc))

        self._worker_thread = threading.Thread(target=_worker, name="agy-cli-stream", daemon=True)
        self._worker_thread.start()
        return True

    def _append_stream_chunk(self, chunk: str) -> None:
        self._last_response += chunk
        cursor = self.response_text.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        cursor.insertText(chunk)
        self.response_text.setTextCursor(cursor)
        self.response_text.ensureCursorVisible()

    def _on_stream_finished(self, cancelled: bool) -> None:
        self._elapsed_timer.stop()
        self._is_streaming = False
        self.stop_button.setVisible(False)
        self.status_label.setText("Stopped" if cancelled else "Done")

    def _on_stream_failed(self, error_msg: str) -> None:
        self._elapsed_timer.stop()
        self._is_streaming = False
        self.stop_button.setVisible(False)
        self.status_label.setText("Error")
        if error_msg:
            self._append_stream_chunk(f"\n[Error] {error_msg}\n")

    def cancel_active(self) -> None:
        self._elapsed_timer.stop()
        if self.recorder.is_recording:
            self.recorder.abort()
            self.wave_button.set_state("idle")
        if self._cancel_event is not None:
            self._cancel_event.set()
        self.client.cancel()
        self.tts.stop_immediately()
        self._is_streaming = False
        self.stop_button.setVisible(False)
        if self.response_card.isVisible():
            self.status_label.setText("Stopped")

    def _handle_escape(self) -> None:
        if self.recorder.is_recording or self._is_streaming or self.tts.is_speaking:
            self.cancel_active()
            return
        self.hide_pill()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self._handle_escape()
            event.accept()
            return
        super().keyPressEvent(event)

    # --- Voice Dictation (Waveform Click or F9 Push-to-Talk) ---

    def _toggle_dictation(self) -> None:
        if self.recorder.is_recording:
            self.stop_ptt_recording()
        else:
            self.start_ptt_recording()

    def start_ptt_recording(self) -> None:
        if not self.isVisible():
            self.show_and_focus()
        if self.recorder.is_recording:
            return
        self.tts.stop_immediately()
        try:
            started = self.recorder.start()
        except Exception as exc:
            logger.warning("Microphone start failed: %s", exc)
            self.wave_button.set_state("idle")
            return
        if started:
            self.wave_button.set_state("recording")

    def stop_ptt_recording(self) -> None:
        if not self.recorder.is_recording:
            return
        audio = self.recorder.stop()
        if audio.size == 0:
            self.wave_button.set_state("idle")
            return

        self.wave_button.set_state("transcribing")

        def _transcribe() -> None:
            try:
                result = self.stt.transcribe_with_metadata(audio)
                self._stt_finished.emit(result.text)
            except Exception as exc:
                self._stt_failed.emit(str(exc))

        self._stt_thread = threading.Thread(target=_transcribe, name="agy-stt-worker", daemon=True)
        self._stt_thread.start()

    def _on_stt_finished(self, text: str) -> None:
        self.wave_button.set_state("idle")
        cleaned = (text or "").strip()
        if cleaned:
            existing = self.prompt_input.text().strip()
            combined = f"{existing} {cleaned}".strip() if existing else cleaned
            self.prompt_input.setText(combined)
            self.prompt_input.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
            self.prompt_input.setCursorPosition(len(combined))

    def _on_stt_failed(self, error_msg: str) -> None:
        self.wave_button.set_state("idle")
        logger.warning("STT transcription failed: %s", error_msg)

    # --- Copy & Optional Interruptible TTS ---

    def _copy_response(self) -> None:
        text = self.response_text.toPlainText().strip()
        clipboard = QApplication.clipboard()
        if text and clipboard is not None:
            clipboard.setText(text)
            self.copy_button.setText("Copied")
            QTimer.singleShot(1200, lambda: self.copy_button.setText("Copy"))

    def _toggle_speak(self) -> None:
        if self.tts.is_speaking:
            self.tts.stop_immediately()
            return
        text = self.response_text.toPlainText().strip()
        if text:
            self.tts.speak(text, blocking=False)

    def _on_tts_state_changed(self, speaking: bool) -> None:
        self.speak_button.setText("Stop Audio" if speaking else "Speak")

    # --- Window Dragging & Tray ---

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            self._user_moved = True
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_offset = None
        super().mouseReleaseEvent(event)

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.DoubleClick,
            QSystemTrayIcon.ActivationReason.Trigger,
        ):
            self.show_and_focus()

    def _trigger_quit(self) -> None:
        if self._on_quit is not None:
            self._on_quit()
        else:
            self.shutdown()
            app = QApplication.instance()
            if app is not None:
                app.quit()

    def shutdown(self) -> None:
        self.cancel_active()
        try:
            self.tray_icon.hide()
        except Exception:
            pass
        self.close()
