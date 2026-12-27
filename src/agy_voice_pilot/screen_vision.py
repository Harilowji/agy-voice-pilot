"""Zero-dependency Windows screen capture, downscaling, PNG encoding, and capture store."""

from __future__ import annotations

import base64
import ctypes
import logging
import os
import re
import struct
import sys
import time
import uuid
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import numpy as np

from .dispatcher import WindowInfo, _enum_visible_windows, get_foreground_window_info

logger = logging.getLogger(__name__)

CaptureMode = Literal["active_window", "primary_monitor", "all_monitors"]
MAX_UPLOAD_IMAGE_BYTES = 8 * 1024 * 1024  # 8 MB
CAPTURE_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{6,64}$")

_MIME_TO_EXT: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}


@dataclass(frozen=True)
class CapturedImage:
    capture_id: str
    path: Path
    width: int
    height: int
    mime: str
    image_bytes: bytes
    mode: str
    window_title: str = ""


def detect_vision_image_mime(data: bytes) -> str | None:
    """Validate PNG, JPEG, WebP, or GIF magic bytes without third-party dependencies."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    return None


def encode_image_data_url(image_bytes: bytes, mime: str = "image/png") -> str:
    """Encode image bytes as a base64 data URL for OpenAI-compatible multimodal payloads."""
    b64 = base64.b64encode(image_bytes).decode("ascii")
    return f"data:{mime};base64,{b64}"


def downscale_rgba(rgba: np.ndarray, max_edge: int = 1280) -> np.ndarray:
    """Downscale an (H, W, 4) uint8 RGBA image so max(H, W) <= max_edge using pure numpy."""
    arr = np.asarray(rgba, dtype=np.uint8)
    if arr.ndim != 3 or arr.shape[2] != 4:
        raise ValueError(f"Expected (H, W, 4) uint8 RGBA array, got shape={arr.shape}")
    h, w, _ = arr.shape
    limit = max(64, int(max_edge))
    longest = max(h, w)
    if longest <= limit:
        return arr

    scale = float(limit) / float(longest)
    new_h = max(1, int(round(h * scale)))
    new_w = max(1, int(round(w * scale)))
    y_idx = np.linspace(0, h - 1, new_h).astype(np.intp)
    x_idx = np.linspace(0, w - 1, new_w).astype(np.intp)
    return arr[np.ix_(y_idx, x_idx)]


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def encode_rgba_to_png(rgba: np.ndarray) -> bytes:
    """Encode an (H, W, 4) uint8 RGBA array into valid PNG bytes using stdlib zlib/struct."""
    arr = np.ascontiguousarray(rgba, dtype=np.uint8)
    if arr.ndim != 3 or arr.shape[2] != 4:
        raise ValueError(f"Expected (H, W, 4) RGBA array, got {arr.shape}")
    height, width, _ = arr.shape
    # Prepend filter byte 0 to each scanline using vectorized numpy array
    flat_rows = arr.reshape(height, width * 4)
    prefixed = np.empty((height, width * 4 + 1), dtype=np.uint8)
    prefixed[:, 0] = 0
    prefixed[:, 1:] = flat_rows
    idat = zlib.compress(prefixed.tobytes(), level=6)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def _is_pilot_window(win: WindowInfo) -> bool:
    if win.pid == os.getpid():
        return True
    title_lower = (win.title or "").lower()
    if "antigravity voice chatbot" in title_lower:
        return True
    ui_stems = {"msedge", "chrome", "firefox", "brave", "opera", "chromium", "python", "pythonw"}
    if win.process_stem in ui_stems and "agy-voice-pilot" in title_lower:
        return True
    return False


# ---- Win32 GDI BitBlt screen capture (executed only on Windows) ----

if sys.platform == "win32":
    from ctypes import wintypes

    class _RECT(ctypes.Structure):
        _fields_ = [
            ("left", wintypes.LONG),
            ("top", wintypes.LONG),
            ("right", wintypes.LONG),
            ("bottom", wintypes.LONG),
        ]

    class _BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    class _BITMAPINFO(ctypes.Structure):
        _fields_ = [
            ("bmiHeader", _BITMAPINFOHEADER),
            ("bmiColors", wintypes.DWORD * 3),
        ]

    _user32 = ctypes.windll.user32
    _gdi32 = ctypes.windll.gdi32
    _SRCCOPY = 0x00CC0020
    _DIB_RGB_COLORS = 0
    _SM_CXSCREEN = 0
    _SM_CYSCREEN = 1
    _SM_XVIRTUALSCREEN = 76
    _SM_YVIRTUALSCREEN = 77
    _SM_CXVIRTUALSCREEN = 78
    _SM_CYVIRTUALSCREEN = 79


def _win32_get_window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    if sys.platform != "win32" or hwnd <= 0:
        return None
    rect = _RECT()
    if not _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    w = int(rect.right - rect.left)
    h = int(rect.bottom - rect.top)
    if w < 32 or h < 32:
        return None
    return int(rect.left), int(rect.top), w, h


def _win32_primary_rect() -> tuple[int, int, int, int]:
    if sys.platform != "win32":
        return 0, 0, 1280, 720
    w = max(64, int(_user32.GetSystemMetrics(_SM_CXSCREEN)))
    h = max(64, int(_user32.GetSystemMetrics(_SM_CYSCREEN)))
    return 0, 0, w, h


def _win32_virtual_rect() -> tuple[int, int, int, int]:
    if sys.platform != "win32":
        return 0, 0, 1280, 720
    x = int(_user32.GetSystemMetrics(_SM_XVIRTUALSCREEN))
    y = int(_user32.GetSystemMetrics(_SM_YVIRTUALSCREEN))
    w = max(64, int(_user32.GetSystemMetrics(_SM_CXVIRTUALSCREEN)))
    h = max(64, int(_user32.GetSystemMetrics(_SM_CYVIRTUALSCREEN)))
    return x, y, w, h


def win32_capture_rect_rgba(left: int, top: int, width: int, height: int) -> np.ndarray:
    """Capture a screen rectangle directly via Win32 GDI BitBlt -> (H, W, 4) uint8 RGBA."""
    if sys.platform != "win32":
        raise RuntimeError("Win32 screen capture requires Windows")

    w = max(1, int(width))
    h = max(1, int(height))

    hdc_screen = _user32.GetDC(0)
    if not hdc_screen:
        raise RuntimeError("GetDC(0) failed")

    hdc_mem = None
    hbm = None
    old_obj = None
    try:
        hdc_mem = _gdi32.CreateCompatibleDC(hdc_screen)
        if not hdc_mem:
            raise RuntimeError("CreateCompatibleDC failed")
        hbm = _gdi32.CreateCompatibleBitmap(hdc_screen, w, h)
        if not hbm:
            raise RuntimeError("CreateCompatibleBitmap failed")
        old_obj = _gdi32.SelectObject(hdc_mem, hbm)
        if not _gdi32.BitBlt(hdc_mem, 0, 0, w, h, hdc_screen, int(left), int(top), _SRCCOPY):
            raise RuntimeError("BitBlt failed")

        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h  # top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0

        buf = ctypes.create_string_buffer(w * h * 4)
        lines = _gdi32.GetDIBits(hdc_mem, hbm, 0, h, buf, ctypes.byref(bmi), _DIB_RGB_COLORS)
        if lines == 0:
            raise RuntimeError("GetDIBits failed")

        bgra = np.frombuffer(buf.raw, dtype=np.uint8).reshape((h, w, 4))
        rgba = np.empty_like(bgra)
        rgba[:, :, 0] = bgra[:, :, 2]  # R
        rgba[:, :, 1] = bgra[:, :, 1]  # G
        rgba[:, :, 2] = bgra[:, :, 0]  # B
        rgba[:, :, 3] = 255
        return rgba
    finally:
        if old_obj and hdc_mem:
            _gdi32.SelectObject(hdc_mem, old_obj)
        if hbm:
            _gdi32.DeleteObject(hbm)
        if hdc_mem:
            _gdi32.DeleteDC(hdc_mem)
        _user32.ReleaseDC(0, hdc_screen)


def cleanup_old_captures(
    captures_dir: Path,
    max_age_hours: float = 24.0,
    now_ts: float | None = None,
) -> int:
    """Remove temporary captures older than `max_age_hours` from `captures_dir`."""
    if not captures_dir.is_dir():
        return 0
    cutoff = (time.time() if now_ts is None else float(now_ts)) - max(
        0.0, float(max_age_hours)
    ) * 3600.0
    removed = 0
    try:
        for entry in captures_dir.iterdir():
            if not entry.is_file():
                continue
            try:
                if entry.stat().st_mtime < cutoff:
                    entry.unlink()
                    removed += 1
            except OSError:
                continue
    except OSError:
        pass
    return removed


def resolve_capture_target(
    mode: CaptureMode = "active_window",
    enum_windows_fn: Callable[[], list[WindowInfo]] | None = None,
    get_window_fn: Callable[[], WindowInfo] | None = None,
    get_window_rect_fn: Callable[[int], tuple[int, int, int, int] | None] | None = None,
) -> tuple[tuple[int, int, int, int], str]:
    """Determine (left, top, width, height) and label while excluding agy-voice-pilot itself."""
    if mode == "all_monitors":
        return _win32_virtual_rect(), "All Monitors"
    if mode == "primary_monitor":
        return _win32_primary_rect(), "Primary Monitor"

    fg_getter = get_window_fn or get_foreground_window_info
    rect_getter = get_window_rect_fn or _win32_get_window_rect
    enumerator = enum_windows_fn or _enum_visible_windows

    try:
        fg = fg_getter()
        if fg and fg.hwnd > 0 and not _is_pilot_window(fg):
            rect = rect_getter(fg.hwnd)
            if rect is not None:
                return rect, fg.title or fg.process_name
    except Exception:
        pass

    # Fallback: pick first visible non-pilot top-level window
    try:
        for win in enumerator():
            if win.hwnd > 0 and not _is_pilot_window(win):
                rect = rect_getter(win.hwnd)
                if rect is not None:
                    return rect, win.title or win.process_name
    except Exception:
        pass

    return _win32_primary_rect(), "Primary Monitor"


def capture_screen_png(
    captures_dir: Path,
    mode: CaptureMode = "active_window",
    max_edge: int = 1280,
    capture_rgba_fn: Callable[[int, int, int, int], np.ndarray] | None = None,
    enum_windows_fn: Callable[[], list[WindowInfo]] | None = None,
    get_window_fn: Callable[[], WindowInfo] | None = None,
    get_window_rect_fn: Callable[[int], tuple[int, int, int, int] | None] | None = None,
    max_age_hours: float = 24.0,
) -> CapturedImage:
    """Capture screen/window, downscale to max_edge, encode PNG, and persist under captures_dir."""
    rect, win_title = resolve_capture_target(
        mode=mode,
        enum_windows_fn=enum_windows_fn,
        get_window_fn=get_window_fn,
        get_window_rect_fn=get_window_rect_fn,
    )
    left, top, width, height = rect
    grabber = capture_rgba_fn or win32_capture_rect_rgba
    rgba = grabber(left, top, width, height)
    scaled = downscale_rgba(rgba, max_edge=max_edge)
    out_h, out_w, _ = scaled.shape
    png_bytes = encode_rgba_to_png(scaled)

    captures_dir.mkdir(parents=True, exist_ok=True)
    cleanup_old_captures(captures_dir, max_age_hours=max_age_hours)

    stamp = time.strftime("%Y%m%d_%H%M%S")
    capture_id = f"cap_{stamp}_{uuid.uuid4().hex[:8]}"
    out_path = captures_dir / f"{capture_id}.png"
    tmp_path = out_path.with_name(f"{out_path.name}.tmp.{os.getpid()}")
    tmp_path.write_bytes(png_bytes)
    os.replace(tmp_path, out_path)

    return CapturedImage(
        capture_id=capture_id,
        path=out_path,
        width=out_w,
        height=out_h,
        mime="image/png",
        image_bytes=png_bytes,
        mode=mode,
        window_title=win_title,
    )


def save_uploaded_vision_image(
    captures_dir: Path,
    raw_bytes: bytes,
    max_age_hours: float = 24.0,
) -> CapturedImage:
    """Validate (<= 8 MB + magic bytes) and atomically store an uploaded/pasted screenshot."""
    if not raw_bytes:
        raise ValueError("Uploaded image is empty")
    if len(raw_bytes) > MAX_UPLOAD_IMAGE_BYTES:
        raise ValueError(f"Uploaded image exceeds 8 MB limit ({len(raw_bytes)} bytes)")
    mime = detect_vision_image_mime(raw_bytes)
    if mime is None:
        raise ValueError("Unsupported image format (expected PNG, JPEG, WebP, or GIF)")

    ext = _MIME_TO_EXT[mime]
    captures_dir.mkdir(parents=True, exist_ok=True)
    cleanup_old_captures(captures_dir, max_age_hours=max_age_hours)

    stamp = time.strftime("%Y%m%d_%H%M%S")
    capture_id = f"upl_{stamp}_{uuid.uuid4().hex[:8]}"
    out_path = captures_dir / f"{capture_id}{ext}"
    tmp_path = out_path.with_name(f"{out_path.name}.tmp.{os.getpid()}")
    tmp_path.write_bytes(raw_bytes)
    os.replace(tmp_path, out_path)

    width = 0
    height = 0
    if mime == "image/png" and len(raw_bytes) >= 24:
        width, height = struct.unpack(">II", raw_bytes[16:24])

    return CapturedImage(
        capture_id=capture_id,
        path=out_path,
        width=int(width),
        height=int(height),
        mime=mime,
        image_bytes=raw_bytes,
        mode="upload",
        window_title="Uploaded Image",
    )


def find_vision_capture_file(captures_dir: Path, capture_id: str) -> Path | None:
    """Safely resolve a capture file strictly inside `captures_dir` (rejects path traversal)."""
    clean_id = (capture_id or "").strip()
    if not CAPTURE_ID_RE.match(clean_id):
        raise ValueError(f"Invalid capture_id: {capture_id!r}")
    root = captures_dir.resolve()
    if not root.is_dir():
        return None
    for ext in (".png", ".jpg", ".webp", ".gif"):
        candidate = (root / f"{clean_id}{ext}").resolve()
        try:
            candidate.relative_to(root)
        except ValueError as exc:
            raise ValueError("Capture path escapes captures directory") from exc
        if candidate.is_file():
            return candidate
    return None
