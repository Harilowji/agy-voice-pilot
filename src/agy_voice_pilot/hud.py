"""Minimalist dark-glass Always-on-Top floating HUD (no focus stealing on Windows)."""

from __future__ import annotations

import ctypes
import logging
import queue
import sys
import tkinter as tk
from collections.abc import Callable
from typing import Any

from .config import HudConfig

logger = logging.getLogger(__name__)

# Status palette (dark glass)
_BG_SURFACE = "#0F172A"
_BG_BORDER = "#334155"
_BG_BTN = "#1E293B"
_BG_BTN_ACTIVE = "#334155"
_FG_PRIMARY = "#F8FAFC"
_FG_MUTED = "#94A3B8"

_STATUS_COLORS: dict[str, str] = {
    "IDLE": "#38BDF8",
    "LISTENING": "#22C55E",
    "THINKING": "#F59E0B",
    "SPEAKING": "#A855F7",
    "STOPPED": "#EF4444",
    "STOPPED (MCP CUT)": "#EF4444",
    "BLOCKED": "#FB7185",
}


def _apply_no_activate_style(root: tk.Tk) -> None:
    """Prevent clicking the HUD from stealing keyboard focus on Windows."""
    if sys.platform != "win32":
        return
    try:
        root.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id()
        gwl_exstyle = -20
        ws_ex_toolwindow = 0x00000080
        ws_ex_noactivate = 0x08000000
        ws_ex_topmost = 0x00000008
        current_style = ctypes.windll.user32.GetWindowLongW(hwnd, gwl_exstyle)
        new_style = current_style | ws_ex_toolwindow | ws_ex_noactivate | ws_ex_topmost
        ctypes.windll.user32.SetWindowLongW(hwnd, gwl_exstyle, new_style)
    except Exception:
        logger.debug("Could not apply WS_EX_NOACTIVATE style", exc_info=True)


class VoicePilotHUD:
    """Compact floating status pill & control strip for agy-voice-pilot."""

    def __init__(
        self,
        config: HudConfig | None = None,
        initial_mode: str = "SAFE_PASTE",
        initial_voice_guard: bool = False,
        on_toggle_mode: Callable[[], str] | None = None,
        on_toggle_voice_guard: Callable[[], bool] | None = None,
        on_emergency_stop: Callable[[], Any] | None = None,
        on_close: Callable[[], None] | None = None,
    ) -> None:
        self.config = config or HudConfig()
        self._mode = initial_mode
        self._voice_guard = initial_voice_guard
        self._on_toggle_mode = on_toggle_mode
        self._on_toggle_voice_guard = on_toggle_voice_guard
        self._on_emergency_stop = on_emergency_stop
        self._on_close = on_close

        self._queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._root: tk.Tk | None = None
        self._status_dot: tk.Canvas | None = None
        self._dot_id: int | None = None
        self._status_label: tk.Label | None = None
        self._detail_label: tk.Label | None = None
        self._mode_btn: tk.Button | None = None
        self._guard_btn: tk.Button | None = None
        self._meter_canvas: tk.Canvas | None = None
        self._meter_bar_id: int | None = None
        self._meter_level: float = 0.0
        self._meter_color: str = "#22C55E"
        self._countdown_preview: str = ""
        self._countdown_remaining: float = 0.0
        self._countdown_total: float = 0.0
        self._countdown_active: bool = False
        self._drag_origin: tuple[int, int] = (0, 0)
        self._closed = False

    def set_status(self, status: str, detail: str = "") -> None:
        """Thread-safe HUD status update."""
        self._queue.put(("status", (status, detail)))

    def set_mode_label(self, mode: str) -> None:
        """Thread-safe SAFE/AUTO mode label update."""
        self._queue.put(("mode", mode))

    def set_voice_guard_label(self, enabled: bool) -> None:
        """Thread-safe Voice Guard toggle label update."""
        self._queue.put(("guard", enabled))

    def set_audio_level(self, level: float) -> None:
        """Thread-safe live mic level update (stored directly without queueing)."""
        clamped = max(0.0, min(1.0, float(level)))
        self._meter_level = clamped
        self._meter_color = "#F59E0B" if clamped > 0.9 else "#22C55E"

    def set_countdown(self, preview: str, remaining: float, total: float) -> None:
        """Thread-safe AUTO_SEND countdown progress & preview update."""
        rem = float(remaining)
        tot = float(total)
        if rem > 0.0 and tot > 0.0:
            self._meter_level = max(0.0, min(1.0, rem / tot))
            self._meter_color = "#F59E0B"
            self._countdown_preview = preview
            self._countdown_remaining = rem
            self._countdown_total = tot
            self._countdown_active = True
        else:
            self._meter_level = 0.0
            self._countdown_preview = ""
            self._countdown_remaining = 0.0
            self._countdown_total = 0.0
            self._countdown_active = False

    def request_close(self) -> None:
        """Thread-safe close request."""
        self._queue.put(("close", None))

    def _build_ui(self) -> tk.Tk:
        root = tk.Tk()
        root.title("agy-voice-pilot HUD")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        try:
            root.attributes("-alpha", float(self.config.opacity))
        except tk.TclError:
            pass
        root.configure(bg=_BG_BORDER)

        container = tk.Frame(root, bg=_BG_SURFACE, padx=10, pady=8)
        container.pack(fill="both", expand=True, padx=1, pady=1)

        # Top row: drag handle / status indicator + controls
        top_row = tk.Frame(container, bg=_BG_SURFACE)
        top_row.pack(fill="x")

        dot_canvas = tk.Canvas(
            top_row,
            width=12,
            height=12,
            bg=_BG_SURFACE,
            highlightthickness=0,
        )
        dot_id = dot_canvas.create_oval(2, 2, 10, 10, fill=_STATUS_COLORS["IDLE"], outline="")
        dot_canvas.pack(side="left", padx=(0, 6))

        status_label = tk.Label(
            top_row,
            text="IDLE",
            fg=_FG_PRIMARY,
            bg=_BG_SURFACE,
            font=("Segoe UI", 9, "bold"),
            anchor="w",
            width=18,
        )
        status_label.pack(side="left")

        mode_btn = tk.Button(
            top_row,
            text=self._format_mode_text(self._mode),
            command=self._handle_mode_click,
            fg="#34D399" if self._mode == "SAFE_PASTE" else "#FBBF24",
            bg=_BG_BTN,
            activebackground=_BG_BTN_ACTIVE,
            activeforeground=_FG_PRIMARY,
            relief="flat",
            bd=0,
            padx=8,
            pady=2,
            font=("Segoe UI", 8, "bold"),
            takefocus=0,
            cursor="hand2",
        )
        mode_btn.pack(side="left", padx=(4, 4))

        guard_btn = tk.Button(
            top_row,
            text=self._format_guard_text(self._voice_guard),
            command=self._handle_guard_click,
            fg="#C084FC" if self._voice_guard else _FG_MUTED,
            bg=_BG_BTN,
            activebackground=_BG_BTN_ACTIVE,
            activeforeground=_FG_PRIMARY,
            relief="flat",
            bd=0,
            padx=8,
            pady=2,
            font=("Segoe UI", 8, "bold"),
            takefocus=0,
            cursor="hand2",
        )
        guard_btn.pack(side="left", padx=(0, 6))

        stop_btn = tk.Button(
            top_row,
            text="STOP (F12)",
            command=self._handle_stop_click,
            fg="#FFFFFF",
            bg="#DC2626",
            activebackground="#EF4444",
            activeforeground="#FFFFFF",
            relief="flat",
            bd=0,
            padx=10,
            pady=2,
            font=("Segoe UI", 8, "bold"),
            takefocus=0,
            cursor="hand2",
        )
        stop_btn.pack(side="left")

        meter_canvas = tk.Canvas(
            container,
            height=4,
            bg=_BG_BTN,
            highlightthickness=0,
            bd=0,
        )
        meter_canvas.pack(fill="x", pady=(6, 0))
        meter_bar_id = meter_canvas.create_rectangle(0, 0, 0, 4, fill="#22C55E", outline="")

        detail_label = tk.Label(
            container,
            text="F9: Push-to-Talk | F12 / Corner: Cut MCP | Ctrl+Alt+R: Read",
            fg=_FG_MUTED,
            bg=_BG_SURFACE,
            font=("Segoe UI", 8),
            anchor="w",
        )
        detail_label.pack(fill="x", pady=(4, 0))

        # Bind dragging on status/meter/detail labels
        for drag_widget in (
            container,
            top_row,
            dot_canvas,
            status_label,
            meter_canvas,
            detail_label,
        ):
            drag_widget.bind("<ButtonPress-1>", self._start_drag)
            drag_widget.bind("<B1-Motion>", self._do_drag)

        root.update_idletasks()
        width = root.winfo_reqwidth()
        screen_w = root.winfo_screenwidth()
        x = max(8, screen_w - width - int(self.config.margin_right))
        y = max(8, int(self.config.margin_top))
        root.geometry(f"+{x}+{y}")

        _apply_no_activate_style(root)

        self._root = root
        self._status_dot = dot_canvas
        self._dot_id = dot_id
        self._status_label = status_label
        self._detail_label = detail_label
        self._mode_btn = mode_btn
        self._guard_btn = guard_btn
        self._meter_canvas = meter_canvas
        self._meter_bar_id = meter_bar_id
        return root

    @staticmethod
    def _format_mode_text(mode: str) -> str:
        return "SAFE" if mode == "SAFE_PASTE" else "AUTO"

    @staticmethod
    def _format_guard_text(enabled: bool) -> str:
        return "GUARD: ON" if enabled else "GUARD: OFF"

    def _start_drag(self, event: tk.Event[Any]) -> None:
        self._drag_origin = (event.x, event.y)

    def _do_drag(self, event: tk.Event[Any]) -> None:
        if self._root is None:
            return
        dx = event.x - self._drag_origin[0]
        dy = event.y - self._drag_origin[1]
        new_x = self._root.winfo_x() + dx
        new_y = self._root.winfo_y() + dy
        self._root.geometry(f"+{new_x}+{new_y}")

    def _handle_mode_click(self) -> None:
        if self._on_toggle_mode is not None:
            new_mode = self._on_toggle_mode()
        else:
            new_mode = "AUTO_SEND" if self._mode == "SAFE_PASTE" else "SAFE_PASTE"
        self._apply_mode(new_mode)

    def _handle_guard_click(self) -> None:
        if self._on_toggle_voice_guard is not None:
            new_state = self._on_toggle_voice_guard()
        else:
            new_state = not self._voice_guard
        self._apply_guard(new_state)

    def _handle_stop_click(self) -> None:
        if self._on_emergency_stop is not None:
            self._on_emergency_stop()
        else:
            self._apply_status("STOPPED (MCP CUT)", "Manual emergency stop triggered")

    def _apply_status(self, status: str, detail: str) -> None:
        color = _STATUS_COLORS.get(status, _STATUS_COLORS["IDLE"])
        if self._status_dot is not None and self._dot_id is not None:
            self._status_dot.itemconfig(self._dot_id, fill=color)
        if self._status_label is not None:
            self._status_label.config(text=status, fg=color if "STOPPED" in status else _FG_PRIMARY)
        if self._detail_label is not None and detail:
            self._detail_label.config(text=detail[:76])

    def _apply_mode(self, mode: str) -> None:
        self._mode = mode
        if self._mode_btn is not None:
            self._mode_btn.config(
                text=self._format_mode_text(mode),
                fg="#34D399" if mode == "SAFE_PASTE" else "#FBBF24",
            )

    def _apply_guard(self, enabled: bool) -> None:
        self._voice_guard = enabled
        if self._guard_btn is not None:
            self._guard_btn.config(
                text=self._format_guard_text(enabled),
                fg="#C084FC" if enabled else _FG_MUTED,
            )

    def _drain_queue(self) -> None:
        if self._closed or self._root is None:
            return
        try:
            while True:
                kind, payload = self._queue.get_nowait()
                if kind == "status":
                    status, detail = payload
                    self._apply_status(status, detail)
                elif kind == "mode":
                    self._apply_mode(str(payload))
                elif kind == "guard":
                    self._apply_guard(bool(payload))
                elif kind == "close":
                    self._shutdown()
                    return
        except queue.Empty:
            pass

        if self._meter_canvas is not None and self._meter_bar_id is not None:
            bar_w = max(1, int(self._meter_canvas.winfo_width()))
            fill_w = int(round(bar_w * max(0.0, min(1.0, self._meter_level))))
            self._meter_canvas.coords(self._meter_bar_id, 0, 0, fill_w, 4)
            self._meter_canvas.itemconfig(self._meter_bar_id, fill=self._meter_color)

        if self._countdown_active and self._detail_label is not None:
            preview = self._countdown_preview
            truncated = f"{preview[:48]}..." if len(preview) > 51 else preview
            self._detail_label.config(
                text=f"[Esc hủy {self._countdown_remaining:.1f}s] {truncated}"
            )

        if not self._closed and self._root is not None:
            self._root.after(40, self._drain_queue)

    def _shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._on_close is not None:
            try:
                self._on_close()
            except Exception:
                pass
        if self._root is not None:
            try:
                self._root.quit()
                self._root.destroy()
            except Exception:
                pass
            self._root = None

    def run(self, auto_close_ms: int | None = None) -> None:
        """Start tkinter main loop; optionally auto-close after `auto_close_ms` for smoke tests."""
        root = self._build_ui()
        root.protocol("WM_DELETE_WINDOW", self._shutdown)
        root.after(40, self._drain_queue)
        if auto_close_ms is not None and auto_close_ms > 0:
            root.after(auto_close_ms, self._shutdown)
        root.mainloop()
