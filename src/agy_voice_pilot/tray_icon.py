"""Native pure-Win32 Windows System Tray icon (zero third-party dependencies)."""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

# Win32 constants
WM_NULL = 0x0000
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_CONTEXTMENU = 0x007B
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_APP = 0x8000
WM_TRAYICON = WM_APP + 1

NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004

IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
LR_DEFAULTSIZE = 0x0040
IDI_APPLICATION = 32512

MF_STRING = 0x00000000
MF_SEPARATOR = 0x00000800
TPM_LEFTALIGN = 0x0000
TPM_BOTTOMALIGN = 0x0020
TPM_RIGHTBUTTON = 0x0002
TPM_RETURNCMD = 0x0100

MENU_OPEN_APP = 1001
MENU_TOGGLE_CALL = 1002
MENU_TOGGLE_HANDS_FREE = 1003
MENU_TOGGLE_MCP = 1004
MENU_EMERGENCY_STOP = 1005
MENU_QUIT = 1006

DEFAULT_ICON_PATH = Path(__file__).resolve().parent / "assets" / "app_icon.ico"


def format_tray_tooltip(status: str = "IDLE", mcp_enabled: bool | None = None) -> str:
    """Format concise <=127-char tooltip for Windows Shell_NotifyIconW."""
    clean_status = (status or "IDLE").strip() or "IDLE"
    if mcp_enabled is True:
        mcp_label = "ON"
    elif mcp_enabled is False:
        mcp_label = "OFF"
    else:
        mcp_label = "N/A"
    text = f"AGY Voice Pilot — {clean_status} | MCP: {mcp_label}"
    return text[:127]


@dataclass
class TrayCallbacks:
    on_open_app: Callable[[], None] | None = None
    on_toggle_call_mode: Callable[[], None] | None = None
    on_toggle_hands_free: Callable[[], None] | None = None
    on_toggle_mcp: Callable[[], None] | None = None
    on_emergency_stop: Callable[[], None] | None = None
    on_quit: Callable[[], None] | None = None
    get_mcp_enabled: Callable[[], bool | None] | None = None
    get_hands_free: Callable[[], bool] | None = None


if sys.platform == "win32":
    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(
        LRESULT,
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    )

    class _WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("style", wintypes.UINT),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HICON),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
            ("hIconSm", wintypes.HICON),
        ]

    class _NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("hWnd", wintypes.HWND),
            ("uID", wintypes.UINT),
            ("uFlags", wintypes.UINT),
            ("uCallbackMessage", wintypes.UINT),
            ("hIcon", wintypes.HICON),
            ("szTip", ctypes.c_wchar * 128),
            ("dwState", wintypes.DWORD),
            ("dwStateMask", wintypes.DWORD),
            ("szInfo", ctypes.c_wchar * 256),
            ("uTimeoutOrVersion", wintypes.UINT),
            ("szInfoTitle", ctypes.c_wchar * 64),
            ("dwInfoFlags", wintypes.DWORD),
        ]

    class _POINT(ctypes.Structure):
        _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

    class _MSG(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("message", wintypes.UINT),
            ("wParam", wintypes.WPARAM),
            ("lParam", wintypes.LPARAM),
            ("time", wintypes.DWORD),
            ("pt", _POINT),
        ]


_PRIVATE_WIN32_APIS: tuple[ctypes.WinDLL, ctypes.WinDLL, ctypes.WinDLL] | None = None


def _configure_win32_apis() -> tuple[ctypes.WinDLL, ctypes.WinDLL, ctypes.WinDLL]:
    """Return module-private Win32 DLL handles isolated from shared ctypes.windll mutations."""
    global _PRIVATE_WIN32_APIS
    if _PRIVATE_WIN32_APIS is not None:
        return _PRIVATE_WIN32_APIS

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE

    user32.DefWindowProcW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.DefWindowProcW.restype = LRESULT

    user32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
    user32.RegisterClassExW.restype = wintypes.ATOM

    user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
    user32.UnregisterClassW.restype = wintypes.BOOL

    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.HMENU,
        wintypes.HINSTANCE,
        wintypes.LPVOID,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND

    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.DestroyWindow.restype = wintypes.BOOL

    user32.PostMessageW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.PostMessageW.restype = wintypes.BOOL

    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.PostQuitMessage.restype = None

    user32.GetMessageW.argtypes = [
        ctypes.POINTER(_MSG),
        wintypes.HWND,
        wintypes.UINT,
        wintypes.UINT,
    ]
    user32.GetMessageW.restype = wintypes.BOOL

    user32.TranslateMessage.argtypes = [ctypes.POINTER(_MSG)]
    user32.TranslateMessage.restype = wintypes.BOOL

    user32.DispatchMessageW.argtypes = [ctypes.POINTER(_MSG)]
    user32.DispatchMessageW.restype = LRESULT

    user32.CreatePopupMenu.argtypes = []
    user32.CreatePopupMenu.restype = wintypes.HMENU

    user32.AppendMenuW.argtypes = [
        wintypes.HMENU,
        wintypes.UINT,
        ctypes.c_size_t,
        wintypes.LPCWSTR,
    ]
    user32.AppendMenuW.restype = wintypes.BOOL

    user32.TrackPopupMenu.argtypes = [
        wintypes.HMENU,
        wintypes.UINT,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.LPVOID,
    ]
    user32.TrackPopupMenu.restype = wintypes.UINT

    user32.DestroyMenu.argtypes = [wintypes.HMENU]
    user32.DestroyMenu.restype = wintypes.BOOL

    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL

    user32.GetCursorPos.argtypes = [ctypes.POINTER(_POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL

    user32.LoadImageW.argtypes = [
        wintypes.HINSTANCE,
        wintypes.LPCWSTR,
        wintypes.UINT,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.LoadImageW.restype = wintypes.HANDLE

    user32.LoadIconW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
    user32.LoadIconW.restype = wintypes.HICON

    user32.DestroyIcon.argtypes = [wintypes.HICON]
    user32.DestroyIcon.restype = wintypes.BOOL

    shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(_NOTIFYICONDATAW)]
    shell32.Shell_NotifyIconW.restype = wintypes.BOOL

    _PRIVATE_WIN32_APIS = (user32, shell32, kernel32)
    return _PRIVATE_WIN32_APIS


class WindowsTrayIcon:
    """Native Windows notification-area tray icon running on a background Win32 message thread."""

    def __init__(
        self,
        callbacks: TrayCallbacks | None = None,
        icon_path: Path | None = None,
        headless: bool = False,
        force_enable: bool = False,
    ) -> None:
        self.callbacks = callbacks or TrayCallbacks()
        self.icon_path = icon_path or DEFAULT_ICON_PATH
        self.headless = bool(headless)
        self._force_enable = bool(force_enable)

        self._lock = threading.Lock()
        self._tooltip = format_tray_tooltip("IDLE", None)
        self._status = "IDLE"
        self._mcp_enabled: bool | None = None
        self._running = False
        self._thread: threading.Thread | None = None
        self._ready_event = threading.Event()
        self._hwnd: int | None = None
        self._hicon: int | None = None
        self._owns_icon = False
        self._class_name = f"AgyVoicePilotTray_{os.getpid()}_{id(self)}"
        self._wndproc_ref: object | None = None

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def tooltip(self) -> str:
        with self._lock:
            return self._tooltip

    def _should_skip_native(self) -> bool:
        if self.headless:
            return True
        if sys.platform != "win32":
            return True
        if not self._force_enable and os.environ.get("PYTEST_CURRENT_TEST"):
            return True
        return False

    def start(self) -> bool:
        """Start the Win32 tray icon thread; gracefully no-op on headless/non-Windows."""
        if self._should_skip_native():
            return False
        with self._lock:
            if self._running:
                return True
            self._ready_event.clear()
            self._thread = threading.Thread(
                target=self._run_message_loop,
                name="agy-win32-tray",
                daemon=True,
            )
            self._thread.start()

        self._ready_event.wait(timeout=2.0)
        return self._running

    def stop(self) -> None:
        """Remove tray icon and cleanly exit the Win32 message loop."""
        with self._lock:
            hwnd = self._hwnd
            thread = self._thread
            was_running = self._running
            self._running = False

        if was_running and hwnd and sys.platform == "win32":
            try:
                user32, _shell32, _kernel32 = _configure_win32_apis()
                user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            except Exception:
                pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.5)
        with self._lock:
            self._thread = None
            self._hwnd = None

    def update_tooltip(
        self,
        status: str | None = None,
        mcp_enabled: bool | None = None,
        *,
        update_mcp: bool = False,
    ) -> str:
        """Update dynamic tray tooltip text (`AGY Voice Pilot — <STATUS> | MCP: ON/OFF`)."""
        with self._lock:
            if status is not None:
                self._status = status
            if update_mcp:
                self._mcp_enabled = mcp_enabled
            self._tooltip = format_tray_tooltip(self._status, self._mcp_enabled)
            tip = self._tooltip
            hwnd = self._hwnd
            running = self._running

        if running and hwnd and sys.platform == "win32":
            try:
                _user32, shell32, _kernel32 = _configure_win32_apis()
                nid = _NOTIFYICONDATAW()
                nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
                nid.hWnd = hwnd
                nid.uID = 1
                nid.uFlags = NIF_TIP
                nid.szTip = tip
                shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))
            except Exception as exc:
                logger.debug("Tray tooltip modify failed: %s", exc)
        return tip

    def handle_double_click(self) -> None:
        """Dispatch tray icon double-click callback safely."""
        cb = self.callbacks.on_open_app
        if cb is not None:
            self._invoke_async(cb)

    def handle_menu_command(self, cmd_id: int) -> bool:
        """Dispatch a right-click popup menu command ID safely."""
        mapping: dict[int, Callable[[], None] | None] = {
            MENU_OPEN_APP: self.callbacks.on_open_app,
            MENU_TOGGLE_CALL: self.callbacks.on_toggle_call_mode,
            MENU_TOGGLE_HANDS_FREE: self.callbacks.on_toggle_hands_free,
            MENU_TOGGLE_MCP: self.callbacks.on_toggle_mcp,
            MENU_EMERGENCY_STOP: self.callbacks.on_emergency_stop,
            MENU_QUIT: self.callbacks.on_quit,
        }
        if cmd_id not in mapping:
            return False
        cb = mapping[cmd_id]
        if cb is not None:
            self._invoke_async(cb)
        return True

    def _invoke_async(self, cb: Callable[[], None]) -> None:
        """Run tray callback off the Win32 message thread so the tray UI never blocks."""
        if self._should_skip_native():
            cb()
            return

        def _worker() -> None:
            try:
                cb()
            except Exception:
                logger.debug("Tray callback raised", exc_info=True)

        threading.Thread(target=_worker, name="agy-tray-action", daemon=True).start()

    def _build_menu_items(self) -> list[tuple[int | None, str]]:
        hf_state = None
        if self.callbacks.get_hands_free is not None:
            try:
                hf_state = bool(self.callbacks.get_hands_free())
            except Exception:
                hf_state = None
        mcp_state = self._mcp_enabled
        if self.callbacks.get_mcp_enabled is not None:
            try:
                mcp_state = self.callbacks.get_mcp_enabled()
            except Exception:
                pass

        hf_label = (
            f"Toggle Hands-Free ({'ON' if hf_state else 'OFF'})"
            if hf_state is not None
            else "Toggle Hands-Free"
        )
        mcp_suffix = "ON" if mcp_state is True else ("OFF" if mcp_state is False else "ON/OFF")
        mcp_label = f"Toggle windows-mcp ({mcp_suffix})"

        return [
            (MENU_OPEN_APP, "Open AGY Voice Pilot"),
            (MENU_TOGGLE_CALL, "Toggle Call Mode"),
            (MENU_TOGGLE_HANDS_FREE, hf_label),
            (MENU_TOGGLE_MCP, mcp_label),
            (None, ""),
            (MENU_EMERGENCY_STOP, "Emergency Stop (F12)"),
            (None, ""),
            (MENU_QUIT, "Quit & Free VRAM"),
        ]

    def _show_context_menu(self, hwnd: int, user32: ctypes.WinDLL) -> None:
        menu = user32.CreatePopupMenu()
        if not menu:
            return
        try:
            for cmd_id, label in self._build_menu_items():
                if cmd_id is None:
                    user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
                else:
                    user32.AppendMenuW(menu, MF_STRING, cmd_id, label)

            pt = _POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(hwnd)
            selected = int(
                user32.TrackPopupMenu(
                    menu,
                    TPM_LEFTALIGN | TPM_BOTTOMALIGN | TPM_RIGHTBUTTON | TPM_RETURNCMD,
                    pt.x,
                    pt.y,
                    0,
                    hwnd,
                    None,
                )
            )
            user32.PostMessageW(hwnd, WM_NULL, 0, 0)
            if selected:
                self.handle_menu_command(selected)
        finally:
            user32.DestroyMenu(menu)

    def _run_message_loop(self) -> None:
        user32, shell32, kernel32 = _configure_win32_apis()
        hinstance = kernel32.GetModuleHandleW(None)
        hwnd = 0
        hicon = 0
        owns_icon = False
        registered = False

        def _wndproc(h: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == WM_TRAYICON:
                event = lparam & 0xFFFF
                if event == WM_LBUTTONDBLCLK:
                    self.handle_double_click()
                    return 0
                if event in {WM_RBUTTONUP, WM_CONTEXTMENU}:
                    self._show_context_menu(h, user32)
                    return 0
            elif msg == WM_CLOSE:
                user32.DestroyWindow(h)
                return 0
            elif msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return int(user32.DefWindowProcW(h, msg, wparam, lparam))

        wndproc_cb = WNDPROC(_wndproc)
        self._wndproc_ref = wndproc_cb

        try:
            wc = _WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
            wc.lpfnWndProc = wndproc_cb
            wc.hInstance = hinstance
            wc.lpszClassName = self._class_name

            atom = user32.RegisterClassExW(ctypes.byref(wc))
            if not atom:
                logger.debug("RegisterClassExW failed for system tray")
                self._ready_event.set()
                return
            registered = True

            hwnd = int(
                user32.CreateWindowExW(
                    0,
                    self._class_name,
                    "AGY Voice Pilot Tray",
                    0,
                    0,
                    0,
                    0,
                    0,
                    None,
                    None,
                    hinstance,
                    None,
                )
                or 0
            )
            if not hwnd:
                logger.debug("CreateWindowExW failed for system tray")
                self._ready_event.set()
                return

            if self.icon_path.is_file():
                hicon = int(
                    user32.LoadImageW(
                        None,
                        str(self.icon_path),
                        IMAGE_ICON,
                        0,
                        0,
                        LR_LOADFROMFILE | LR_DEFAULTSIZE,
                    )
                    or 0
                )
                owns_icon = bool(hicon)
            if not hicon:
                hicon = int(
                    user32.LoadIconW(None, ctypes.cast(IDI_APPLICATION, wintypes.LPCWSTR)) or 0
                )

            nid = _NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
            nid.hWnd = hwnd
            nid.uID = 1
            nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
            nid.uCallbackMessage = WM_TRAYICON
            nid.hIcon = hicon
            nid.szTip = self.tooltip

            if not shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)):
                logger.debug("Shell_NotifyIconW(NIM_ADD) failed")
                user32.DestroyWindow(hwnd)
                self._ready_event.set()
                return

            with self._lock:
                self._hwnd = hwnd
                self._hicon = hicon
                self._owns_icon = owns_icon
                self._running = True
            self._ready_event.set()

            msg = _MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception as exc:
            logger.debug("System tray message loop exited with error: %s", exc)
            self._ready_event.set()
        finally:
            with self._lock:
                self._running = False
                self._hwnd = None
            if hwnd:
                try:
                    nid_del = _NOTIFYICONDATAW()
                    nid_del.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
                    nid_del.hWnd = hwnd
                    nid_del.uID = 1
                    shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid_del))
                except Exception:
                    pass
            if owns_icon and hicon:
                try:
                    user32.DestroyIcon(hicon)
                except Exception:
                    pass
            if registered:
                try:
                    user32.UnregisterClassW(self._class_name, hinstance)
                except Exception:
                    pass
