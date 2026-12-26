"""Windows single-instance named mutex guard using Win32 kernel32 CreateMutexW."""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Callable
from typing import Any

ERROR_ALREADY_EXISTS = 183


class SingleInstanceGuard:
    """Prevents multiple concurrent instances from registering duplicate hooks and HUDs."""

    def __init__(
        self,
        name: str = r"Local\AgyVoicePilotSingleInstance",
        create_mutex_fn: Callable[[Any, bool, str], Any] | None = None,
        get_last_error_fn: Callable[[], int] | None = None,
        close_handle_fn: Callable[[Any], Any] | None = None,
    ) -> None:
        self.name = name
        self._handle: Any = None
        self._custom_hooks = any(
            fn is not None for fn in (create_mutex_fn, get_last_error_fn, close_handle_fn)
        )

        if create_mutex_fn is not None:
            self._create_mutex_fn = create_mutex_fn
            self._get_last_error_fn = get_last_error_fn or (lambda: 0)
            self._close_handle_fn = close_handle_fn or (lambda _h: True)
        elif sys.platform == "win32":
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
            kernel32.CreateMutexW.restype = ctypes.c_void_p
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle.restype = wintypes.BOOL

            self._create_mutex_fn = kernel32.CreateMutexW
            self._get_last_error_fn = ctypes.get_last_error
            self._close_handle_fn = kernel32.CloseHandle
        else:
            self._create_mutex_fn = None
            self._get_last_error_fn = None
            self._close_handle_fn = None

    @property
    def acquired(self) -> bool:
        return self._handle is not None

    def acquire(self) -> bool:
        """Acquire the named mutex; return False if another instance already holds it."""
        if self._handle is not None:
            return True
        if self._create_mutex_fn is None:
            return True

        handle = self._create_mutex_fn(None, False, self.name)
        if not handle:
            return False

        last_err = int(self._get_last_error_fn()) if self._get_last_error_fn is not None else 0
        if last_err == ERROR_ALREADY_EXISTS:
            if self._close_handle_fn is not None:
                try:
                    self._close_handle_fn(handle)
                except Exception:
                    pass
            self._handle = None
            return False

        self._handle = handle
        return True

    def release(self) -> None:
        """Release the acquired mutex handle cleanly."""
        handle = self._handle
        self._handle = None
        if handle is not None and self._close_handle_fn is not None:
            try:
                self._close_handle_fn(handle)
            except Exception:
                pass

    def __enter__(self) -> SingleInstanceGuard:
        self.acquire()
        return self

    def __exit__(self, *args: Any) -> None:
        del args
        self.release()
