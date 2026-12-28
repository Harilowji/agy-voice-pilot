"""v0.4.0 Desktop Commander: voice App/Game Launcher, Window & Dual-Monitor Manager, Media & Deep-Links."""

from __future__ import annotations

import ctypes
import difflib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import psutil

from .config import DesktopCommanderConfig, PostProcessConfig
from .dispatcher import (
    WindowInfo,
    _enum_visible_windows,
    focus_target_window,
    get_foreground_window_info,
)

logger = logging.getLogger(__name__)

DesktopActionType = Literal[
    "launch_app",
    "focus_window",
    "window_layout",
    "media_control",
    "close_window",
    "lock_screen",
]
RouteKind = Literal[
    "fast_path",
    "gui_handoff",
    "confirm_required",
    "vision_chat",
    "save_memory",
    "chat",
]

ALLOWED_ACTIONS: frozenset[str] = frozenset(
    {"launch_app", "focus_window", "window_layout", "media_control", "close_window", "lock_screen"}
)
DESTRUCTIVE_ACTIONS: frozenset[str] = frozenset({"close_window", "lock_screen"})
ALLOWED_LAYOUT_TARGETS: frozenset[str] = frozenset(
    {"maximize", "minimize", "snap_left", "snap_right", "move_other_monitor"}
)
ALLOWED_MEDIA_TARGETS: frozenset[str] = frozenset(
    {"volume_up", "volume_down", "volume_mute", "play_pause", "next_track", "prev_track"}
)

# Protected host/OS processes that close_window MUST NEVER close accidentally
_PROTECTED_CLOSE_STEMS: frozenset[str] = frozenset(
    {
        "antigravity",
        "code",
        "windowsterminal",
        "pwsh",
        "powershell",
        "cmd",
        "explorer",
        "dwm",
        "csrss",
        "winlogon",
        "shellexperiencehost",
        "startmenuexperiencehost",
        "searchhost",
        "taskmgr",
        "python",
        "pythonw",
    }
)

# Win32 constants
_SW_MAXIMIZE = 3
_SW_MINIMIZE = 6
_SW_RESTORE = 9
_WM_CLOSE = 0x0010
_MONITOR_DEFAULTTONEAREST = 2
_INPUT_KEYBOARD = 1
_KEYEVENTF_KEYUP = 0x0002

_MEDIA_VK_MAP: dict[str, int] = {
    "volume_mute": 0xAD,
    "volume_down": 0xAE,
    "volume_up": 0xAF,
    "next_track": 0xB0,
    "prev_track": 0xB1,
    "play_pause": 0xB3,
}

_STRIP_PUNCT_RE = re.compile(r"[^\w\sÀ-ỹ:/.\-]", re.UNICODE)
_THINK_BLOCK_RE = re.compile(r"<think>[\s\S]*?</think>", re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)

_LEADING_FILLERS: tuple[str, ...] = (
    "làm ơn ",
    "hãy ",
    "giúp tôi ",
    "giúp mình ",
    "giúp tui ",
    "giùm tôi ",
    "giùm mình ",
    "giùm tui ",
    "cho tôi ",
    "cho mình ",
    "cho tui ",
    "please ",
    "hey ",
)

_TRAILING_FILLERS: tuple[str, ...] = (
    " giúp tôi",
    " giúp mình",
    " giúp tui",
    " giùm tôi",
    " giùm mình",
    " giùm tui",
    " cho tôi",
    " cho mình",
    " cho tui",
    " đi ạ",
    " đi nha",
    " đi nhé",
    " đi",
    " nhé",
    " nha",
    " với",
    " ngay",
    " please",
    " now",
)

_COMPOUND_MARKERS: tuple[str, ...] = (
    " rồi ",
    " sau đó ",
    " xong rồi ",
    " và tắt ",
    " và bật ",
    " và mở ",
    " và chuyển ",
    " và giảm ",
    " và tăng ",
    " and then ",
    " then ",
    " and snap ",
    " and move ",
    " and mute ",
    " and maximize ",
    " and minimize ",
    " and open ",
    " and close ",
    " and lock ",
    " and switch ",
    " and focus ",
    " and volume ",
)

_CODING_HINTS: tuple[str, ...] = (
    ".py",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
    ".json",
    ".md",
    ".ps1",
    ".yaml",
    ".yml",
    ".toml",
    ".html",
    ".css",
    ".sql",
    "hàm ",
    "function ",
    "class ",
    "refactor",
    "pytest",
    "ruff",
    "pull request",
    "git diff",
    "git commit",
    "git status",
    "git push",
    "bug ",
    "debug ",
    "file ",
    "module ",
    "endpoint",
    "webhook",
    " api",
    "api ",
    "sdk",
    "oauth",
    "traceback",
    "stack trace",
    "unit test",
    "devtools",
    "viết script",
    "viết code",
    "viết hàm",
    "tạo script",
    "tạo hàm",
    "tạo class",
    "sửa lỗi",
    "sửa bug",
    "sửa hàm",
    "sửa file",
    "mở file",
    "đọc file",
    "xem file",
    "đóng pr",
    "mở pr",
    "đóng issue",
    "mở issue",
    "mở rộng",
    "close pr",
    "open pr",
    "close issue",
    "open issue",
    "write script",
    "write a script",
    "write code",
    "powershell",
    "viết dòng",
    "đừng mở",
    "đừng chạy",
    "don't open",
    "don t open",
    "do not open",
    "403",
    "404",
    "500",
)

_ANALYTICAL_HINTS: tuple[str, ...] = (
    "tại sao",
    "vì sao",
    "như thế nào",
    "là gì",
    "giải thích",
    "so sánh",
    "tìm hiểu",
    "wiki",
    "documentation",
    "tutorial",
    "why does",
    "how does",
    "explain ",
    "what is ",
    "compare ",
)

_VISION_TRIGGER_PHRASES: tuple[str, ...] = (
    "nhìn màn hình",
    "nhìn vào màn hình",
    "nhìn trên màn hình",
    "xem màn hình",
    "xem trên màn hình",
    "chụp màn hình và",
    "chụp màn hình xem",
    "chụp màn hình giúp",
    "chụp màn hình rồi",
    "chụp màn hình đi",
    "đọc lỗi trên màn hình",
    "lỗi gì trên màn hình",
    "đang hiện trên màn hình",
    "trên màn hình đang hiện",
    "trên màn hình có lỗi",
    "trên màn hình bị lỗi",
    "giải thích màn hình",
    "look at my screen",
    "look at the screen",
    "what is on my screen",
    "whats on my screen",
    "what's on my screen",
    "check my screen",
    "analyze my screen",
    "analyze the screen",
    "see my screen",
    "take a screenshot and",
    "screenshot and explain",
    "error on screen",
    "error on my screen",
    "explain the error on screen",
    "explain this error on screen",
    "read the error on my screen",
)

_VISION_CODING_EXCLUSIONS: tuple[str, ...] = (
    "trong code",
    "bằng python",
    "bằng playwright",
    "bằng powershell",
    "in python",
    "using python",
    "how to take a screenshot",
    "how do i take a screenshot",
    "viết hàm",
    "viết code",
    "viết script",
    "tạo hàm",
    "write a script",
    "write script",
    "write code",
    "capture_screen_png",
    "bitblt",
)

_MEMORY_PREFIX_RE = re.compile(
    r"^(?:hãy\s+|làm ơn\s+)?(?:nhớ giúp tôi là|nhớ giúp mình là|nhớ giùm tui là|nhớ giùm tôi là|"
    r"nhớ giúp tôi|nhớ giúp mình|nhớ giùm tui|ghi nhớ giúp tôi|ghi nhớ là|ghi nhớ|"
    r"lưu vào bộ nhớ|lưu bộ nhớ|nhớ rằng|nhớ là|"
    r"remember that|please remember that|please remember|remember to note that|remember)\s*:?\s*(.+)$",
    re.IGNORECASE,
)

_LOCK_SCREEN_PHRASES: frozenset[str] = frozenset(
    {
        "khóa màn hình",
        "khoá màn hình",
        "khóa máy",
        "khoá máy",
        "lock screen",
        "lock computer",
        "lock pc",
    }
)

_DESTRUCTIVE_CONFIRM_PHRASES: tuple[str, ...] = (
    "đóng tất cả cửa sổ",
    "đóng hết cửa sổ",
    "tắt hết app",
    "tắt tất cả ứng dụng",
    "close all windows",
    "close every window",
    "xóa lịch sử trình duyệt",
    "clear browser history",
    "khởi động lại máy",
    "restart computer",
    "tắt máy tính",
    "shutdown computer",
)

_EXTERNAL_SEND_RE = re.compile(
    r"(?:(?<!tin\s)\bnhắn\b|\bgửi\s+tin\b|\bđăng\s+(?:bài|lên)\b|\bbình\s+luận\b|"
    r"\btrả\s+lời\s+tin\b|\bsend\s+(?:a\s+)?message\b|\bpost\s+(?:a\s+)?message\b|"
    r"\bpost\s+to\b|\breply\s+to\s+message\b)",
    re.IGNORECASE,
)

_DESKTOP_CUES: tuple[str, ...] = (
    "mở ",
    "bật ",
    "tắt ",
    "âm lượng",
    "volume",
    "nhạc",
    "music",
    "màn phụ",
    "màn hình",
    "monitor",
    "chia trái",
    "chia phải",
    "snap ",
    "phóng to",
    "thu nhỏ",
    "maximize",
    "minimize",
    "chuyển sang",
    "chuyển qua",
    "switch to",
    "focus ",
    "đóng cửa sổ",
    "close window",
    "qua bài",
    "bài trước",
    "next track",
    "prev track",
    "mute",
    "pause",
    "open ",
    "launch ",
    "discord",
    "youtube",
    "valorant",
    "spotify",
    "chrome",
)

_LAYOUT_PHRASES: dict[str, str] = {
    "phóng to": "maximize",
    "phóng to cửa sổ": "maximize",
    "toàn màn hình": "maximize",
    "full màn hình": "maximize",
    "maximize": "maximize",
    "maximize window": "maximize",
    "thu nhỏ": "minimize",
    "thu nhỏ cửa sổ": "minimize",
    "ẩn cửa sổ": "minimize",
    "minimize": "minimize",
    "minimize window": "minimize",
    "chia trái": "snap_left",
    "gắn trái": "snap_left",
    "đẩy sang trái": "snap_left",
    "đẩy qua trái": "snap_left",
    "chia màn hình trái": "snap_left",
    "snap left": "snap_left",
    "tile left": "snap_left",
    "left half": "snap_left",
    "chia phải": "snap_right",
    "gắn phải": "snap_right",
    "đẩy sang phải": "snap_right",
    "đẩy qua phải": "snap_right",
    "chia màn hình phải": "snap_right",
    "snap right": "snap_right",
    "tile right": "snap_right",
    "right half": "snap_right",
    "đẩy sang màn phụ": "move_other_monitor",
    "đẩy qua màn phụ": "move_other_monitor",
    "chuyển sang màn phụ": "move_other_monitor",
    "chuyển qua màn phụ": "move_other_monitor",
    "sang màn phụ": "move_other_monitor",
    "qua màn phụ": "move_other_monitor",
    "đẩy sang màn hình phụ": "move_other_monitor",
    "chuyển màn hình": "move_other_monitor",
    "đổi màn hình": "move_other_monitor",
    "move to other monitor": "move_other_monitor",
    "move to next monitor": "move_other_monitor",
    "move other monitor": "move_other_monitor",
    "other monitor": "move_other_monitor",
    "next monitor": "move_other_monitor",
    "switch monitor": "move_other_monitor",
}

_MEDIA_PHRASES: dict[str, str] = {
    "tăng âm lượng": "volume_up",
    "tăng volume": "volume_up",
    "to tiếng lên": "volume_up",
    "mở to tiếng": "volume_up",
    "volume up": "volume_up",
    "louder": "volume_up",
    "turn up volume": "volume_up",
    "increase volume": "volume_up",
    "giảm âm lượng": "volume_down",
    "giảm volume": "volume_down",
    "nhỏ tiếng lại": "volume_down",
    "giảm tiếng": "volume_down",
    "volume down": "volume_down",
    "quieter": "volume_down",
    "turn down volume": "volume_down",
    "decrease volume": "volume_down",
    "tắt tiếng": "volume_mute",
    "tắt âm": "volume_mute",
    "tắt âm lượng": "volume_mute",
    "tắt tiếng nhạc": "volume_mute",
    "bật lại tiếng": "volume_mute",
    "mute": "volume_mute",
    "mute volume": "volume_mute",
    "mute audio": "volume_mute",
    "unmute": "volume_mute",
    "tạm dừng nhạc": "play_pause",
    "dừng nhạc": "play_pause",
    "phát nhạc": "play_pause",
    "tiếp tục nhạc": "play_pause",
    "bật nhạc": "play_pause",
    "play music": "play_pause",
    "pause music": "play_pause",
    "play pause": "play_pause",
    "resume music": "play_pause",
    "qua bài": "next_track",
    "chuyển bài": "next_track",
    "bài tiếp": "next_track",
    "bài tiếp theo": "next_track",
    "next track": "next_track",
    "next song": "next_track",
    "skip song": "next_track",
    "skip track": "next_track",
    "bài trước": "prev_track",
    "lùi bài": "prev_track",
    "quay lại bài trước": "prev_track",
    "previous track": "prev_track",
    "previous song": "prev_track",
    "prev track": "prev_track",
}

_CLOSE_PHRASES: frozenset[str] = frozenset(
    {
        "đóng cửa sổ này",
        "đóng cửa sổ",
        "tắt cửa sổ này",
        "close window",
        "close this window",
        "close active window",
    }
)

_FOCUS_PREFIX_RE = re.compile(
    r"^(?:chuyển sang|chuyển qua|focus|switch to|activate)\s+(?:cửa sổ\s+|app\s+|ứng dụng\s+)?(.+)$",
    re.IGNORECASE,
)

_LAUNCH_PREFIX_RE = re.compile(
    r"^(?:mở|bật|khởi động|open|launch|start)\s+"
    r"(?:(?:giùm|giúp|cho)\s+(?:tui|tôi|mình)\s+)?"
    r"(?:app\s+|ứng dụng\s+|game\s+|trang\s+|web\s+|kênh\s+|channel\s+)?(.+)$",
    re.IGNORECASE,
)

_SKIP_LNK_WORDS: tuple[str, ...] = (
    "uninstall",
    "readme",
    "manual",
    "license",
    "website",
    "help",
    "release notes",
    "documentation",
)

_COMMON_PATH_APPS: dict[str, str] = {
    "vscode": "code",
    "vs code": "code",
    "code": "code",
    "chrome": "chrome",
    "google chrome": "chrome",
    "edge": "msedge",
    "microsoft edge": "msedge",
    "firefox": "firefox",
    "terminal": "wt",
    "windows terminal": "wt",
    "powershell": "pwsh",
    "notepad": "notepad",
    "calculator": "calc",
    "explorer": "explorer",
    "spotify": "spotify",
    "discord": "discord",
    "steam": "steam",
    "vlc": "vlc",
}

_GUI_GESTURE_PHRASES: tuple[str, ...] = (
    "bấm vào",
    "nhấn vào",
    "click vào",
    "nhấp vào",
    "nhấp đúp",
    "kích đúp",
    "chuột phải",
    "chuột trái",
    "cuộn xuống",
    "cuộn lên",
    "lướt xuống",
    "lướt lên",
    "kéo thả",
    "di chuột",
    "đưa chuột",
    "rê chuột",
    "gõ chữ",
    "gõ vào",
    "nhập vào",
    "điền vào",
    "bấm nút",
    "nhấn nút",
    "bấm phím",
    "nhấn phím",
    "tổ hợp phím",
    "cử chỉ trên màn hình",
    "thao tác trên màn hình",
    "tương tác trên màn hình",
    "click on",
    "double click",
    "right click",
    "scroll down",
    "scroll up",
    "drag and drop",
    "move mouse",
    "move cursor",
    "hover over",
    "type into",
    "press key",
    "press enter",
    "press tab",
    "screen gesture",
    "on-screen gesture",
)

_GUI_DIRECT_NAV_PHRASES: tuple[str, ...] = (
    "vào discord",
    "vào chrome",
    "vào edge",
    "vào spotify",
    "vào youtube",
    "vào cài đặt",
    "vào windows settings",
    "vào settings",
    "trên discord",
    "trên chrome",
    "trên spotify",
    "trên trình duyệt",
    "trên màn hình",
    "trong discord",
    "trong chrome",
    "trong cài đặt",
    "open windows settings",
    "in windows settings",
    "in discord",
    "in chrome",
    "in spotify",
    "on screen",
)

_GUI_INTERACTION_VERBS: tuple[str, ...] = (
    "vào ",
    "mở kênh",
    "mở tab",
    "đọc tin",
    "đọc thông báo",
    "nhắn ",
    "gửi tin",
    "bấm ",
    "nhấn ",
    "click ",
    "chọn ",
    "gõ ",
    "tìm kiếm",
    "tìm bài",
    "bật nhạc",
    "phát nhạc",
    "bật night light",
    "tắt night light",
    "bật bluetooth",
    "tắt bluetooth",
    "bật wifi",
    "tắt wifi",
    "đổi giao diện",
    "chỉnh ",
    "cuộn ",
    "scroll ",
    "open channel",
    "read latest",
    "read message",
    "send message",
    "turn on ",
    "turn off ",
    "toggle ",
    "navigate ",
    "search for ",
    "play ",
)

_GUI_APP_OR_UI_NOUNS: tuple[str, ...] = (
    "discord",
    "chrome",
    "edge",
    "spotify",
    "youtube",
    "settings",
    "cài đặt",
    "windows",
    "night light",
    "bluetooth",
    "wifi",
    "wi-fi",
    "kênh",
    "channel",
    "tin nhắn",
    "message",
    "nhạc",
    "music",
    "tab",
    "trình duyệt",
    "browser",
    "màn hình",
    "screen",
    "cửa sổ",
    "window",
    "nút",
    "button",
    "menu",
    "desktop",
)

_MULTISTEP_LAUNCH_MARKERS: tuple[str, ...] = (
    " bật ",
    " mở ",
    " đọc ",
    " gửi ",
    " nhắn ",
    " tìm ",
    " bấm ",
    " click ",
    " chọn ",
    " gõ ",
    " vào ",
    " phát ",
    " play ",
    " read ",
    " send ",
    " search ",
    " open ",
    " click ",
    " turn on ",
    " turn off ",
)


@dataclass(frozen=True)
class MonitorRect:
    left: int
    top: int
    right: int
    bottom: int
    handle: int = 0

    @property
    def width(self) -> int:
        return max(1, self.right - self.left)

    @property
    def height(self) -> int:
        return max(1, self.bottom - self.top)


@dataclass(frozen=True)
class DesktopAction:
    action: DesktopActionType
    target: str = ""


@dataclass(frozen=True)
class DesktopCommandResult:
    handled: bool
    summary: str
    actions: list[DesktopAction] = field(default_factory=list)
    used_llm: bool = False
    cancelled: bool = False


@dataclass(frozen=True)
class DesktopRouteResult:
    route: RouteKind
    original_text: str
    fast_result: DesktopCommandResult | None = None
    handoff_prompt: str = ""
    desktop_context: dict[str, Any] | None = None
    confidence: float = 1.0
    actions: list[DesktopAction] = field(default_factory=list)
    reason: str = ""
    vision_mode: str = "active_window"
    memory_content: str = ""

    @property
    def tier(self) -> RouteKind:
        return self.route


RouteDecision = DesktopRouteResult


def detect_vision_request(text: str) -> tuple[bool, Literal["active_window", "primary_monitor"]]:
    """Recognize VI/EN screen inspection voice commands while excluding coding-about-screenshots."""
    raw_lower = text.strip().lower()
    if raw_lower.startswith("/"):
        raw_lower = raw_lower[1:].strip()
    norm = normalize_command_text(text)
    if not norm:
        return False, "active_window"
    if any(excl in norm or excl in raw_lower for excl in _VISION_CODING_EXCLUSIONS):
        return False, "active_window"
    matched = any(p in norm or p in raw_lower for p in _VISION_TRIGGER_PHRASES)
    if not matched:
        return False, "active_window"
    full_screen_cues = (
        "toàn màn hình",
        "cả màn hình",
        "full screen",
        "entire screen",
        "whole screen",
    )
    mode: Literal["active_window", "primary_monitor"] = (
        "primary_monitor" if any(c in norm for c in full_screen_cues) else "active_window"
    )
    return True, mode


def extract_memory_statement(text: str) -> str | None:
    """Extract a concise user memory statement from 'nhớ giúp tôi là...' / 'remember that...'."""
    raw = text.strip()
    if raw.startswith("/"):
        raw = raw[1:].strip()
    match = _MEMORY_PREFIX_RE.match(raw)
    if not match:
        return None
    content = match.group(1).strip().strip(".,;:")
    if len(content) < 4:
        return None
    return content


def normalize_command_text(text: str) -> str:
    """Normalize Vietnamese/English command text for matching."""
    raw = text.strip()
    if raw.startswith("/"):
        raw = raw[1:].strip()
    cleaned = _STRIP_PUNCT_RE.sub(" ", raw.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def _strip_fillers(normalized: str) -> str:
    out = normalized
    changed = True
    while changed and out:
        changed = False
        for prefix in _LEADING_FILLERS:
            if out.startswith(prefix):
                out = out[len(prefix) :].strip()
                changed = True
        for suffix in _TRAILING_FILLERS:
            if out.endswith(suffix):
                out = out[: -len(suffix)].strip()
                changed = True
    return out


def _normalize_alias_key(name: str) -> str:
    cleaned = re.sub(r"[^\w\sÀ-ỹ]", " ", name.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def scan_start_menu_shortcuts(roots: list[Path] | None = None) -> dict[str, Path]:
    """Scan Windows Start Menu Programs folders and map normalized app names -> .lnk paths."""
    if roots is None:
        roots = []
        if sys.platform == "win32":
            appdata = os.environ.get("APPDATA", "")
            programdata = os.environ.get("PROGRAMDATA", "")
            if appdata:
                roots.append(Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
            if programdata:
                roots.append(
                    Path(programdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
                )

    shortcuts: dict[str, Path] = {}
    for root in roots:
        if not root.is_dir():
            continue
        try:
            for lnk in root.rglob("*.lnk"):
                stem_lower = lnk.stem.lower()
                if any(skip in stem_lower for skip in _SKIP_LNK_WORDS):
                    continue
                key = _normalize_alias_key(lnk.stem)
                if key and key not in shortcuts:
                    shortcuts[key] = lnk
        except OSError:
            continue
    return shortcuts


def scan_desktop_shortcuts(roots: list[Path] | None = None) -> dict[str, Path]:
    """Scan Windows Desktop folders for .lnk shortcuts into a normalized fuzzy map."""
    if roots is None:
        roots = []
        if sys.platform == "win32":
            userprofile = os.environ.get("USERPROFILE", "")
            public_dir = os.environ.get("PUBLIC", "")
            if userprofile:
                roots.append(Path(userprofile) / "Desktop")
                roots.append(Path(userprofile) / "OneDrive" / "Desktop")
            if public_dir:
                roots.append(Path(public_dir) / "Desktop")

    shortcuts: dict[str, Path] = {}
    for root in roots:
        if not root.is_dir():
            continue
        try:
            for lnk in root.glob("*.lnk"):
                stem_lower = lnk.stem.lower()
                if any(skip in stem_lower for skip in _SKIP_LNK_WORDS):
                    continue
                key = _normalize_alias_key(lnk.stem)
                if key and key not in shortcuts:
                    shortcuts[key] = lnk
        except OSError:
            continue
    return shortcuts


def discover_path_binaries(
    which_fn: Callable[[str], str | None] | None = None,
) -> dict[str, str]:
    """Discover common desktop executables already available on PATH."""
    resolver = which_fn or shutil.which
    found: dict[str, str] = {}
    for alias, exe in _COMMON_PATH_APPS.items():
        hit = resolver(exe)
        if hit:
            found[_normalize_alias_key(alias)] = hit
    return found


def _is_voice_pilot_window(win: WindowInfo) -> bool:
    if win.pid == os.getpid():
        return True
    title_lower = (win.title or "").lower()
    if "antigravity voice chatbot" in title_lower:
        return True
    ui_stems = {"msedge", "chrome", "firefox", "brave", "opera", "chromium", "python", "pythonw"}
    if win.process_stem in ui_stems and "agy-voice-pilot" in title_lower:
        return True
    return False


def capture_desktop_context(
    enum_windows_fn: Callable[[], list[WindowInfo]] | None = None,
    get_window_fn: Callable[[], WindowInfo] | None = None,
    monitors_fn: Callable[[], list[MonitorRect]] | None = None,
    workspace_dir: Path | str | None = None,
    mcp_enabled: bool | None = None,
    max_windows: int = 15,
) -> dict[str, Any]:
    """Capture an enriched Live Desktop Context Snapshot excluding agy-voice-pilot itself."""
    enumerator = enum_windows_fn or _enum_visible_windows
    fg_getter = get_window_fn or get_foreground_window_info
    mon_getter = monitors_fn or win32_enumerate_monitors

    fg_dict: dict[str, Any] | None = None
    try:
        fg = fg_getter()
        if fg and (fg.title or fg.process_name) and not _is_voice_pilot_window(fg):
            fg_dict = {
                "process_name": fg.process_name,
                "process_stem": fg.process_stem,
                "title": fg.title,
                "pid": fg.pid,
            }
    except Exception:
        fg_dict = None

    visible: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    try:
        for win in enumerator():
            if _is_voice_pilot_window(win):
                continue
            title = (win.title or "").strip()
            stem = win.process_stem
            if not title and not stem:
                continue
            key = (stem, title)
            if key in seen:
                continue
            seen.add(key)
            visible.append(
                {
                    "process_name": win.process_name,
                    "process_stem": stem,
                    "title": title[:120],
                }
            )
            if len(visible) >= max_windows:
                break
    except Exception:
        pass

    monitor_summary: dict[str, Any] = {"count": 0, "primary_resolution": "", "work_areas": []}
    try:
        mons = mon_getter()
        if mons:
            primary = next((m for m in mons if m.left == 0 and m.top == 0), mons[0])
            monitor_summary = {
                "count": len(mons),
                "primary_resolution": f"{primary.width}x{primary.height}",
                "work_areas": [
                    {
                        "left": m.left,
                        "top": m.top,
                        "right": m.right,
                        "bottom": m.bottom,
                        "width": m.width,
                        "height": m.height,
                    }
                    for m in mons
                ],
            }
    except Exception:
        pass

    return {
        "foreground": fg_dict,
        "visible_windows": visible,
        "monitors": monitor_summary,
        "workspace_dir": str(workspace_dir) if workspace_dir else "",
        "mcp_enabled": mcp_enabled,
    }


def format_gui_handoff_prompt(
    user_request: str,
    context: dict[str, Any],
    game_blocklist: list[str] | None = None,
) -> str:
    """Wrap an autonomous GUI request with live desktop snapshot, monitor info, and windows-mcp directives."""
    fg = context.get("foreground")
    fg_line = (
        f"{fg.get('process_stem') or fg.get('process_name')} — {fg.get('title')}"
        if isinstance(fg, dict)
        else "None"
    )
    visible = context.get("visible_windows") or []
    win_lines = [
        f"- {w.get('process_stem') or w.get('process_name')}: {w.get('title')}"
        for w in visible[:15]
        if isinstance(w, dict)
    ]
    windows_block = "\n".join(win_lines) if win_lines else "- (no visible windows captured)"
    mons = context.get("monitors") or {}
    mon_count = int(mons.get("count", 0) or 0)
    mon_res = str(mons.get("primary_resolution") or "")
    mon_line = f"{mon_count} monitor(s), primary work area {mon_res}" if mon_count else "unknown"
    ws_line = str(context.get("workspace_dir") or "").strip() or "(default)"
    mcp_state = context.get("mcp_enabled")
    mcp_line = "ON" if mcp_state is True else "OFF" if mcp_state is False else "unknown"
    blocked_sample = ", ".join(
        (game_blocklist or ["VALORANT", "TslGame", "cs2", "RiotClientServices"])[:8]
    )

    return (
        "[AUTONOMOUS GUI AUTOMATION — windows-mcp]\n"
        f"Live Foreground Window: {fg_line}\n"
        f"Monitors: {mon_line} | Workspace: {ws_line} | windows-mcp: {mcp_line}\n"
        "Visible Desktop Windows:\n"
        f"{windows_block}\n\n"
        "Execution Directives:\n"
        "1. Use `windows-mcp` tools (`Snapshot`, `Click`, `Move`, `Scroll`, `Type`, `Shortcut`, `App`) to execute the user's on-screen mouse/keyboard gestures and GUI steps directly on the Windows desktop.\n"
        f"2. STRICT SAFETY: NEVER inject clicks or keystrokes into anti-cheat games ({blocked_sample}); launching a game shortcut/executable only is allowed.\n"
        "3. HARD SAFETY GATE: NEVER send external messages/chat/posts, delete data, or change security settings without explicit user confirmation first — STOP before pressing Send/Enter and reply asking the user to confirm. Stop immediately if cancelled.\n"
        "4. Reply with a concise 1-2 sentence spoken summary once finished.\n\n"
        f"User Request: {user_request.strip()}"
    )


# ---- Win32 ctypes helpers (only executed on Windows) ----

if sys.platform == "win32":
    from ctypes import wintypes

    ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32

    class _RECT(ctypes.Structure):
        _fields_ = [
            ("left", wintypes.LONG),
            ("top", wintypes.LONG),
            ("right", wintypes.LONG),
            ("bottom", wintypes.LONG),
        ]

    class _MONITORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", _RECT),
            ("rcWork", _RECT),
            ("dwFlags", wintypes.DWORD),
        ]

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


def win32_enumerate_monitors() -> list[MonitorRect]:
    """Enumerate attached display monitors and return their work areas (rcWork)."""
    if sys.platform != "win32":
        return []

    monitors: list[MonitorRect] = []
    cb_type = ctypes.WINFUNCTYPE(
        wintypes.BOOL,
        wintypes.HMONITOR,
        wintypes.HDC,
        ctypes.POINTER(_RECT),
        wintypes.LPARAM,
    )

    def _cb(hmon: int, _hdc: int, _lprect: Any, _lparam: int) -> bool:
        info = _MONITORINFO()
        info.cbSize = ctypes.sizeof(_MONITORINFO)
        if _user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            r = info.rcWork
            monitors.append(
                MonitorRect(
                    left=int(r.left),
                    top=int(r.top),
                    right=int(r.right),
                    bottom=int(r.bottom),
                    handle=int(hmon),
                )
            )
        return True

    _user32.EnumDisplayMonitors(None, None, cb_type(_cb), 0)
    monitors.sort(key=lambda m: (m.left, m.top))
    return monitors


def win32_get_window_monitor(hwnd: int) -> MonitorRect | None:
    """Return the work area of the monitor currently containing `hwnd`."""
    if sys.platform != "win32" or not hwnd:
        return None
    hmon = _user32.MonitorFromWindow(hwnd, _MONITOR_DEFAULTTONEAREST)
    if not hmon:
        return None
    info = _MONITORINFO()
    info.cbSize = ctypes.sizeof(_MONITORINFO)
    if not _user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
        return None
    r = info.rcWork
    return MonitorRect(
        left=int(r.left),
        top=int(r.top),
        right=int(r.right),
        bottom=int(r.bottom),
        handle=int(hmon),
    )


def win32_apply_window_layout(
    layout: str,
    get_window_fn: Callable[[], WindowInfo] | None = None,
    monitors_fn: Callable[[], list[MonitorRect]] | None = None,
    window_monitor_fn: Callable[[int], MonitorRect | None] | None = None,
    move_fn: Callable[[int, int, int, int, int], bool] | None = None,
    show_fn: Callable[[int, int], bool] | None = None,
) -> tuple[bool, str]:
    """Apply maximize/minimize/snap_left/snap_right/move_other_monitor to the active window."""
    win = (get_window_fn or get_foreground_window_info)()
    hwnd = int(win.hwnd)
    if hwnd <= 0:
        return False, "No active window"

    def _default_show(h: int, cmd: int) -> bool:
        if sys.platform != "win32":
            return False
        return bool(_user32.ShowWindow(h, cmd))

    def _default_move(h: int, x: int, y: int, w: int, height: int) -> bool:
        if sys.platform != "win32":
            return False
        _user32.ShowWindow(h, _SW_RESTORE)
        return bool(_user32.MoveWindow(h, int(x), int(y), int(w), int(height), True))

    do_show = show_fn or _default_show
    do_move = move_fn or _default_move

    if layout == "maximize":
        do_show(hwnd, _SW_MAXIMIZE)
        return True, f"Maximized {win.title or win.process_name}"

    if layout == "minimize":
        do_show(hwnd, _SW_MINIMIZE)
        return True, f"Minimized {win.title or win.process_name}"

    if layout in {"snap_left", "snap_right"}:
        mon = (window_monitor_fn or win32_get_window_monitor)(hwnd)
        if mon is None:
            mons = (monitors_fn or win32_enumerate_monitors)()
            mon = mons[0] if mons else None
        if mon is None:
            return False, "Monitor work area unavailable"
        half_w = mon.width // 2
        if layout == "snap_left":
            do_move(hwnd, mon.left, mon.top, half_w, mon.height)
            return True, "Snapped window left"
        do_move(hwnd, mon.left + half_w, mon.top, mon.width - half_w, mon.height)
        return True, "Snapped window right"

    if layout == "move_other_monitor":
        mons = (monitors_fn or win32_enumerate_monitors)()
        if len(mons) < 2:
            return False, "Only 1 monitor detected"
        cur_mon = (window_monitor_fn or win32_get_window_monitor)(hwnd)
        cur_idx = 0
        if cur_mon is not None:
            for i, m in enumerate(mons):
                if (cur_mon.handle and m.handle == cur_mon.handle) or (
                    m.left == cur_mon.left and m.top == cur_mon.top
                ):
                    cur_idx = i
                    break
        target_mon = mons[(cur_idx + 1) % len(mons)]
        margin_x = int(target_mon.width * 0.05)
        margin_y = int(target_mon.height * 0.05)
        do_move(
            hwnd,
            target_mon.left + margin_x,
            target_mon.top + margin_y,
            max(320, target_mon.width - 2 * margin_x),
            max(240, target_mon.height - 2 * margin_y),
        )
        return True, "Moved window to other monitor"

    return False, f"Unknown layout: {layout}"


def win32_send_media_key(action: str) -> tuple[bool, str]:
    """Send global Windows media/volume virtual key via SendInput."""
    vk = _MEDIA_VK_MAP.get(action)
    if vk is None:
        return False, f"Unknown media action: {action}"
    if sys.platform != "win32":
        return False, "Win32 media keys require Windows"

    taps = 3 if action in {"volume_up", "volume_down"} else 1
    events: list[_INPUT] = []
    for _ in range(taps):
        events.append(
            _INPUT(
                type=_INPUT_KEYBOARD,
                union=_INPUT_UNION(
                    ki=_KEYBDINPUT(wVk=vk, wScan=0, dwFlags=0, time=0, dwExtraInfo=0)
                ),
            )
        )
        events.append(
            _INPUT(
                type=_INPUT_KEYBOARD,
                union=_INPUT_UNION(
                    ki=_KEYBDINPUT(wVk=vk, wScan=0, dwFlags=_KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)
                ),
            )
        )
    arr = (_INPUT * len(events))(*events)
    sent = _user32.SendInput(len(events), arr, ctypes.sizeof(_INPUT))
    ok = int(sent) == len(events)
    return ok, f"Media: {action.replace('_', ' ')}"


_BLOCKED_URI_SCHEMES: frozenset[str] = frozenset(
    {"javascript", "vbscript", "data", "file", "ms-msdt", "search-ms", "ms-officecmd"}
)


def win32_launch_target(target_spec: str) -> tuple[bool, str]:
    """Launch an executable, .lnk shortcut, or URI deep-link (process launch ONLY, zero input injection)."""
    spec = target_spec.strip()
    if not spec:
        return False, "Empty launch target"
    if any(ch in spec for ch in ("\x00", "\r", "\n")):
        return False, "Rejected invalid control characters in launch target"

    expanded = os.path.expandvars(os.path.expanduser(spec))
    if expanded.startswith("\\\\") or expanded.startswith("//"):
        return False, "Blocked remote UNC launch target"

    # Reject dangerous URI schemes before delegating to os.startfile
    scheme_match = re.match(r"^([A-Za-z][A-Za-z0-9+.\-]*):", expanded)
    if scheme_match and len(scheme_match.group(1)) > 1:
        scheme = scheme_match.group(1).lower()
        if scheme in _BLOCKED_URI_SCHEMES:
            return False, f"Blocked unsafe URI scheme: {scheme}"

    # URIs (https://, discord://, ms-settings:, steam://) or .lnk shortcuts -> os.startfile
    if "://" in expanded or expanded.lower().endswith(".lnk"):
        if sys.platform == "win32" and hasattr(os, "startfile"):
            os.startfile(expanded)  # noqa: S606
            return True, f"Opened {spec}"
        return False, "os.startfile requires Windows"

    # Existing executable or file path
    path = Path(expanded)
    if path.is_file():
        if path.suffix.lower() in {".exe", ".bat", ".cmd"}:
            subprocess.Popen([str(path)], cwd=str(path.parent))
            return True, f"Launched {path.stem}"
        if sys.platform == "win32" and hasattr(os, "startfile"):
            os.startfile(str(path))  # noqa: S606
            return True, f"Opened {path.name}"

    # Executable on PATH (e.g., code, wt, notepad, chrome)
    which_hit = shutil.which(expanded)
    if which_hit:
        subprocess.Popen([which_hit])
        return True, f"Launched {expanded}"

    # Fallback: Windows Shell App Paths (chrome, msedge, winword, etc.)
    if sys.platform == "win32" and hasattr(os, "startfile"):
        os.startfile(expanded)  # noqa: S606
        return True, f"Launched {expanded}"

    return False, f"Target not found: {spec}"


def win32_post_close_window(hwnd: int) -> bool:
    """Send polite WM_CLOSE message to a window handle."""
    if sys.platform != "win32" or hwnd <= 0:
        return False
    return bool(_user32.PostMessageW(hwnd, _WM_CLOSE, 0, 0))


def win32_lock_workstation() -> bool:
    """Lock the current Windows session cleanly (only called after explicit confirmation)."""
    if sys.platform != "win32":
        return False
    return bool(_user32.LockWorkStation())


def _is_protected_close_window(win: WindowInfo) -> bool:
    if win.pid == os.getpid():
        return True
    title_lower = (win.title or "").lower()
    if "agy-voice-pilot" in title_lower or "antigravity voice chatbot" in title_lower:
        return True
    if win.process_stem in _PROTECTED_CLOSE_STEMS:
        return True
    if win.pid > 0:
        try:
            name = Path(psutil.Process(win.pid).name()).stem.lower()
            if name in _PROTECTED_CLOSE_STEMS:
                return True
        except Exception:
            pass
    return False


class DesktopCommander:
    """Voice-controlled Windows Desktop Commander with deterministic fast path + LLM fallback."""

    def __init__(
        self,
        config: DesktopCommanderConfig,
        post_process_config: PostProcessConfig | None = None,
        start_menu_roots: list[Path] | None = None,
        desktop_roots: list[Path] | None = None,
        which_fn: Callable[[str], str | None] | None = None,
        enum_windows_fn: Callable[[], list[WindowInfo]] | None = None,
        launch_fn: Callable[[str], tuple[bool, str]] | None = None,
        focus_fn: Callable[[str], WindowInfo | None] | None = None,
        layout_fn: Callable[[str], tuple[bool, str]] | None = None,
        media_fn: Callable[[str], tuple[bool, str]] | None = None,
        close_window_fn: Callable[[int], bool] | None = None,
        lock_screen_fn: Callable[[], bool] | None = None,
        monitors_fn: Callable[[], list[MonitorRect]] | None = None,
        get_window_fn: Callable[[], WindowInfo] | None = None,
        llm_opener_fn: Callable[[Any, float], Any] | None = None,
        on_countdown: Callable[[str, float, float], None] | None = None,
    ) -> None:
        self.config = config
        self.post_process_config = post_process_config or PostProcessConfig()
        self._start_menu_roots = start_menu_roots
        self._desktop_roots = desktop_roots
        self._which_fn = which_fn
        self._enum_windows_fn = enum_windows_fn
        self._monitors_fn = monitors_fn
        self._launch_fn = launch_fn or win32_launch_target
        self._focus_fn = focus_fn or self._default_focus_window
        self._layout_fn = layout_fn or win32_apply_window_layout
        self._media_fn = media_fn or win32_send_media_key
        self._close_window_fn = close_window_fn or win32_post_close_window
        self._lock_screen_fn = lock_screen_fn or win32_lock_workstation
        self._get_window_fn = get_window_fn or get_foreground_window_info
        self._llm_opener_fn = llm_opener_fn
        self._on_countdown = on_countdown

        self._lock = threading.RLock()
        self._cancel_event = threading.Event()
        self._countdown_active = False
        self._start_menu_cache: dict[str, Path] = {}
        self._desktop_cache: dict[str, Path] = {}
        self._path_bin_cache: dict[str, str] = {}
        self._apps_map: dict[str, str] = {}
        self._links_map: dict[str, str] = {}
        self._rebuild_indices()

    def _rebuild_indices(self) -> None:
        with self._lock:
            self._apps_map = {
                _normalize_alias_key(k): v.strip()
                for k, v in self.config.apps.items()
                if k and v and v.strip()
            }
            self._links_map = {
                _normalize_alias_key(k): v.strip()
                for k, v in self.config.links.items()
                if k and v and v.strip()
            }
            if self.config.scan_start_menu:
                self._start_menu_cache = scan_start_menu_shortcuts(self._start_menu_roots)
                self._desktop_cache = scan_desktop_shortcuts(self._desktop_roots)
                self._path_bin_cache = discover_path_binaries(self._which_fn)
            else:
                self._start_menu_cache = {}
                self._desktop_cache = {}
                self._path_bin_cache = {}

    def update_config(self, config: DesktopCommanderConfig) -> None:
        with self._lock:
            self.config = config
        self._rebuild_indices()

    @property
    def is_countdown_active(self) -> bool:
        with self._lock:
            return self._countdown_active

    def cancel_pending(self) -> None:
        """Cancel any active close_window countdown immediately (wired to Esc & E-Stop)."""
        self._cancel_event.set()

    def _default_focus_window(self, target: str) -> WindowInfo | None:
        norm = _normalize_alias_key(target)
        if not norm:
            return None
        stem_aliases: dict[str, tuple[str, ...]] = {
            "vscode": ("code",),
            "vs code": ("code",),
            "visual studio code": ("code",),
            "terminal": ("windowsterminal", "pwsh", "powershell", "cmd"),
            "edge": ("msedge",),
            "chrome": ("chrome",),
            "discord": ("discord",),
            "spotify": ("spotify",),
            "valorant": ("valorant-win64-shipping", "valorant", "riotclientservices"),
            "antigravity": ("antigravity",),
        }
        stems = stem_aliases.get(norm, (norm.replace(" ", ""),))
        return focus_target_window(preferred_stems=stems)

    def resolve_launch_target(self, raw_target: str) -> tuple[str, str] | None:
        """Resolve a spoken target against config.links -> config.apps -> Start Menu .lnk cache."""
        norm = _normalize_alias_key(raw_target)
        if not norm:
            return None

        # Candidate extraction for patterns like "mudae trên discord" / "mudae on discord"
        candidates: list[str] = [norm]
        for sep in (" trên ", " trong ", " on ", " in "):
            if sep in norm:
                left, right = norm.split(sep, 1)
                if left.strip():
                    candidates.append(left.strip())
                if right.strip():
                    candidates.append(right.strip())

        with self._lock:
            links = dict(self._links_map)
            apps = dict(self._apps_map)
            shortcuts = dict(self._start_menu_cache)
            desktop_shortcuts = dict(self._desktop_cache)
            path_bins = dict(self._path_bin_cache)

        # 1. Exact matches (priority: user links -> user apps -> Start Menu -> Desktop -> PATH)
        for source in (links, apps, shortcuts, desktop_shortcuts, path_bins):
            for cand in candidates:
                if cand in source:
                    return cand, str(source[cand])

        # 2. Substring / fuzzy matches
        for source in (links, apps, shortcuts, desktop_shortcuts, path_bins):
            keys = list(source.keys())
            for cand in candidates:
                if len(cand) < 2:
                    continue
                for key in keys:
                    if cand == key or (len(cand) >= 3 and (cand in key or key in cand)):
                        val = source[key]
                        return key, str(val)
                close = difflib.get_close_matches(cand, keys, n=1, cutoff=0.75)
                if close:
                    best = close[0]
                    return best, str(source[best])

        # 3. Direct URL/deep-link passthrough
        if "://" in raw_target:
            return raw_target.strip(), raw_target.strip()

        return None

    def _has_known_alias(self, target: str) -> bool:
        return self.resolve_launch_target(target) is not None

    def _is_coding_or_analytical_prompt(self, text: str) -> bool:
        """Strictly classify software engineering / Q&A prompts so desktop keywords never hijack them."""
        norm = normalize_command_text(text)
        if not norm:
            return False
        padded = f" {norm} "
        if any(hint in norm or hint in padded for hint in _CODING_HINTS):
            return True
        if any(hint in norm or hint in padded for hint in _ANALYTICAL_HINTS):
            return True
        return False

    def _has_desktop_cue(self, text: str) -> bool:
        if self._is_coding_or_analytical_prompt(text):
            return False
        norm = normalize_command_text(text)
        padded = f" {norm} "
        if any(cue in padded or cue in norm for cue in _DESKTOP_CUES):
            return True
        with self._lock:
            all_keys = set(self._links_map) | set(self._apps_map)
        for key in all_keys:
            if len(key) >= 3 and f" {key} " in padded:
                return True
        return False

    def parse_deterministic(self, transcript: str) -> list[DesktopAction] | None:
        """Fast deterministic VI/EN parser (<20ms). Returns None for compound or non-command text."""
        norm = normalize_command_text(transcript)
        if not norm:
            return None

        if self._is_coding_or_analytical_prompt(norm):
            return None

        # Compound multi-action requests (e.g., "mở Valorant rồi tắt tiếng nhạc") -> let LLM parse
        padded = f" {norm} "
        if any(marker in padded for marker in _COMPOUND_MARKERS):
            return None

        stripped = _strip_fillers(norm)
        if not stripped:
            return None

        # 1. Exact window layout phrases
        layout_target = _LAYOUT_PHRASES.get(stripped)
        if layout_target is not None:
            return [DesktopAction(action="window_layout", target=layout_target)]

        # 2. Exact media / volume phrases
        media_target = _MEDIA_PHRASES.get(stripped)
        if media_target is not None:
            return [DesktopAction(action="media_control", target=media_target)]

        # 3. Exact close window / lock screen phrases
        if stripped in _CLOSE_PHRASES:
            return [DesktopAction(action="close_window", target="")]
        if stripped in _LOCK_SCREEN_PHRASES:
            return [DesktopAction(action="lock_screen", target="")]

        # 4. Focus window prefix
        focus_match = _FOCUS_PREFIX_RE.match(stripped)
        if focus_match:
            target = _strip_fillers(focus_match.group(1).strip())
            if (
                target
                and len(target.split()) <= 4
                and not self._is_coding_or_analytical_prompt(target)
            ):
                return [DesktopAction(action="focus_window", target=target)]

        # 5. Launch app / game / link prefix
        if stripped.startswith("mở rộng"):
            return None
        launch_match = _LAUNCH_PREFIX_RE.match(stripped)
        if launch_match:
            target = _strip_fillers(launch_match.group(1).strip())
            if not target or len(target.split()) > 5:
                return None
            # Multi-step in-app requests (e.g. "mở spotify bật nhạc") belong to GUI Handoff
            padded_target = f" {target} "
            if any(m in padded_target for m in _MULTISTEP_LAUNCH_MARKERS):
                return None
            if self._has_known_alias(target):
                return [DesktopAction(action="launch_app", target=target)]

        return None

    def is_gui_automation_request(self, text: str) -> bool:
        """Classify whether a non-Fast-Path request requires autonomous Windows GUI automation."""
        norm = normalize_command_text(text)
        if not norm:
            return False

        # Never misroute coding/analytical prompts to GUI automation
        if self._is_coding_or_analytical_prompt(norm):
            return False

        # Direct on-screen mouse/keyboard gestures (scroll, click, drag, move mouse, type, press key)
        if any(phrase in norm for phrase in _GUI_GESTURE_PHRASES):
            return True

        # Pure compound launch+media commands (e.g. "mở valorant rồi tắt tiếng nhạc") stay on local multi-intent
        padded = f" {norm} "
        if any(phrase in norm for phrase in _GUI_DIRECT_NAV_PHRASES):
            return True

        has_verb = any(v in padded or norm.startswith(v.strip()) for v in _GUI_INTERACTION_VERBS)
        with self._lock:
            known_apps = (
                set(self._apps_map) | set(self._start_menu_cache) | set(self._desktop_cache)
            )
        has_ui_noun = any(n in norm for n in _GUI_APP_OR_UI_NOUNS) or any(
            len(app) >= 3 and f" {app} " in padded for app in known_apps
        )
        if has_verb and has_ui_noun:
            return True

        # Optional fail-open Local LLM GUI classifier (only when a UI noun is present)
        if self.config.use_llm_intent_parser and has_ui_noun and len(norm.split()) >= 4:
            if any(marker in padded for marker in _COMPOUND_MARKERS):
                return False
            return self._classify_gui_with_local_llm(text)

        return False

    def _classify_gui_with_local_llm(self, text: str) -> bool:
        payload: dict[str, Any] = {
            "model": self.post_process_config.model,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Classify whether the user wants you to operate Windows desktop GUI apps "
                        "(clicking, navigating menus/channels/settings on screen) versus normal coding/Q&A chat. "
                        'Return ONLY JSON: {"route":"gui_automation"} or {"route":"chat"}.'
                    ),
                },
                {"role": "user", "content": text.strip()},
            ],
            "temperature": 0.0,
            "max_tokens": 32,
            "stream": False,
        }
        if self.post_process_config.reasoning_effort:
            payload["reasoning_effort"] = self.post_process_config.reasoning_effort

        url = f"{self.post_process_config.base_url.rstrip('/')}/chat/completions"
        req = urllib.request.Request(
            url=url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        opener = self._llm_opener_fn
        timeout = max(0.2, float(self.config.llm_timeout_sec))
        try:
            ctx = (
                urllib.request.urlopen(req, timeout=timeout)
                if opener is None or opener is urllib.request.urlopen
                else opener(req, timeout)
            )
            with ctx as resp:
                raw_bytes = resp.read()
            parsed = json.loads(raw_bytes.decode("utf-8", errors="replace"))
            content = str(parsed["choices"][0]["message"]["content"] or "").strip()
            cleaned = _CODE_FENCE_RE.sub("", _THINK_BLOCK_RE.sub("", content).strip()).strip()
            data = json.loads(cleaned)
            return (
                isinstance(data, dict)
                and str(data.get("route", "")).strip().lower() == "gui_automation"
            )
        except Exception:
            return False

    def _requires_confirmation(self, actions: list[DesktopAction]) -> str | None:
        if any(a.action in DESTRUCTIVE_ACTIONS for a in actions):
            return "destructive_action"
        if not self.config.confirm_destructive_only:
            return "confirm_all_actions"
        window_ops = sum(
            1 for a in actions if a.action in {"window_layout", "focus_window", "close_window"}
        )
        if window_ops >= 3:
            return "batch_window_ops"
        return None

    def route(
        self,
        transcript: str,
        game_blocklist: list[str] | None = None,
        desktop_context: dict[str, Any] | None = None,
        workspace_dir: Path | str | None = None,
        mcp_enabled: bool | None = None,
        execute_fast: bool = True,
    ) -> DesktopRouteResult:
        """Scored Multi-Tier Intent Router: Fast Path -> Confirm Required -> GUI Handoff -> Chat."""
        cleaned = transcript.strip()
        if not self.config.enabled or not cleaned:
            return DesktopRouteResult(
                route="chat",
                original_text=transcript,
                confidence=1.0,
                reason="disabled_or_empty",
            )

        norm = normalize_command_text(cleaned)

        # 0a. Explicit companion memory command ("nhớ giúp tôi là..." / "remember that...")
        mem_content = extract_memory_statement(cleaned)
        if mem_content is not None:
            return DesktopRouteResult(
                route="save_memory",
                original_text=transcript,
                confidence=0.96,
                reason="voice_save_memory",
                memory_content=mem_content,
            )

        # 0b. Explicit Voice Vision command ("nhìn màn hình giúp tôi" / "look at my screen")
        is_vision, vision_mode = detect_vision_request(cleaned)
        if is_vision:
            return DesktopRouteResult(
                route="vision_chat",
                original_text=transcript,
                confidence=0.94,
                reason="voice_vision_capture",
                vision_mode=vision_mode,
            )

        # 0c. Strict coding / analytical exclusion (0% coding-prompt hijack invariant)
        if self._is_coding_or_analytical_prompt(norm):
            return DesktopRouteResult(
                route="chat",
                original_text=transcript,
                confidence=0.98,
                reason="coding_or_analytical_prompt",
            )

        # 0b. Explicit high-risk/batch destructive desktop phrases -> ALWAYS confirm_required
        if any(phrase in norm for phrase in _DESTRUCTIVE_CONFIRM_PHRASES):
            return DesktopRouteResult(
                route="confirm_required",
                original_text=transcript,
                confidence=0.78,
                actions=[],
                reason="destructive_or_batch_phrase",
            )

        # Tier 1: Deterministic Fast Path (<50ms, 0 cloud tokens)
        det_actions = self.parse_deterministic(cleaned)
        if det_actions:
            confirm_reason = self._requires_confirmation(det_actions)
            if confirm_reason is not None:
                return DesktopRouteResult(
                    route="confirm_required",
                    original_text=transcript,
                    confidence=0.92,
                    actions=det_actions,
                    reason=confirm_reason,
                )
            res = self.execute_actions(det_actions, used_llm=False) if execute_fast else None
            return DesktopRouteResult(
                route="fast_path",
                original_text=transcript,
                fast_result=res,
                confidence=0.95,
                actions=det_actions,
                reason=f"deterministic:{det_actions[0].action}",
            )

        # Tier 2: Autonomous GUI Handoff (Antigravity + windows-mcp) for multi-step screen/app tasks
        if self.is_gui_automation_request(cleaned):
            ctx = desktop_context or capture_desktop_context(
                enum_windows_fn=self._enum_windows_fn,
                get_window_fn=self._get_window_fn,
                monitors_fn=self._monitors_fn,
                workspace_dir=workspace_dir,
                mcp_enabled=mcp_enabled,
            )
            prompt = format_gui_handoff_prompt(cleaned, ctx, game_blocklist=game_blocklist)
            if _EXTERNAL_SEND_RE.search(norm):
                return DesktopRouteResult(
                    route="confirm_required",
                    original_text=transcript,
                    handoff_prompt=prompt,
                    desktop_context=ctx,
                    confidence=0.86,
                    actions=[],
                    reason="external_message_send",
                )
            return DesktopRouteResult(
                route="gui_handoff",
                original_text=transcript,
                handoff_prompt=prompt,
                desktop_context=ctx,
                confidence=0.88,
                reason="gui_automation_task",
            )

        # Tier 1b: Optional Local LLM multi-action fast commands (e.g. launch + move + volume)
        llm_actions = self.parse_with_local_llm(cleaned)
        if llm_actions:
            confirm_reason = self._requires_confirmation(llm_actions)
            if confirm_reason is not None:
                return DesktopRouteResult(
                    route="confirm_required",
                    original_text=transcript,
                    confidence=0.82,
                    actions=llm_actions,
                    reason=f"llm_{confirm_reason}",
                )
            res = self.execute_actions(llm_actions, used_llm=True) if execute_fast else None
            return DesktopRouteResult(
                route="fast_path",
                original_text=transcript,
                fast_result=res,
                confidence=0.88,
                actions=llm_actions,
                reason="llm_multi_action",
            )

        return DesktopRouteResult(
            route="chat",
            original_text=transcript,
            confidence=0.95,
            reason="default_chat",
        )

    def parse_with_local_llm(self, transcript: str) -> list[DesktopAction] | None:
        """Fail-open Local LLM multi-intent parser using LM Studio OpenAI-compatible API."""
        if not self.config.use_llm_intent_parser:
            return None
        if not self._has_desktop_cue(transcript):
            return None

        with self._lock:
            known_apps = sorted(set(self._apps_map) | set(self._start_menu_cache))[:40]
            known_links = sorted(self._links_map)[:30]

        sys_prompt = (
            "You are a strict Windows desktop command intent parser. "
            "Return ONLY a valid JSON array — no prose, no markdown fences.\n"
            "Allowed actions ONLY:\n"
            '- {"action":"launch_app","target":"<app_or_link_name>"}\n'
            '- {"action":"focus_window","target":"<app_name>"}\n'
            '- {"action":"window_layout","target":"maximize|minimize|snap_left|snap_right|move_other_monitor"}\n'
            '- {"action":"media_control","target":"volume_up|volume_down|volume_mute|play_pause|next_track|prev_track"}\n'
            '- {"action":"close_window","target":""}\n'
            'If the user is asking a coding/chat question (NOT desktop control), return [{"action":"chat"}].\n'
            f"Known apps: {', '.join(known_apps)}\n"
            f"Known links: {', '.join(known_links)}"
        )

        payload: dict[str, Any] = {
            "model": self.post_process_config.model,
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": transcript.strip()},
            ],
            "temperature": 0.0,
            "max_tokens": 180,
            "stream": False,
        }
        if self.post_process_config.reasoning_effort:
            payload["reasoning_effort"] = self.post_process_config.reasoning_effort

        url = f"{self.post_process_config.base_url.rstrip('/')}/chat/completions"
        req = urllib.request.Request(
            url=url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        opener = self._llm_opener_fn
        timeout = max(0.2, float(self.config.llm_timeout_sec))

        try:
            ctx = (
                urllib.request.urlopen(req, timeout=timeout)
                if opener is None or opener is urllib.request.urlopen
                else opener(req, timeout)
            )
            with ctx as resp:
                raw_bytes = resp.read()
            parsed_resp = json.loads(raw_bytes.decode("utf-8", errors="replace"))
            content = str(parsed_resp["choices"][0]["message"]["content"] or "").strip()
        except (
            TimeoutError,
            urllib.error.URLError,
            OSError,
            KeyError,
            IndexError,
            ValueError,
        ) as exc:
            logger.debug("Desktop Commander LLM parser fail-open: %s", exc)
            return None

        cleaned = _THINK_BLOCK_RE.sub("", content).strip()
        cleaned = _CODE_FENCE_RE.sub("", cleaned).strip()
        try:
            items = json.loads(cleaned)
        except json.JSONDecodeError:
            logger.debug("Desktop Commander LLM returned non-JSON: %r", cleaned[:120])
            return None

        if not isinstance(items, list) or not items or len(items) > 4:
            return None

        validated: list[DesktopAction] = []
        for entry in items:
            if not isinstance(entry, dict):
                return None
            act = str(entry.get("action") or "").strip().lower()
            target = str(entry.get("target") or "").strip()
            if act == "chat":
                return None
            if act not in ALLOWED_ACTIONS:
                logger.warning("Rejected non-whitelisted desktop action from LLM: %r", act)
                return None
            if act == "window_layout" and target not in ALLOWED_LAYOUT_TARGETS:
                return None
            if act == "media_control" and target not in ALLOWED_MEDIA_TARGETS:
                return None
            if act in {"launch_app", "focus_window"} and not target:
                return None
            validated.append(DesktopAction(action=act, target=target))  # type: ignore[arg-type]

        return validated or None

    def _emit_countdown(self, preview: str, remaining: float, total: float) -> None:
        if self._on_countdown is not None:
            try:
                self._on_countdown(preview, remaining, total)
            except Exception:
                pass

    def _execute_close_window(self) -> tuple[bool, str, bool]:
        win = self._get_window_fn()
        if win.hwnd <= 0:
            return False, "No active window to close", False
        if _is_protected_close_window(win):
            return (
                False,
                f"Protected window blocked from close ({win.process_name or win.title})",
                False,
            )

        countdown = max(0.0, float(self.config.close_window_countdown_sec))
        self._cancel_event.clear()
        if countdown > 0.0:
            with self._lock:
                self._countdown_active = True
            label = f"Closing {win.title or win.process_name}"
            try:
                deadline = time.monotonic() + countdown
                while True:
                    if self._cancel_event.is_set():
                        return False, "Cancelled close window", True
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self._emit_countdown(label, remaining, countdown)
                    if self._cancel_event.wait(timeout=min(0.05, remaining)):
                        return False, "Cancelled close window", True
            finally:
                with self._lock:
                    self._countdown_active = False
                self._emit_countdown("", 0.0, countdown)

        # Re-verify active window hasn't switched to a protected host
        win = self._get_window_fn()
        if win.hwnd <= 0 or _is_protected_close_window(win):
            return False, "Close aborted (protected window)", False

        ok = self._close_window_fn(win.hwnd)
        return (
            ok,
            (f"Closed {win.title or win.process_name}" if ok else "Failed to close window"),
            False,
        )

    def execute_actions(
        self, actions: list[DesktopAction], used_llm: bool = False
    ) -> DesktopCommandResult:
        """Execute a validated sequence of whitelisted desktop actions."""
        summaries: list[str] = []
        executed: list[DesktopAction] = []
        cancelled = False

        for act in actions:
            if act.action == "launch_app":
                resolved = self.resolve_launch_target(act.target)
                if resolved is None:
                    summaries.append(f"App/link not found: {act.target}")
                    continue
                alias_name, target_spec = resolved
                ok, msg = self._launch_fn(target_spec)
                summaries.append(f"Opened {alias_name}" if ok else msg)
                if ok:
                    executed.append(act)

            elif act.action == "focus_window":
                focused = self._focus_fn(act.target)
                if focused is not None:
                    summaries.append(f"Focused {focused.title or focused.process_name}")
                    executed.append(act)
                else:
                    summaries.append(f"Window not found: {act.target}")

            elif act.action == "window_layout":
                ok, msg = self._layout_fn(act.target)
                summaries.append(msg)
                if ok:
                    executed.append(act)

            elif act.action == "media_control":
                ok, msg = self._media_fn(act.target)
                summaries.append(msg)
                if ok:
                    executed.append(act)

            elif act.action == "close_window":
                ok, msg, was_cancelled = self._execute_close_window()
                summaries.append(msg)
                if was_cancelled:
                    cancelled = True
                    break
                if ok:
                    executed.append(act)

            elif act.action == "lock_screen":
                ok = self._lock_screen_fn()
                summaries.append("Locked workstation" if ok else "Failed to lock workstation")
                if ok:
                    executed.append(act)

        return DesktopCommandResult(
            handled=True,
            summary=" · ".join(summaries) if summaries else "Desktop command completed",
            actions=executed,
            used_llm=used_llm,
            cancelled=cancelled,
        )

    def try_execute(self, transcript: str) -> DesktopCommandResult | None:
        """Attempt deterministic match first, then optional Local LLM multi-intent parser."""
        if not self.config.enabled:
            return None
        cleaned = transcript.strip()
        if not cleaned:
            return None

        actions = self.parse_deterministic(cleaned)
        used_llm = False
        if actions is None:
            actions = self.parse_with_local_llm(cleaned)
            used_llm = actions is not None

        if not actions:
            return None

        return self.execute_actions(actions, used_llm=used_llm)
