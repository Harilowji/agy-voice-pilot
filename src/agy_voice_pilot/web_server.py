"""Local-only FastAPI + WebSocket backend for the agy-voice-pilot Desktop Voice Chatbot App."""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import queue
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import wave
import webbrowser
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import (
    Depends,
    FastAPI,
    Header,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field

from . import __version__
from .chat_store import ChatStore
from .config import (
    AppConfig,
    load_config,
    reset_local_config_editable_fields,
    save_local_config_updates,
)
from .hotkeys import HotkeyMatcher
from .llm_client import (
    SentenceStreamBuffer,
    build_multimodal_user_content,
    probe_models_status,
    stream_chat_completion,
)
from .memory_store import MemoryStore
from .screen_vision import (
    capture_screen_png,
    detect_vision_image_mime,
    encode_image_data_url,
    find_vision_capture_file,
    save_uploaded_vision_image,
)
from .stt_engine import list_audio_input_devices
from .voice_macros import VoiceMacroRouter

logger = logging.getLogger(__name__)

WEB_UI_DIR = Path(__file__).resolve().parent / "web_ui"
RUNTIME_INSTANCE_FILENAME = "runtime_instance.json"
AVATAR_STATES: frozenset[str] = frozenset({"idle", "blink", "talk", "think"})
MAX_AVATAR_BYTES = 5 * 1024 * 1024  # 5 MB
REPLAY_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,40}$")
MAX_AUDIO_REPLAY_ITEMS = 5
MAX_AUDIO_REPLAY_BYTES = 10 * 1024 * 1024  # 10 MB total RAM cap
MAX_WS_CLIENTS = 16
WS_SEND_TIMEOUT_SEC = 1.5
MAX_WS_INCOMING_BYTES = 65_536
_TELEMETRY_EVENT_TYPES: frozenset[str] = frozenset({"rms_level", "tts_level"})


class AudioReplayRingBuffer:
    """Bounded in-memory ring buffer storing recent voice utterances as 16-bit PCM WAV."""

    def __init__(
        self,
        max_items: int = MAX_AUDIO_REPLAY_ITEMS,
        max_total_bytes: int = MAX_AUDIO_REPLAY_BYTES,
    ) -> None:
        self.max_items = max(1, int(max_items))
        self.max_total_bytes = max(4096, int(max_total_bytes))
        self._lock = threading.Lock()
        self._items: OrderedDict[str, bytes] = OrderedDict()
        self._total_bytes = 0

    @staticmethod
    def encode_wav_bytes(audio: Any, sample_rate: int = 16000) -> bytes:
        import numpy as np

        arr = np.asarray(audio)
        if arr.ndim > 1:
            arr = arr.reshape(-1)
        if arr.dtype == np.int16:
            pcm = arr
        else:
            clipped = np.clip(arr.astype(np.float32, copy=False), -1.0, 1.0)
            pcm = (clipped * 32767.0).astype(np.int16)

        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(max(8000, int(sample_rate)))
            wf.writeframes(pcm.tobytes())
        return buf.getvalue()

    def store(self, audio: Any, sample_rate: int = 16000, turn_id: str | None = None) -> str:
        wav_bytes = self.encode_wav_bytes(audio, sample_rate=sample_rate)
        if len(wav_bytes) > self.max_total_bytes:
            # Trim excess tail samples so a single giant clip still respects the RAM cap
            import numpy as np

            max_samples = max(1, (self.max_total_bytes - 128) // 2)
            arr = np.asarray(audio).reshape(-1)[:max_samples]
            wav_bytes = self.encode_wav_bytes(arr, sample_rate=sample_rate)

        tid = (turn_id or f"turn_{secrets.token_hex(6)}").strip()
        if not REPLAY_ID_RE.fullmatch(tid):
            raise ValueError(f"Invalid replay turn ID: {tid!r}")

        with self._lock:
            if tid in self._items:
                self._total_bytes -= len(self._items.pop(tid))
            self._items[tid] = wav_bytes
            self._total_bytes += len(wav_bytes)
            while (
                len(self._items) > self.max_items or self._total_bytes > self.max_total_bytes
            ) and len(self._items) > 1:
                _old_id, old_bytes = self._items.popitem(last=False)
                self._total_bytes -= len(old_bytes)
        return tid

    def get(self, turn_id: str) -> bytes | None:
        if not REPLAY_ID_RE.fullmatch(turn_id):
            raise ValueError(f"Invalid replay turn ID: {turn_id!r}")
        with self._lock:
            return self._items.get(turn_id)

    @property
    def total_bytes(self) -> int:
        with self._lock:
            return self._total_bytes

    def list_ids(self) -> list[str]:
        with self._lock:
            return list(self._items.keys())


def detect_avatar_image_mime(data: bytes) -> str | None:
    """Validate PNG, WebP, or GIF magic bytes without external libraries."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    return None


def runtime_instance_path(temp_dir: Path) -> Path:
    """Return path to the active server instance discovery metadata file."""
    return temp_dir / RUNTIME_INSTANCE_FILENAME


def write_runtime_instance(temp_dir: Path, pid: int, url: str, port: int) -> Path:
    """Atomically write runtime_instance.json inside config.temp_dir."""
    temp_dir.mkdir(parents=True, exist_ok=True)
    target = runtime_instance_path(temp_dir)
    payload = json.dumps({"pid": int(pid), "url": str(url), "port": int(port)}, indent=2) + "\n"
    tmp = target.with_name(f"{target.name}.tmp.{os.getpid()}")
    tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, target)
    return target


def read_runtime_instance(temp_dir: Path) -> dict[str, Any] | None:
    """Read and validate runtime_instance.json, returning None if missing or corrupt."""
    target = runtime_instance_path(temp_dir)
    if not target.is_file():
        return None
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    url = str(data.get("url") or "").strip()
    port = data.get("port")
    if not url or not isinstance(port, int) or not (1 <= port <= 65535):
        return None
    return data


def remove_runtime_instance(temp_dir: Path, expected_pid: int | None = None) -> bool:
    """Remove runtime_instance.json cleanly when shutting down."""
    target = runtime_instance_path(temp_dir)
    if not target.is_file():
        return False
    if expected_pid is not None:
        existing = read_runtime_instance(temp_dir)
        if existing is not None and existing.get("pid") not in {None, expected_pid}:
            return False
    try:
        target.unlink()
        return True
    except OSError:
        return False


def reopen_existing_instance(
    temp_dir: Path,
    app_window_mode: bool = True,
    opener_fn: Callable[[Any, float], Any] | None = None,
    launch_fn: Callable[[str, bool], str] | None = None,
    timeout_sec: float = 1.0,
) -> bool:
    """Verify an already-running local server via /api/health and reopen its UI window."""
    info = read_runtime_instance(temp_dir)
    if info is None:
        return False

    health_url = f"http://127.0.0.1:{int(info['port'])}/api/health"
    req = urllib.request.Request(health_url, method="GET")
    opener = opener_fn or urllib.request.urlopen
    try:
        with opener(req, timeout=timeout_sec) as resp:
            status = getattr(resp, "status", None)
            if status is None and hasattr(resp, "getcode"):
                status = resp.getcode()
            if int(status or 0) != 200:
                return False
    except Exception:
        return False

    launcher = launch_fn or launch_desktop_app_window
    launcher(str(info["url"]), app_window_mode)
    return True


def pick_available_port(host: str = "127.0.0.1", preferred_port: int = 8765) -> int:
    """Return `preferred_port` if free on `host`, otherwise pick an ephemeral free port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((host, int(preferred_port)))
            return int(preferred_port)
        except OSError:
            pass

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as fallback:
        fallback.bind((host, 0))
        return int(fallback.getsockname()[1])


def find_chromium_app_browser() -> Path | None:
    """Locate Microsoft Edge or Google Chrome executable for frameless --app window launch."""
    if sys.platform != "win32":
        for name in ("microsoft-edge", "google-chrome", "chromium"):
            found = shutil.which(name)
            if found:
                return Path(found)
        return None

    candidates: list[Path] = []
    for env_var in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
        root = os.environ.get(env_var)
        if not root:
            continue
        base = Path(root)
        candidates.append(base / "Microsoft" / "Edge" / "Application" / "msedge.exe")
        candidates.append(base / "Google" / "Chrome" / "Application" / "chrome.exe")

    for path in candidates:
        if path.is_file():
            return path

    for exe in ("msedge.exe", "chrome.exe"):
        found = shutil.which(exe)
        if found:
            return Path(found)
    return None


def launch_desktop_app_window(url: str, app_window_mode: bool = True) -> str:
    """Open the local chatbot UI in frameless Edge/Chrome --app mode, falling back to browser."""
    if app_window_mode:
        browser = find_chromium_app_browser()
        if browser is not None:
            try:
                subprocess.Popen(
                    [str(browser), f"--app={url}", "--window-size=1280,820"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return f"app:{browser.name}"
            except OSError as exc:
                logger.warning("Failed to launch %s in --app mode: %s", browser, exc)

    webbrowser.open(url)
    return "default_browser"


class ProgressiveTTSQueue:
    """Sequentially speaks streamed LLM sentences via TTSEngine with instant emergency cut."""

    def __init__(self, tts_engine: Any) -> None:
        self._tts = tts_engine
        self._queue: queue.Queue[tuple[int, str]] = queue.Queue()
        self._lock = threading.Lock()
        self._generation = 0
        self._stop_event = threading.Event()
        self._worker = threading.Thread(
            target=self._run,
            name="agy-progressive-tts",
            daemon=True,
        )
        self._worker.start()

    def begin_utterance(self) -> int:
        self.cancel()
        with self._lock:
            self._generation += 1
            return self._generation

    def enqueue(self, generation: int, text: str) -> None:
        cleaned = text.strip()
        if not cleaned:
            return
        with self._lock:
            if generation != self._generation:
                return
        self._queue.put((generation, cleaned))

    def cancel(self) -> None:
        with self._lock:
            self._generation += 1
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
        try:
            self._tts.stop_immediately()
        except Exception:
            pass

    def shutdown(self) -> None:
        self._stop_event.set()
        self.cancel()

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                gen, sentence = self._queue.get(timeout=0.1)
            except queue.Empty:
                continue
            with self._lock:
                if gen != self._generation:
                    continue
            try:
                self._tts.speak(sentence, blocking=True)
            except Exception as exc:
                logger.debug("Progressive TTS sentence failed: %s", exc)


class SessionCreateRequest(BaseModel):
    title: str = Field(default="New Chat", max_length=120)
    mode: str = Field(default="antigravity")


class SessionUpdateRequest(BaseModel):
    title: str | None = Field(default=None, max_length=120)
    mode: str | None = None


class MessageSendRequest(BaseModel):
    content: str = Field(min_length=1)
    engine: str | None = None
    model: str | None = None
    raw_transcript: str = ""
    source: str = "text"
    image_ids: list[str] = Field(default_factory=list)


class VisionCaptureRequest(BaseModel):
    mode: str = Field(default="active_window")
    max_edge: int = Field(default=1280, ge=256, le=3840)


class SpeakRequest(BaseModel):
    text: str = Field(min_length=1)
    message_id: int | None = None


class RedispatchRequest(BaseModel):
    content: str = Field(min_length=1)


class MacroRunRequest(BaseModel):
    trigger: str = Field(min_length=1)
    session_id: str | None = None
    engine: str | None = None
    model: str | None = None


class ConfigPatchRequest(BaseModel):
    patch: dict[str, Any]


class McpToggleRequest(BaseModel):
    enable: bool | None = None


class HandsFreeRequest(BaseModel):
    enabled: bool | None = None
    barge_in: bool | None = None


class ConfirmActionRequest(BaseModel):
    confirm_id: str = Field(min_length=1)
    choice: str = Field(default="cancel")  # "run" | "chat" | "cancel"


class GlossaryAddRequest(BaseModel):
    term: str = Field(min_length=1, max_length=80)


class MemoryCreateRequest(BaseModel):
    content: str = Field(min_length=1, max_length=400)
    category: str = Field(default="preference")
    pinned: bool = Field(default=False)


class MemoryUpdateRequest(BaseModel):
    content: str | None = Field(default=None, max_length=400)
    category: str | None = None
    pinned: bool | None = None


class WorkspaceProfileSwitchRequest(BaseModel):
    profile: str = Field(min_length=1, max_length=80)


def _run_toggle_mcp_script(args: list[str]) -> tuple[int, str, str]:
    """Execute scripts/toggle_mcp.ps1 safely without shell injection."""
    if sys.platform != "win32":
        return 1, "", "toggle_mcp.ps1 requires Windows PowerShell"
    ps_exe = shutil.which("powershell.exe") or shutil.which("powershell") or "powershell"
    cmd = [ps_exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", *args]
    completed = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20.0,
        check=False,
    )
    return completed.returncode, completed.stdout or "", completed.stderr or ""


def _parse_mcp_script_output(returncode: int, stdout: str, stderr: str) -> dict[str, Any]:
    """Parse stdout from scripts/toggle_mcp.ps1 into a clean JSON status dict."""
    lines = [line.strip() for line in stdout.splitlines() if line.strip()]
    status = "UNKNOWN"
    config_path = ""
    backup_path = ""
    for line in lines:
        upper = line.upper()
        if upper in {"ENABLED", "DISABLED"}:
            status = upper
        elif upper.startswith("STATUS:"):
            status = line.split(":", 1)[1].strip().upper()
        elif upper.startswith("CONFIG:"):
            config_path = line.split(":", 1)[1].strip()
        elif upper.startswith("BACKUP:"):
            backup_path = line.split(":", 1)[1].strip()

    enabled = status == "ENABLED"
    err = stderr.strip() or (stdout.strip() if returncode != 0 and status == "UNKNOWN" else None)
    return {
        "enabled": enabled,
        "status": status,
        "config_path": config_path,
        "backup_path": backup_path,
        "error": err,
    }


class VoiceChatbotController:
    """Bridges VoicePilotApp, SQLite ChatStore, Dual Chat Engine, and FastAPI WebSockets."""

    def __init__(
        self,
        pilot_app: Any,
        chat_store: ChatStore,
        config_local_path: Path | None = None,
        auth_token: str | None = None,
        llm_opener_fn: Callable[[Any, float], Any] | None = None,
        antigravity_runner: Any = None,
        focus_window_fn: Callable[[], Any] | None = None,
        on_shutdown_requested: Callable[[], None] | None = None,
        audio_devices_fn: Callable[[], list[dict[str, Any]]] | None = None,
        mcp_runner_fn: Callable[[list[str]], tuple[int, str, str]] | None = None,
        shutdown_delay_sec: float = 0.15,
    ) -> None:
        self.pilot = pilot_app
        self.config: AppConfig = pilot_app.config
        self.store = chat_store
        self.memory_store = MemoryStore(chat_store.db_path)
        self.config_local_path = config_local_path or (
            self.config.project_root / "config.local.json"
        )
        self.auth_token = auth_token or secrets.token_urlsafe(24)
        self._llm_opener_fn = llm_opener_fn
        self.antigravity_runner = antigravity_runner
        self._focus_window_fn = focus_window_fn
        self._on_shutdown_requested = on_shutdown_requested
        self._audio_devices_fn = audio_devices_fn or list_audio_input_devices
        self._mcp_runner_fn = mcp_runner_fn
        self._shutdown_delay_sec = max(0.0, float(shutdown_delay_sec))
        self.mcp_enabled: bool | None = None

        self.progressive_tts = ProgressiveTTSQueue(pilot_app.tts)

        self._lock = threading.RLock()
        self._ws_clients: set[WebSocket] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._last_rms_emit = 0.0
        self._last_tts_level_emit = 0.0
        self._pending_telemetry_broadcasts = 0

        self.status: str = "IDLE"
        self.detail: str = f"Ready ({pilot_app.stt.backend_label})"
        self._stt_device: str = str(
            getattr(pilot_app.stt, "active_device", "unloaded") or "unloaded"
        )
        self._stt_compute_type: str = str(
            getattr(pilot_app.stt, "active_compute_type", "unloaded") or "unloaded"
        )
        self.auto_read_tts: bool = bool(self.config.ui.auto_read_tts)
        self.active_engine: str = (
            self.config.ui.default_engine
            if self.config.ui.default_engine in {"lm_studio", "antigravity"}
            else "antigravity"
        )
        self.antigravity_mode: str = (
            self.config.ui.antigravity_mode
            if self.config.ui.antigravity_mode in {"cli", "window_bridge"}
            else "cli"
        )
        self.workspace_dir: str = str(self.config.ui.workspace_dir or "").strip()
        self.active_workspace_profile: str = str(
            self.config.ui.active_workspace_profile or ""
        ).strip()
        self.active_model: str = self.config.post_process.model
        self.available_models: list[str] = []
        self.lm_studio_online: bool | None = None
        self.lm_studio_error: str | None = None
        self.lm_studio_latency_ms: float = 0.0
        self.active_session_id: str = self._ensure_initial_session()
        self.speaking_message_id: int | None = None

        self._stream_cancel = threading.Event()
        self._active_gen_cancel: threading.Event | None = None
        self._is_generating = False
        self._gui_task_active = False
        self._pending_confirmations: dict[str, dict[str, Any]] = {}
        self._turn_metrics: list[dict[str, Any]] = []
        self.audio_replay_buffer = AudioReplayRingBuffer()
        self._shutdown_requested = False
        self._tray_icon: Any = None
        self._log_tail_stop = threading.Event()
        self._log_tail_thread: threading.Thread | None = None

        # Attach live pilot hooks
        self.pilot.attach_web_controller(self)

    def _ensure_initial_session(self) -> str:
        existing = self.store.list_sessions(limit=1)
        if existing:
            return str(existing[0]["id"])
        created = self.store.create_session(title="New Chat", mode=self.active_engine)
        return str(created["id"])

    def attach_tray_icon(self, tray_icon: Any) -> None:
        self._tray_icon = tray_icon
        if tray_icon is not None:
            tray_icon.update_tooltip(
                status=self.status, mcp_enabled=self.mcp_enabled, update_mcp=True
            )

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def start_log_tailer(self) -> None:
        if self._log_tail_thread is not None and self._log_tail_thread.is_alive():
            return
        self._log_tail_stop.clear()
        log_path = self.config.paths.temp_dir / "agy-voice-pilot.log"

        def _tail() -> None:
            offset = log_path.stat().st_size if log_path.is_file() else 0
            while not self._log_tail_stop.is_set():
                try:
                    if log_path.is_file():
                        size = log_path.stat().st_size
                        if size < offset:
                            offset = 0
                        if size > offset:
                            with log_path.open("r", encoding="utf-8", errors="replace") as fh:
                                fh.seek(offset)
                                chunk = fh.read()
                                offset = fh.tell()
                            for line in chunk.splitlines():
                                if line.strip():
                                    self.broadcast({"type": "log_line", "line": line})
                except OSError:
                    pass
                self._log_tail_stop.wait(timeout=0.35)

        self._log_tail_thread = threading.Thread(
            target=_tail,
            name="agy-log-tailer",
            daemon=True,
        )
        self._log_tail_thread.start()

    def stop_log_tailer(self) -> None:
        self._log_tail_stop.set()
        if self._log_tail_thread is not None:
            self._log_tail_thread.join(timeout=1.0)
            self._log_tail_thread = None

    def _begin_generation(self) -> threading.Event:
        """Allocate a fresh per-generation cancel event and abort any prior active stream."""
        with self._lock:
            if self._active_gen_cancel is not None:
                self._active_gen_cancel.set()
            cancel_event = threading.Event()
            self._active_gen_cancel = cancel_event
            self._stream_cancel = cancel_event
            self._is_generating = True
            return cancel_event

    def _finish_generation(self, cancel_event: threading.Event) -> None:
        with self._lock:
            if self._active_gen_cancel is cancel_event:
                self._active_gen_cancel = None
                self._is_generating = False

    def cancel_generation(self) -> bool:
        """Soft-cancel ONLY the active LLM/CLI generation & TTS (never triggers E-Stop/MCP kill)."""
        with self._lock:
            was_generating = self._is_generating
            if self._active_gen_cancel is not None:
                self._active_gen_cancel.set()
            self._stream_cancel.set()

        if self.antigravity_runner is not None:
            try:
                self.antigravity_runner.kill_active()
            except Exception:
                pass
        self.progressive_tts.cancel()
        self.broadcast({"type": "generation_cancelled"})
        if was_generating:
            self.on_pilot_status("IDLE", "Stopped generating")
        return True

    def request_server_shutdown(self) -> None:
        """Cleanly stop audio/streams, remove runtime_instance.json, and signal server exit."""
        with self._lock:
            if self._shutdown_requested:
                return
            self._shutdown_requested = True

        self.cancel_generation()
        try:
            self.pilot.recorder.abort()
        except Exception:
            pass
        try:
            self.pilot.tts.stop_immediately()
        except Exception:
            pass
        remove_runtime_instance(self.config.paths.temp_dir, expected_pid=os.getpid())
        self.broadcast({"type": "server_shutdown"})

        def _finalize() -> None:
            if self._on_shutdown_requested is not None:
                try:
                    self._on_shutdown_requested()
                except Exception:
                    logger.debug("Shutdown callback raised", exc_info=True)

        if self._shutdown_delay_sec <= 0.0:
            _finalize()
        else:
            timer = threading.Timer(self._shutdown_delay_sec, _finalize)
            timer.daemon = True
            timer.start()

    def get_bridge_rules(self) -> dict[str, str]:
        """Load Antigravity Bridge rules prompt with live reply_file_path substituted."""
        prompts_dir = self.config.project_root / "prompts"
        reply_path_str = str(self.config.paths.reply_file_path)
        preferred = (
            ("antigravity_voice_rules.en.md", "antigravity_voice_rules.md")
            if self.config.language.lower().startswith("en")
            else ("antigravity_voice_rules.md", "antigravity_voice_rules.en.md")
        )
        chosen_path: Path | None = None
        for name in preferred:
            candidate = prompts_dir / name
            if candidate.is_file():
                chosen_path = candidate
                break

        if chosen_path is not None:
            raw = chosen_path.read_text(encoding="utf-8").strip()
            filename = chosen_path.name
        else:
            filename = "antigravity_voice_rules.md"
            raw = (
                "1. Prefer CLI/scripts first; only use windows-mcp for closed GUI apps.\n"
                "2. Ask confirmation before deleting, sending messages, posting, or changing OS settings.\n"
                "3. Stop immediately if the UI state diverges from expectations.\n"
                f"4. After each step, write a 1-2 sentence summary to `{reply_path_str}`."
            )

        content = raw
        for placeholder in (
            "{{reply_file_path}}",
            "{reply_file_path}",
            "<temp_dir>\\reply.txt",
            "<temp_dir>/reply.txt",
            "./.runtime/temp/reply.txt",
            ".\\.runtime\\temp\\reply.txt",
        ):
            content = content.replace(placeholder, reply_path_str)

        return {
            "content": content,
            "reply_file_path": reply_path_str,
            "filename": filename,
        }

    def list_audio_devices(self) -> list[dict[str, Any]]:
        """Return available microphone input devices without raising on headless hosts."""
        try:
            return list(self._audio_devices_fn())
        except Exception:
            return []

    def _toggle_mcp_script_path(self) -> Path:
        return self.config.project_root / "scripts" / "toggle_mcp.ps1"

    def get_mcp_status(self) -> dict[str, Any]:
        """Inspect windows-mcp status via scripts/toggle_mcp.ps1 -Status."""
        script_path = self._toggle_mcp_script_path()
        if self._mcp_runner_fn is None and not script_path.is_file():
            return {
                "enabled": False,
                "status": "UNKNOWN",
                "config_path": "",
                "backup_path": "",
                "error": f"Script not found: {script_path}",
            }
        runner = self._mcp_runner_fn or _run_toggle_mcp_script
        try:
            rc, out, err = runner([str(script_path), "-Status"])
            result = _parse_mcp_script_output(rc, out, err)
        except Exception as exc:
            result = {
                "enabled": False,
                "status": "UNKNOWN",
                "config_path": "",
                "backup_path": "",
                "error": str(exc),
            }
        with self._lock:
            self.mcp_enabled = (
                bool(result["enabled"]) if result["status"] in {"ENABLED", "DISABLED"} else None
            )
        return result

    def toggle_mcp(self, enable: bool | None = None) -> dict[str, Any]:
        """Enable or disable windows-mcp safely via scripts/toggle_mcp.ps1 and broadcast state."""
        script_path = self._toggle_mcp_script_path()
        if self._mcp_runner_fn is None and not script_path.is_file():
            raise FileNotFoundError(f"Script not found: {script_path}")

        target_enable = (not self.get_mcp_status()["enabled"]) if enable is None else bool(enable)
        args = [str(script_path), "-Enable" if target_enable else "-Disable"]
        if target_enable and self.config.paths.uv_cache_dir is not None:
            args.extend(["-UvCacheDir", str(self.config.paths.uv_cache_dir)])

        runner = self._mcp_runner_fn or _run_toggle_mcp_script
        rc, out, err = runner(args)
        result = _parse_mcp_script_output(rc, out, err)
        if rc != 0 and result["status"] == "UNKNOWN":
            raise RuntimeError(result["error"] or f"toggle_mcp.ps1 exited with code {rc}")

        with self._lock:
            self.mcp_enabled = bool(result["enabled"])
        if self._tray_icon is not None:
            self._tray_icon.update_tooltip(mcp_enabled=self.mcp_enabled, update_mcp=True)
        self.broadcast(
            {
                "type": "mcp_state",
                "enabled": bool(result["enabled"]),
                "status": result["status"],
                "config_path": result["config_path"],
            }
        )
        return result

    def handle_gui_handoff(
        self,
        raw_transcript: str,
        handoff_prompt: str,
        desktop_context: dict[str, Any] | None = None,
        session_id: str | None = None,
        source: str = "voice_gui",
        skip_user_msg: bool = False,
    ) -> dict[str, Any]:
        """Route an autonomous GUI task to Antigravity + windows-mcp, or warn if MCP is OFF."""
        sid = session_id or self.get_or_create_active_session_id()
        if not skip_user_msg:
            user_msg = self.store.add_message(
                session_id=sid,
                role="user",
                content=raw_transcript,
                source=source,
            )
            self.broadcast({"type": "chat_message", "session_id": sid, "message": user_msg})
            self.broadcast({"type": "session_updated", "session": self.store.get_session(sid)})

        mcp_state = self.get_mcp_status()
        if mcp_state["status"] == "DISABLED":
            warn_msg = self.store.add_message(
                session_id=sid,
                role="system",
                content="windows-mcp is currently OFF. Enable MCP to run autonomous GUI automation.",
                source="mcp_warning",
            )
            self.broadcast({"type": "chat_message", "session_id": sid, "message": warn_msg})
            self.broadcast(
                {
                    "type": "mcp_required",
                    "session_id": sid,
                    "message": warn_msg,
                    "original_text": raw_transcript,
                    "handoff_prompt": handoff_prompt,
                }
            )
            self.on_pilot_status("BLOCKED", "windows-mcp is OFF — click Enable MCP & Retry")
            return {"dispatched": False, "mcp_required": True, "session_id": sid}

        return self._dispatch_gui_handoff_to_antigravity(
            session_id=sid,
            handoff_prompt=handoff_prompt,
            desktop_context=desktop_context,
        )

    def _dispatch_gui_handoff_to_antigravity(
        self,
        session_id: str,
        handoff_prompt: str,
        desktop_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        win_count = len((desktop_context or {}).get("visible_windows") or [])
        notice = self.store.add_message(
            session_id=session_id,
            role="system",
            content=f"Autonomous GUI Handoff (windows-mcp · {win_count} visible window(s) attached)",
            source="gui_handoff",
        )
        self.broadcast({"type": "chat_message", "session_id": session_id, "message": notice})

        self._set_gui_progress(True, f"Running GUI task via windows-mcp ({win_count} windows)")
        final_prompt = handoff_prompt
        mem_block = self._memory_block_for_query(handoff_prompt)
        if mem_block:
            final_prompt = f"[{mem_block}]\n\n{handoff_prompt}"
        if self._should_use_antigravity_cli():
            threading.Thread(
                target=self._run_antigravity_cli_stream,
                args=(session_id, final_prompt, True),
                name="agy-gui-cli-stream",
                daemon=True,
            ).start()
        else:
            threading.Thread(
                target=self._run_antigravity_bridge,
                args=(session_id, final_prompt, True),
                name="agy-gui-bridge",
                daemon=True,
            ).start()
        return {"dispatched": True, "mcp_required": False, "session_id": session_id}

    def shutdown(self) -> None:
        with self._lock:
            if self._active_gen_cancel is not None:
                self._active_gen_cancel.set()
            self._stream_cancel.set()
            ws_clients = list(self._ws_clients)
            self._ws_clients.clear()
        loop = self._loop
        if ws_clients and loop is not None and not loop.is_closed():

            async def _close_all() -> None:
                await asyncio.gather(
                    *(
                        asyncio.wait_for(
                            ws.close(code=1001, reason="Server shutting down"),
                            timeout=0.5,
                        )
                        for ws in ws_clients
                    ),
                    return_exceptions=True,
                )

            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            try:
                if running is loop:
                    asyncio.create_task(_close_all())
                else:
                    loop.call_soon_threadsafe(asyncio.create_task, _close_all())
            except RuntimeError:
                pass
        if self.antigravity_runner is not None:
            try:
                self.antigravity_runner.kill_active()
            except Exception:
                pass
        self.stop_log_tailer()
        self.progressive_tts.shutdown()
        self.memory_store.close()

    async def register_ws(self, ws: WebSocket) -> bool:
        with self._lock:
            if len(self._ws_clients) >= MAX_WS_CLIENTS:
                return False
            self._ws_clients.add(ws)
            return True

    async def unregister_ws(self, ws: WebSocket) -> None:
        with self._lock:
            self._ws_clients.discard(ws)

    async def _send_one_ws(self, ws: WebSocket, payload: dict[str, Any]) -> WebSocket | None:
        try:
            await asyncio.wait_for(ws.send_json(payload), timeout=WS_SEND_TIMEOUT_SEC)
            return None
        except Exception:
            try:
                await asyncio.wait_for(ws.close(code=1011, reason="Send timeout"), timeout=0.25)
            except Exception:
                pass
            return ws

    async def _broadcast_async(self, payload: dict[str, Any], is_telemetry: bool = False) -> None:
        try:
            with self._lock:
                clients = list(self._ws_clients)
            if not clients:
                return
            results = await asyncio.gather(
                *(self._send_one_ws(ws, payload) for ws in clients),
                return_exceptions=True,
            )
            stale: list[Any] = [
                res for res in results if res is not None and not isinstance(res, BaseException)
            ]
            if stale:
                with self._lock:
                    for ws in stale:
                        self._ws_clients.discard(ws)
        finally:
            if is_telemetry:
                with self._lock:
                    self._pending_telemetry_broadcasts = max(
                        0, self._pending_telemetry_broadcasts - 1
                    )

    def broadcast(self, payload: dict[str, Any]) -> None:
        """Thread-safe JSON broadcast with telemetry backpressure protection."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        is_telemetry = str(payload.get("type") or "") in _TELEMETRY_EVENT_TYPES
        if is_telemetry:
            with self._lock:
                if self._pending_telemetry_broadcasts >= 4:
                    return
                self._pending_telemetry_broadcasts += 1
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None

        if running is loop:
            asyncio.create_task(self._broadcast_async(payload, is_telemetry=is_telemetry))
        else:
            try:
                loop.call_soon_threadsafe(
                    asyncio.create_task,
                    self._broadcast_async(payload, is_telemetry=is_telemetry),
                )
            except RuntimeError:
                if is_telemetry:
                    with self._lock:
                        self._pending_telemetry_broadcasts = max(
                            0, self._pending_telemetry_broadcasts - 1
                        )

    # ---- Callbacks invoked from VoicePilotApp ----

    def on_pilot_status(self, status: str, detail: str) -> None:
        with self._lock:
            self.status = status
            self.detail = detail
        if self._tray_icon is not None:
            self._tray_icon.update_tooltip(status=status)
        self.broadcast({"type": "status", "status": status, "detail": detail})

    def on_pilot_rms(self, level: float) -> None:
        now = time.monotonic()
        if level > 0.0 and (now - self._last_rms_emit) < 0.04:  # ~25Hz throttle
            return
        self._last_rms_emit = now
        hf = getattr(self.pilot, "hands_free", None)
        payload: dict[str, Any] = {"type": "rms_level", "level": round(float(level), 4)}
        if hf is not None:
            payload["noise_floor_rms"] = round(float(getattr(hf, "noise_floor_rms", 0.0)), 4)
            payload["effective_threshold"] = round(
                float(getattr(hf, "effective_threshold", 0.025)), 4
            )
        self.broadcast(payload)

    def on_pilot_tts_level(self, level: float) -> None:
        now = time.monotonic()
        if level > 0.0 and (now - self._last_tts_level_emit) < 0.04:  # ~25Hz throttle
            return
        self._last_tts_level_emit = now
        self.broadcast({"type": "tts_level", "level": round(float(level), 4)})

    def on_pilot_call_state_change(self) -> None:
        hf = getattr(self.pilot, "hands_free", None)
        self.broadcast(
            {
                "type": "call_state",
                "hands_free": bool(hf.is_active) if hf is not None else False,
                "barge_in": bool(self.config.call_mode.barge_in_enabled),
                "avatar_style": self.config.call_mode.avatar_style,
            }
        )

    def on_pilot_countdown(self, preview: str, remaining: float, total: float) -> None:
        self.broadcast(
            {
                "type": "countdown",
                "preview": preview,
                "remaining": round(max(0.0, float(remaining)), 2),
                "total": round(max(0.0, float(total)), 2),
            }
        )

    def on_pilot_speaking(self, speaking: bool) -> None:
        if not speaking:
            self.speaking_message_id = None
        self.broadcast(
            {
                "type": "tts_speaking",
                "speaking": bool(speaking),
                "message_id": self.speaking_message_id,
            }
        )

    def on_pilot_stt_loaded(self, device: str, compute_type: str) -> None:
        """Broadcast live Whisper backend immediately after model preload finishes."""
        with self._lock:
            self._stt_device = str(device or "unloaded")
            self._stt_compute_type = str(compute_type or "unloaded")
        self.broadcast(
            {
                "type": "stt_state",
                "stt_device": self._stt_device,
                "stt_compute_type": self._stt_compute_type,
                "stt_backend": f"{self._stt_device}/{self._stt_compute_type}",
                "stt_loaded": self._stt_device not in {"", "unloaded"},
            }
        )

    def on_pilot_emergency_stop(self, result: Any) -> None:
        with self._lock:
            if self._active_gen_cancel is not None:
                self._active_gen_cancel.set()
            self._stream_cancel.set()
        if self.antigravity_runner is not None:
            try:
                self.antigravity_runner.kill_active()
            except Exception:
                pass
        self.progressive_tts.cancel()
        self.broadcast(
            {
                "type": "emergency_stop",
                "source": getattr(result, "source", "manual"),
                "killed_pids": list(getattr(result, "killed_pids", [])),
                "elapsed_ms": round(float(getattr(result, "elapsed_ms", 0.0)), 1),
            }
        )
        self.on_pilot_status(
            "STOPPED (MCP CUT)",
            f"Cut via {getattr(result, 'source', 'manual')} ({getattr(result, 'elapsed_ms', 0.0):.0f}ms)",
        )

    def on_pilot_mode_change(self, mode: str) -> None:
        self.broadcast({"type": "mode", "mode": mode})

    def on_pilot_voice_guard_change(self, enabled: bool) -> None:
        self.broadcast({"type": "voice_guard", "enabled": bool(enabled)})

    def on_antigravity_reply(self, text: str) -> None:
        """Append incoming Antigravity reply.txt message into the active session & notify UI."""
        session_id = self.get_or_create_active_session_id()
        msg = self.store.add_message(
            session_id=session_id,
            role="assistant",
            content=text,
            source="antigravity_reply",
        )
        self.broadcast({"type": "chat_message", "session_id": session_id, "message": msg})
        self.broadcast({"type": "session_updated", "session": self.store.get_session(session_id)})
        if self.auto_read_tts:
            self.speaking_message_id = msg["id"]
            self.pilot.tts.speak(text)

    def store_voice_audio(self, audio: Any, sample_rate: int = 16000) -> str:
        """Persist recorded utterance in the bounded in-memory ring buffer for mic replay."""
        return self.audio_replay_buffer.store(audio, sample_rate=sample_rate)

    def get_voice_audio(self, turn_id: str) -> bytes | None:
        return self.audio_replay_buffer.get(turn_id)

    def list_discovered_desktop_apps(self) -> list[dict[str, str]]:
        """Return configured aliases/links and auto-discovered desktop apps for Ctrl+K palette."""
        items: list[dict[str, str]] = []
        seen: set[str] = set()
        dc = getattr(self.pilot, "desktop_commander", None)
        if dc is None:
            return items
        for alias in sorted(self.config.desktop_commander.apps.keys()):
            low = alias.lower()
            if low not in seen:
                seen.add(low)
                items.append({"name": alias, "kind": "app"})
        for alias in sorted(self.config.desktop_commander.links.keys()):
            low = alias.lower()
            if low not in seen:
                seen.add(low)
                items.append({"name": alias, "kind": "link"})
        discovered_keys: set[str] = set()
        for attr in ("_start_menu_cache", "_desktop_cache", "_path_bin_cache"):
            mapping = getattr(dc, attr, None)
            if isinstance(mapping, dict):
                discovered_keys.update(str(k) for k in mapping.keys())
        for name in sorted(discovered_keys):
            low = name.lower()
            if low not in seen:
                seen.add(low)
                items.append({"name": name, "kind": "discovered"})
                if len(items) >= 120:
                    break
        return items

    def record_turn_metric(self, entry: dict[str, Any]) -> None:
        """Keep bounded per-turn latency & routing accuracy telemetry (last 30 turns)."""
        payload = dict(entry)
        payload.setdefault("timestamp", time.time())
        with self._lock:
            self._turn_metrics.append(payload)
            if len(self._turn_metrics) > 30:
                self._turn_metrics = self._turn_metrics[-30:]
        self.broadcast({"type": "turn_metric", "metric": payload})

    def get_turn_metrics(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._turn_metrics)

    def _set_gui_progress(self, active: bool, label: str = "") -> None:
        with self._lock:
            self._gui_task_active = bool(active)
        self.broadcast({"type": "gui_progress", "active": bool(active), "label": label})

    def request_action_confirmation(
        self,
        raw_transcript: str,
        route_res: Any,
        session_id: str | None = None,
        source: str = "voice_confirm",
        skip_user_msg: bool = False,
    ) -> dict[str, Any]:
        """Emit an interactive Confirm / Send-to-Chat / Cancel card for sensitive desktop actions."""
        sid = session_id or self.get_or_create_active_session_id()
        if not skip_user_msg:
            user_msg = self.store.add_message(
                session_id=sid,
                role="user",
                content=raw_transcript,
                source=source,
            )
            self.broadcast({"type": "chat_message", "session_id": sid, "message": user_msg})
            self.broadcast({"type": "session_updated", "session": self.store.get_session(sid)})

        confirm_id = secrets.token_hex(6)
        actions = list(getattr(route_res, "actions", []) or [])
        actions_json = [{"action": a.action, "target": a.target} for a in actions]
        reason = str(getattr(route_res, "reason", "confirmation_required"))
        confidence = round(float(getattr(route_res, "confidence", 0.75)), 2)

        with self._lock:
            self._pending_confirmations[confirm_id] = {
                "confirm_id": confirm_id,
                "session_id": sid,
                "original_text": raw_transcript,
                "actions": actions,
                "handoff_prompt": str(getattr(route_res, "handoff_prompt", "") or ""),
                "desktop_context": getattr(route_res, "desktop_context", None),
                "reason": reason,
                "confidence": confidence,
            }
            if len(self._pending_confirmations) > 10:
                oldest = next(iter(self._pending_confirmations))
                self._pending_confirmations.pop(oldest, None)

        self.broadcast(
            {
                "type": "confirm_required",
                "confirm_id": confirm_id,
                "session_id": sid,
                "original_text": raw_transcript,
                "reason": reason,
                "confidence": confidence,
                "actions": actions_json,
            }
        )
        self.on_pilot_status("THINKING", f"Confirm action ({reason}) or press Esc")
        return {"confirm_id": confirm_id, "session_id": sid, "reason": reason}

    def resolve_confirmation(self, confirm_id: str, choice: str) -> dict[str, Any]:
        """Resolve a pending confirm_required card: 'run', 'chat', or 'cancel'."""
        with self._lock:
            pending = self._pending_confirmations.pop(confirm_id, None)
        self.broadcast({"type": "confirm_resolved", "confirm_id": confirm_id, "choice": choice})
        if pending is None:
            return {"resolved": False, "reason": "not_found"}

        sid = pending["session_id"]
        original_text = pending["original_text"]
        actions = pending["actions"]
        normalized = choice.strip().lower()

        if normalized == "run":
            if actions and hasattr(self.pilot, "desktop_commander"):
                res = self.pilot.desktop_commander.execute_actions(actions, used_llm=False)
                sys_msg = self.store.add_message(
                    session_id=sid,
                    role="system",
                    content=f"Desktop Commander (confirmed): {res.summary}",
                    source="desktop_commander",
                )
                self.broadcast({"type": "chat_message", "session_id": sid, "message": sys_msg})
                self.on_pilot_status("IDLE", f"Desktop: {res.summary[:56]}")
                return {"resolved": True, "choice": "run", "summary": res.summary}
            handoff_prompt = str(pending.get("handoff_prompt") or "").strip() or original_text
            ctx = pending.get("desktop_context")
            if ctx is None and hasattr(self.pilot, "desktop_commander"):
                ctx = self.pilot.desktop_commander.route(
                    original_text,
                    game_blocklist=self.config.dispatcher.game_blocklist,
                    workspace_dir=self._effective_workspace_dir(),
                    mcp_enabled=self.mcp_enabled,
                    execute_fast=False,
                ).desktop_context
            self.handle_gui_handoff(
                raw_transcript=original_text,
                handoff_prompt=handoff_prompt,
                desktop_context=ctx,
                session_id=sid,
                skip_user_msg=True,
            )
            return {"resolved": True, "choice": "run", "summary": "Dispatched after confirmation"}

        if normalized == "chat":
            self.send_user_message_async(
                session_id=sid,
                content=original_text,
                engine=self.active_engine,
                model=self.active_model,
                source="confirmed_chat",
                skip_router=True,
            )
            return {"resolved": True, "choice": "chat"}

        self.on_pilot_status("IDLE", "Cancelled desktop action")
        return {"resolved": True, "choice": "cancel"}

    def on_desktop_command_executed(
        self,
        raw_transcript: str,
        result: Any,
        stt_ms: float = 0.0,
        route_confidence: float = 0.95,
        replay_id: str = "",
    ) -> None:
        """Record Desktop Commander execution into the active chat feed + brief TTS feedback."""
        session_id = self.get_or_create_active_session_id()
        user_msg = self.store.add_message(
            session_id=session_id,
            role="user",
            content=raw_transcript,
            source="voice_command",
        )
        if replay_id:
            user_msg = dict(user_msg, replay_id=replay_id)
        self.broadcast({"type": "chat_message", "session_id": session_id, "message": user_msg})
        summary = str(getattr(result, "summary", "Desktop command executed"))
        sys_msg = self.store.add_message(
            session_id=session_id,
            role="system",
            content=f"Desktop Commander: {summary}",
            source="desktop_commander",
        )
        self.broadcast({"type": "chat_message", "session_id": session_id, "message": sys_msg})
        self.broadcast({"type": "session_updated", "session": self.store.get_session(session_id)})
        self.record_turn_metric(
            {
                "stt_ms": round(float(stt_ms), 1),
                "post_process_ms": 0.0,
                "route_tier": "fast_path",
                "route_confidence": round(float(route_confidence), 2),
                "total_turn_ms": round(float(stt_ms), 1),
            }
        )
        if self.auto_read_tts and summary:
            self.speaking_message_id = sys_msg["id"]
            self.pilot.tts.speak(summary)

    def get_recent_context_snippets(self, limit: int = 3) -> list[str]:
        """Return up to `limit` short recent user/assistant snippets for ASR disambiguation."""
        sid = self.get_or_create_active_session_id()
        msgs = self.store.get_messages(sid, limit=12)
        snippets: list[str] = []
        for m in msgs:
            if m["role"] in {"user", "assistant"}:
                txt = str(m.get("content") or "").strip()
                if txt:
                    snippets.append(txt[:120])
        return snippets[-max(1, int(limit)) :]

    def handle_voice_transcript(
        self,
        raw_transcript: str,
        final_text: str,
        stt_ms: float = 0.0,
        post_process_ms: float = 0.0,
        route_tier: str = "chat",
        route_confidence: float = 1.0,
        replay_id: str = "",
    ) -> bool:
        """Route completed voice transcription into active chatbot session."""
        session_id = self.get_or_create_active_session_id()
        session = self.store.get_session(session_id)
        engine = (session["mode"] if session else self.active_engine) or self.active_engine

        self.broadcast(
            {
                "type": "transcript_preview",
                "session_id": session_id,
                "raw": raw_transcript,
                "final": final_text,
                "changed": raw_transcript.strip() != final_text.strip(),
                "stt_ms": round(float(stt_ms), 1),
                "post_process_ms": round(float(post_process_ms), 1),
                "route_tier": route_tier,
                "route_confidence": round(float(route_confidence), 2),
                "replay_id": replay_id,
            }
        )

        self.send_user_message_async(
            session_id=session_id,
            content=final_text,
            engine=engine,
            model=self.active_model,
            raw_transcript=raw_transcript,
            source="voice",
            replay_id=replay_id,
        )
        return True

    # ---- Session & Dual Chat Engine operations ----

    def get_or_create_active_session_id(self) -> str:
        with self._lock:
            if self.store.get_session(self.active_session_id) is None:
                self.active_session_id = self._ensure_initial_session()
            return self.active_session_id

    def refresh_models(self) -> list[str]:
        models, online, error_detail, latency_ms = probe_models_status(
            base_url=self.config.post_process.base_url,
            timeout_sec=1.5,
            opener_fn=self._llm_opener_fn,
        )
        with self._lock:
            self.available_models = models
            self.lm_studio_online = online
            self.lm_studio_error = error_detail
            self.lm_studio_latency_ms = round(float(latency_ms), 1)
            if models and self.active_model not in models:
                self.active_model = models[0]
        self.broadcast(
            {
                "type": "lm_studio_status",
                "online": online,
                "error": error_detail,
                "latency_ms": round(float(latency_ms), 1),
                "models": list(models),
                "active_model": self.active_model,
            }
        )
        return models

    def list_prompts_and_macros(self) -> list[dict[str, str]]:
        items: list[dict[str, str]] = []
        prompts_dir = self.config.project_root / "prompts"
        if prompts_dir.is_dir():
            for file_path in sorted(prompts_dir.glob("*.md")):
                lower_name = file_path.name.lower()
                if "_rules" in lower_name:
                    continue
                try:
                    preview = file_path.read_text(encoding="utf-8").strip()
                except OSError:
                    continue
                clean_label = file_path.stem.replace("_", " ").strip()
                items.append(
                    {
                        "kind": "file",
                        "trigger": clean_label,
                        "label": clean_label,
                        "content": preview,
                    }
                )
        for trigger, value in self.config.voice_macros.prompts.items():
            resolved = value
            if value.lower().startswith("file:"):
                match = self.pilot.voice_macro_router.match(trigger)
                resolved = match.payload if match is not None else value
            items.append(
                {
                    "kind": "macro",
                    "trigger": trigger,
                    "label": trigger,
                    "content": resolved,
                }
            )
        return items

    def _effective_workspace_dir(self) -> Path:
        raw = (self.workspace_dir or self.config.ui.workspace_dir or "").strip()
        if raw:
            candidate = Path(os.path.expandvars(os.path.expanduser(raw)))
            if candidate.is_dir():
                return candidate.resolve()
        return self.config.project_root

    def _should_use_antigravity_cli(self) -> bool:
        return (
            self.antigravity_mode == "cli"
            and self.antigravity_runner is not None
            and bool(getattr(self.antigravity_runner, "is_available", False))
        )

    def avatars_dir(self) -> Path:
        return self.config.paths.temp_dir / "avatars"

    def captures_dir(self) -> Path:
        return self.config.paths.temp_dir / "captures"

    def capture_screen(self, mode: str = "active_window", max_edge: int = 1280) -> dict[str, Any]:
        clean_mode = (
            mode
            if mode in {"active_window", "primary_monitor", "all_monitors"}
            else "active_window"
        )
        captured = capture_screen_png(
            captures_dir=self.captures_dir(),
            mode=clean_mode,  # type: ignore[arg-type]
            max_edge=max_edge,
        )
        return {
            "capture_id": captured.capture_id,
            "width": captured.width,
            "height": captured.height,
            "mime": captured.mime,
            "mode": captured.mode,
            "window_title": captured.window_title,
            "url": f"/api/vision/{captured.capture_id}",
        }

    def save_uploaded_capture(self, raw_bytes: bytes) -> dict[str, Any]:
        captured = save_uploaded_vision_image(self.captures_dir(), raw_bytes)
        return {
            "capture_id": captured.capture_id,
            "width": captured.width,
            "height": captured.height,
            "mime": captured.mime,
            "mode": captured.mode,
            "window_title": captured.window_title,
            "url": f"/api/vision/{captured.capture_id}",
        }

    def read_vision_capture(self, capture_id: str) -> tuple[bytes, str, Path] | None:
        path = find_vision_capture_file(self.captures_dir(), capture_id)
        if path is None:
            return None
        data = path.read_bytes()
        mime = detect_vision_image_mime(data) or "image/png"
        return data, mime, path

    def handle_vision_voice_command(
        self,
        raw_transcript: str,
        vision_mode: str = "active_window",
        session_id: str | None = None,
        source: str = "voice_vision",
    ) -> dict[str, Any]:
        """Auto-capture screenshot for voice vision request and route with image attached."""
        sid = session_id or self.get_or_create_active_session_id()
        image_ids: list[str] = []
        try:
            cap = self.capture_screen(mode=vision_mode)
            image_ids.append(str(cap["capture_id"]))
        except Exception as exc:
            logger.warning("Screen capture failed for voice vision request: %s", exc)
            self.broadcast({"type": "toast", "message": f"Screen capture failed: {exc}"})

        # If the vision request ALSO asks for an on-screen gesture/GUI action, hand off to Antigravity + windows-mcp
        if hasattr(self.pilot, "desktop_commander") and (
            self.pilot.desktop_commander.config.enabled
            and self.pilot.desktop_commander.is_gui_automation_request(raw_transcript)
        ):
            route_res = self.pilot.desktop_commander.route(
                raw_transcript,
                game_blocklist=self.config.dispatcher.game_blocklist,
                workspace_dir=self._effective_workspace_dir(),
                mcp_enabled=self.mcp_enabled,
                execute_fast=False,
            )
            handoff_prompt = route_res.handoff_prompt or raw_transcript
            handoff_prompt = self._append_screenshot_paths(handoff_prompt, image_ids)
            return self.handle_gui_handoff(
                raw_transcript=raw_transcript,
                handoff_prompt=handoff_prompt,
                desktop_context=route_res.desktop_context,
                session_id=sid,
                source=source,
            )

        return self.send_user_message_async(
            session_id=sid,
            content=raw_transcript,
            engine=self.active_engine,
            model=self.active_model,
            source=source,
            image_ids=image_ids,
            skip_router=True,
        )

    def _append_screenshot_paths(self, prompt: str, image_ids: list[str] | None) -> str:
        if not image_ids:
            return prompt
        resolved_paths: list[str] = []
        for cid in image_ids:
            try:
                found = find_vision_capture_file(self.captures_dir(), cid)
                if found is not None:
                    resolved_paths.append(str(found))
            except ValueError:
                pass
        if not resolved_paths:
            return prompt
        return (
            f"{prompt}\n\n[Attached screenshot file(s) for inspection: {', '.join(resolved_paths)}]"
        )

    def _build_antigravity_prompt(
        self,
        content: str,
        image_ids: list[str] | None = None,
    ) -> str:
        ag_prompt = content
        mem_block = self._memory_block_for_query(content)
        if mem_block:
            ag_prompt = f"[{mem_block}]\n\n{ag_prompt}"
        return self._append_screenshot_paths(ag_prompt, image_ids)

    def _memory_block_for_query(self, query_text: str) -> str:
        """Return compact Companion Memory block (<= max_context_chars) when enabled."""
        if not self.config.memory.enabled:
            return ""
        return self.memory_store.format_memory_context(
            query_text=query_text,
            max_chars=self.config.memory.max_context_chars,
        )

    def handle_save_memory_voice(
        self,
        raw_transcript: str,
        memory_content: str,
        category: str = "preference",
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """Persist a voice-dictated Companion Memory item and announce confirmation."""
        sid = session_id or self.get_or_create_active_session_id()
        user_msg = self.store.add_message(
            session_id=sid,
            role="user",
            content=raw_transcript,
            source="voice_memory",
        )
        self.broadcast({"type": "chat_message", "session_id": sid, "message": user_msg})
        created = self.memory_store.add_memory(content=memory_content, category=category)
        ack = f"Saved to Companion Memory [{created['category']}]: {created['content']}"
        sys_msg = self.store.add_message(
            session_id=sid,
            role="system",
            content=ack,
            source="companion_memory",
        )
        self.broadcast({"type": "chat_message", "session_id": sid, "message": sys_msg})
        self.broadcast({"type": "memories_updated", "memory": created})
        self.broadcast({"type": "session_updated", "session": self.store.get_session(sid)})
        self.on_pilot_status("IDLE", f"Remembered: {created['content'][:48]}")
        if self.auto_read_tts:
            self.speaking_message_id = sys_msg["id"]
            spoken = (
                f"Đã ghi nhớ: {created['content']}"
                if self.config.language.startswith("vi")
                else f"Remembered: {created['content']}"
            )
            self.pilot.tts.speak(spoken)
        return created

    def switch_workspace_profile(self, profile_name: str) -> dict[str, Any]:
        """Switch active workspace profile, persist to config.local.json, and refresh STT glossary."""
        key = profile_name.strip()
        profiles = self.config.ui.workspace_profiles
        matched_key = next((k for k in profiles if k.lower() == key.lower()), None)
        if matched_key is None:
            raise KeyError(f"Workspace profile not found: {profile_name!r}")

        target_dir = str(profiles[matched_key]).strip()
        self.active_workspace_profile = matched_key
        self.workspace_dir = target_dir
        self.config.ui.active_workspace_profile = matched_key
        self.config.ui.workspace_dir = target_dir

        try:
            save_local_config_updates(
                self.config_local_path,
                {
                    "ui": {
                        "active_workspace_profile": matched_key,
                        "workspace_dir": target_dir,
                    }
                },
            )
        except Exception as exc:
            logger.debug("Could not persist workspace profile switch: %s", exc)

        resolved_dir = self._effective_workspace_dir()
        if hasattr(self.pilot.stt, "set_workspace_dir"):
            self.pilot.stt.set_workspace_dir(resolved_dir)
        if hasattr(self.pilot.stt, "_glossary_cache"):
            self.pilot.stt._glossary_cache.invalidate()

        self.broadcast(self.get_state_snapshot())
        self.on_pilot_status("IDLE", f"Workspace: {matched_key}")
        return {
            "profile": matched_key,
            "workspace_dir": str(resolved_dir),
            "workspace_profiles": dict(profiles),
        }

    def get_avatar_status(self) -> dict[str, Any]:
        folder = self.avatars_dir()
        states = {st: (folder / f"{st}.png").is_file() for st in ("idle", "blink", "talk", "think")}
        return {"states": states, "any_uploaded": any(states.values())}

    def save_avatar_image(self, state: str, raw_bytes: bytes) -> dict[str, Any]:
        if state not in AVATAR_STATES:
            raise ValueError(f"Invalid avatar state: {state!r}")
        if not raw_bytes:
            raise ValueError("Avatar image payload is empty")
        if len(raw_bytes) > MAX_AVATAR_BYTES:
            raise ValueError(f"Avatar image exceeds 5 MB limit ({len(raw_bytes)} bytes)")
        mime = detect_avatar_image_mime(raw_bytes)
        if mime is None:
            raise ValueError("Unsupported image format (expected PNG, WebP, or GIF)")

        folder = self.avatars_dir()
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"{state}.png"
        tmp = target.with_name(f"{target.name}.tmp.{os.getpid()}")
        tmp.write_bytes(raw_bytes)
        os.replace(tmp, target)
        self.broadcast({"type": "avatar_updated", "state": state, "uploaded": True})
        return {"state": state, "bytes": len(raw_bytes), "media_type": mime}

    def read_avatar_image(self, state: str) -> tuple[bytes, str] | None:
        if state not in AVATAR_STATES:
            raise ValueError(f"Invalid avatar state: {state!r}")
        target = self.avatars_dir() / f"{state}.png"
        if not target.is_file():
            return None
        data = target.read_bytes()
        mime = detect_avatar_image_mime(data) or "image/png"
        return data, mime

    def delete_avatar_image(self, state: str) -> bool:
        if state not in AVATAR_STATES:
            raise ValueError(f"Invalid avatar state: {state!r}")
        target = self.avatars_dir() / f"{state}.png"
        deleted = False
        if target.is_file():
            target.unlink()
            deleted = True
        self.broadcast({"type": "avatar_updated", "state": state, "uploaded": False})
        return deleted

    def get_state_snapshot(self) -> dict[str, Any]:
        with self._lock:
            cli_info = getattr(self.antigravity_runner, "cli_info", None)
            stt = self.pilot.stt
            live_dev = str(getattr(stt, "active_device", "") or "")
            live_comp = str(getattr(stt, "active_compute_type", "") or "")
            stt_device = live_dev if live_dev not in {"", "unloaded"} else self._stt_device
            stt_compute = live_comp if live_comp not in {"", "unloaded"} else self._stt_compute_type
            stt_loaded = stt_device not in {"", "unloaded"}
            return {
                "type": "state",
                "version": __version__,
                "status": self.status,
                "detail": self.detail,
                "mode": self.pilot.dispatcher.mode,
                "voice_guard": bool(getattr(self.pilot, "_voice_guard_enabled", False)),
                "auto_read_tts": self.auto_read_tts,
                "tts_speaking": bool(self.pilot.tts.is_speaking),
                "stt_backend": f"{stt_device}/{stt_compute}",
                "stt_device": stt_device,
                "stt_compute_type": stt_compute,
                "stt_loaded": stt_loaded,
                "engine": self.active_engine,
                "antigravity_mode": self.antigravity_mode,
                "antigravity_cli_available": bool(
                    self.antigravity_runner is not None
                    and getattr(self.antigravity_runner, "is_available", False)
                ),
                "antigravity_cli_name": cli_info.name if cli_info is not None else "",
                "runner_dry_run": bool(
                    self.antigravity_runner is not None
                    and getattr(self.antigravity_runner, "is_dry_run", False)
                ),
                "workspace_dir": str(self._effective_workspace_dir()),
                "workspace_profiles": dict(self.config.ui.workspace_profiles),
                "active_workspace_profile": self.active_workspace_profile,
                "memory_enabled": bool(self.config.memory.enabled),
                "active_model": self.active_model,
                "models": list(self.available_models),
                "lm_studio_online": self.lm_studio_online,
                "lm_studio_error": self.lm_studio_error,
                "lm_studio_latency_ms": self.lm_studio_latency_ms,
                "active_session_id": self.get_or_create_active_session_id(),
                "post_process_enabled": bool(self.config.post_process.enabled),
                "mcp_enabled": self.mcp_enabled,
                "hands_free": bool(
                    getattr(getattr(self.pilot, "hands_free", None), "is_active", False)
                ),
                "barge_in": bool(self.config.call_mode.barge_in_enabled),
                "avatar_style": self.config.call_mode.avatar_style,
                "hotkeys": {
                    "push_to_talk": self.config.hotkeys.push_to_talk,
                    "emergency_stop": self.config.hotkeys.emergency_stop,
                    "read_clipboard": self.config.hotkeys.read_clipboard,
                },
            }

    def get_editable_config_snapshot(self) -> dict[str, Any]:
        cfg = self.config
        return {
            "language": cfg.language,
            "stt": {
                "input_device": cfg.stt.input_device,
            },
            "dispatcher": {
                "default_mode": self.pilot.dispatcher.mode,
                "auto_send_countdown_sec": cfg.dispatcher.auto_send_countdown_sec,
            },
            "post_process": {
                "enabled": cfg.post_process.enabled,
                "base_url": cfg.post_process.base_url,
                "model": cfg.post_process.model,
                "mode": cfg.post_process.mode,
                "timeout_sec": cfg.post_process.timeout_sec,
                "temperature": cfg.post_process.temperature,
                "max_tokens": cfg.post_process.max_tokens,
                "reasoning_effort": cfg.post_process.reasoning_effort,
                "glossary": list(cfg.post_process.glossary),
            },
            "tts": {
                "enabled": cfg.tts.enabled,
                "voice_vi": cfg.tts.voice_vi,
                "voice_vi_alt": cfg.tts.voice_vi_alt,
                "voice_en": cfg.tts.voice_en,
                "rate": cfg.tts.rate,
                "volume": cfg.tts.volume,
                "offline_fallback": cfg.tts.offline_fallback,
            },
            "hotkeys": {
                "push_to_talk": cfg.hotkeys.push_to_talk,
                "emergency_stop": cfg.hotkeys.emergency_stop,
                "read_clipboard": cfg.hotkeys.read_clipboard,
            },
            "voice_macros": {
                "enabled": cfg.voice_macros.enabled,
                "prompts": dict(cfg.voice_macros.prompts),
            },
            "desktop_commander": {
                "enabled": cfg.desktop_commander.enabled,
                "use_llm_intent_parser": cfg.desktop_commander.use_llm_intent_parser,
                "scan_start_menu": cfg.desktop_commander.scan_start_menu,
                "apps": dict(cfg.desktop_commander.apps),
                "links": dict(cfg.desktop_commander.links),
            },
            "emergency_stop": {
                "mouse_corner_failsafe": cfg.emergency_stop.mouse_corner_failsafe,
                "send_ctrl_c_on_stop": cfg.emergency_stop.send_ctrl_c_on_stop,
                "beep_on_stop": cfg.emergency_stop.beep_on_stop,
            },
            "ui": {
                "port": cfg.ui.port,
                "default_engine": self.active_engine,
                "antigravity_mode": self.antigravity_mode,
                "workspace_dir": self.workspace_dir,
                "workspace_profiles": dict(cfg.ui.workspace_profiles),
                "active_workspace_profile": self.active_workspace_profile,
                "auto_read_tts": self.auto_read_tts,
                "show_mini_hud": cfg.ui.show_mini_hud,
                "app_window_mode": cfg.ui.app_window_mode,
            },
            "memory": {
                "enabled": cfg.memory.enabled,
                "max_context_chars": cfg.memory.max_context_chars,
            },
            "call_mode": {
                "avatar_style": cfg.call_mode.avatar_style,
                "hands_free_silence_sec": cfg.call_mode.hands_free_silence_sec,
                "hands_free_speech_threshold": cfg.call_mode.hands_free_speech_threshold,
                "hands_free_max_utterance_sec": cfg.call_mode.hands_free_max_utterance_sec,
                "barge_in_enabled": cfg.call_mode.barge_in_enabled,
                "barge_in_multiplier": cfg.call_mode.barge_in_multiplier,
            },
        }

    def apply_config_patch(self, patch: dict[str, Any]) -> dict[str, Any]:
        """Validate, atomically write to config.local.json, and hot-apply to live pilot."""
        save_local_config_updates(self.config_local_path, patch)

        cfg = self.config
        if "language" in patch:
            cfg.language = str(patch["language"]).strip().lower()

        if isinstance(patch.get("stt"), dict):
            stt_p = patch["stt"]
            if "input_device" in stt_p:
                raw_dev = stt_p["input_device"]
                if raw_dev is None or raw_dev == "":
                    cfg.stt.input_device = None
                elif isinstance(raw_dev, str) and raw_dev.strip().isdigit():
                    cfg.stt.input_device = int(raw_dev.strip())
                else:
                    cfg.stt.input_device = raw_dev
                self.pilot.recorder.set_input_device(cfg.stt.input_device)

        if isinstance(patch.get("dispatcher"), dict):
            disp = patch["dispatcher"]
            if "default_mode" in disp:
                mode = str(disp["default_mode"]).upper()
                cfg.dispatcher.default_mode = mode
                self.pilot.dispatcher.set_mode(mode)
                self.on_pilot_mode_change(mode)
            if "auto_send_countdown_sec" in disp:
                cfg.dispatcher.auto_send_countdown_sec = float(disp["auto_send_countdown_sec"])

        if isinstance(patch.get("post_process"), dict):
            pp = patch["post_process"]
            for field_name in (
                "enabled",
                "base_url",
                "model",
                "mode",
                "timeout_sec",
                "temperature",
                "max_tokens",
                "reasoning_effort",
                "glossary",
            ):
                if field_name in pp:
                    setattr(cfg.post_process, field_name, pp[field_name])
            if "model" in pp and pp["model"]:
                self.active_model = str(pp["model"])

        if isinstance(patch.get("tts"), dict):
            tts_p = patch["tts"]
            for field_name in (
                "enabled",
                "voice_vi",
                "voice_vi_alt",
                "voice_en",
                "rate",
                "volume",
                "offline_fallback",
            ):
                if field_name in tts_p:
                    setattr(cfg.tts, field_name, tts_p[field_name])

        if isinstance(patch.get("hotkeys"), dict):
            hk = patch["hotkeys"]
            for field_name in ("push_to_talk", "emergency_stop", "read_clipboard"):
                if field_name in hk:
                    setattr(cfg.hotkeys, field_name, str(hk[field_name]).strip().lower())
            self.pilot.hotkey_matcher = HotkeyMatcher(
                bindings={
                    "emergency_stop": cfg.hotkeys.emergency_stop,
                    "push_to_talk": cfg.hotkeys.push_to_talk,
                    "read_clipboard": cfg.hotkeys.read_clipboard,
                }
            )

        if isinstance(patch.get("voice_macros"), dict):
            vm = patch["voice_macros"]
            if "enabled" in vm:
                cfg.voice_macros.enabled = bool(vm["enabled"])
            if "prompts" in vm and isinstance(vm["prompts"], dict):
                cfg.voice_macros.prompts = dict(vm["prompts"])
            self.pilot.voice_macro_router = VoiceMacroRouter(
                cfg.voice_macros,
                base_dir=cfg.project_root,
            )

        if isinstance(patch.get("desktop_commander"), dict):
            dc = patch["desktop_commander"]
            if "enabled" in dc:
                cfg.desktop_commander.enabled = bool(dc["enabled"])
            if "use_llm_intent_parser" in dc:
                cfg.desktop_commander.use_llm_intent_parser = bool(dc["use_llm_intent_parser"])
            if "scan_start_menu" in dc:
                cfg.desktop_commander.scan_start_menu = bool(dc["scan_start_menu"])
            if "apps" in dc and isinstance(dc["apps"], dict):
                cfg.desktop_commander.apps = dict(dc["apps"])
            if "links" in dc and isinstance(dc["links"], dict):
                cfg.desktop_commander.links = dict(dc["links"])
            self.pilot.desktop_commander.update_config(cfg.desktop_commander)

        if isinstance(patch.get("emergency_stop"), dict):
            es = patch["emergency_stop"]
            if "mouse_corner_failsafe" in es:
                cfg.emergency_stop.mouse_corner_failsafe = bool(es["mouse_corner_failsafe"])
                self.pilot.corner_failsafe.enabled = cfg.emergency_stop.mouse_corner_failsafe
            if "send_ctrl_c_on_stop" in es:
                cfg.emergency_stop.send_ctrl_c_on_stop = bool(es["send_ctrl_c_on_stop"])
            if "beep_on_stop" in es:
                cfg.emergency_stop.beep_on_stop = bool(es["beep_on_stop"])

        if isinstance(patch.get("ui"), dict):
            ui_p = patch["ui"]
            if "default_engine" in ui_p:
                self.active_engine = str(ui_p["default_engine"]).lower()
                cfg.ui.default_engine = self.active_engine
            if "antigravity_mode" in ui_p:
                self.antigravity_mode = str(ui_p["antigravity_mode"]).lower()
                cfg.ui.antigravity_mode = self.antigravity_mode
            if "workspace_dir" in ui_p:
                self.workspace_dir = str(ui_p["workspace_dir"]).strip()
                cfg.ui.workspace_dir = self.workspace_dir
                if hasattr(self.pilot.stt, "set_workspace_dir"):
                    self.pilot.stt.set_workspace_dir(self._effective_workspace_dir())
            if "workspace_profiles" in ui_p and isinstance(ui_p["workspace_profiles"], dict):
                cfg.ui.workspace_profiles = {
                    str(k).strip(): str(v).strip()
                    for k, v in ui_p["workspace_profiles"].items()
                    if str(k).strip() and str(v).strip()
                }
            if "active_workspace_profile" in ui_p:
                prof = str(ui_p["active_workspace_profile"]).strip()
                self.active_workspace_profile = prof
                cfg.ui.active_workspace_profile = prof
                if prof and prof in cfg.ui.workspace_profiles:
                    self.workspace_dir = cfg.ui.workspace_profiles[prof]
                    cfg.ui.workspace_dir = self.workspace_dir
                    if hasattr(self.pilot.stt, "set_workspace_dir"):
                        self.pilot.stt.set_workspace_dir(self._effective_workspace_dir())
            if "auto_read_tts" in ui_p:
                self.auto_read_tts = bool(ui_p["auto_read_tts"])
                cfg.ui.auto_read_tts = self.auto_read_tts
            if "port" in ui_p:
                cfg.ui.port = int(ui_p["port"])
            if "show_mini_hud" in ui_p:
                cfg.ui.show_mini_hud = bool(ui_p["show_mini_hud"])
            if "app_window_mode" in ui_p:
                cfg.ui.app_window_mode = bool(ui_p["app_window_mode"])

        if isinstance(patch.get("memory"), dict):
            mem_p = patch["memory"]
            if "enabled" in mem_p:
                cfg.memory.enabled = bool(mem_p["enabled"])
            if "max_context_chars" in mem_p:
                cfg.memory.max_context_chars = max(120, min(2000, int(mem_p["max_context_chars"])))

        if isinstance(patch.get("call_mode"), dict):
            cm = patch["call_mode"]
            if "avatar_style" in cm:
                cfg.call_mode.avatar_style = str(cm["avatar_style"]).strip().lower()
            if "hands_free_silence_sec" in cm:
                cfg.call_mode.hands_free_silence_sec = float(cm["hands_free_silence_sec"])
            if "hands_free_speech_threshold" in cm:
                cfg.call_mode.hands_free_speech_threshold = float(cm["hands_free_speech_threshold"])
            if "hands_free_max_utterance_sec" in cm:
                cfg.call_mode.hands_free_max_utterance_sec = float(
                    cm["hands_free_max_utterance_sec"]
                )
            if "barge_in_enabled" in cm:
                cfg.call_mode.barge_in_enabled = bool(cm["barge_in_enabled"])
            if "barge_in_multiplier" in cm:
                cfg.call_mode.barge_in_multiplier = float(cm["barge_in_multiplier"])
            if hasattr(self.pilot, "hands_free"):
                self.pilot.hands_free.update_config(cfg.call_mode)
            self.on_pilot_call_state_change()

        self.broadcast(self.get_state_snapshot())
        return self.get_editable_config_snapshot()

    def reset_editable_config(self) -> dict[str, Any]:
        """Reset editable user preferences to config.example.json defaults while keeping paths."""
        reset_local_config_editable_fields(self.config_local_path)
        fresh = load_config(
            project_root=self.config.project_root,
            local_path=self.config_local_path,
            env={},
            create_dirs=False,
        )
        default_patch: dict[str, Any] = {
            "language": fresh.language,
            "stt": {"input_device": fresh.stt.input_device},
            "dispatcher": {
                "default_mode": fresh.dispatcher.default_mode,
                "auto_send_countdown_sec": fresh.dispatcher.auto_send_countdown_sec,
            },
            "post_process": {
                "enabled": fresh.post_process.enabled,
                "base_url": fresh.post_process.base_url,
                "model": fresh.post_process.model,
                "mode": fresh.post_process.mode,
                "timeout_sec": fresh.post_process.timeout_sec,
                "temperature": fresh.post_process.temperature,
                "max_tokens": fresh.post_process.max_tokens,
                "reasoning_effort": fresh.post_process.reasoning_effort,
                "glossary": list(fresh.post_process.glossary),
            },
            "tts": {
                "enabled": fresh.tts.enabled,
                "voice_vi": fresh.tts.voice_vi,
                "voice_vi_alt": fresh.tts.voice_vi_alt,
                "voice_en": fresh.tts.voice_en,
                "rate": fresh.tts.rate,
                "volume": fresh.tts.volume,
                "offline_fallback": fresh.tts.offline_fallback,
            },
            "hotkeys": {
                "push_to_talk": fresh.hotkeys.push_to_talk,
                "emergency_stop": fresh.hotkeys.emergency_stop,
                "read_clipboard": fresh.hotkeys.read_clipboard,
            },
            "voice_macros": {
                "enabled": fresh.voice_macros.enabled,
                "prompts": dict(fresh.voice_macros.prompts),
            },
            "desktop_commander": {
                "enabled": fresh.desktop_commander.enabled,
                "use_llm_intent_parser": fresh.desktop_commander.use_llm_intent_parser,
                "scan_start_menu": fresh.desktop_commander.scan_start_menu,
                "confirm_destructive_only": fresh.desktop_commander.confirm_destructive_only,
                "apps": dict(fresh.desktop_commander.apps),
                "links": dict(fresh.desktop_commander.links),
            },
            "emergency_stop": {
                "mouse_corner_failsafe": fresh.emergency_stop.mouse_corner_failsafe,
                "send_ctrl_c_on_stop": fresh.emergency_stop.send_ctrl_c_on_stop,
                "beep_on_stop": fresh.emergency_stop.beep_on_stop,
            },
            "ui": {
                "default_engine": fresh.ui.default_engine,
                "antigravity_mode": fresh.ui.antigravity_mode,
                "workspace_dir": fresh.ui.workspace_dir,
                "workspace_profiles": dict(fresh.ui.workspace_profiles),
                "active_workspace_profile": fresh.ui.active_workspace_profile,
                "auto_read_tts": fresh.ui.auto_read_tts,
                "show_mini_hud": fresh.ui.show_mini_hud,
                "app_window_mode": fresh.ui.app_window_mode,
            },
            "memory": {
                "enabled": fresh.memory.enabled,
                "max_context_chars": fresh.memory.max_context_chars,
            },
            "call_mode": {
                "avatar_style": fresh.call_mode.avatar_style,
                "hands_free_silence_sec": fresh.call_mode.hands_free_silence_sec,
                "hands_free_speech_threshold": fresh.call_mode.hands_free_speech_threshold,
                "hands_free_max_utterance_sec": fresh.call_mode.hands_free_max_utterance_sec,
                "barge_in_enabled": fresh.call_mode.barge_in_enabled,
                "barge_in_multiplier": fresh.call_mode.barge_in_multiplier,
            },
        }
        updated = self.apply_config_patch(default_patch)
        reset_local_config_editable_fields(self.config_local_path)
        return updated

    def send_user_message_async(
        self,
        session_id: str,
        content: str,
        engine: str | None = None,
        model: str | None = None,
        raw_transcript: str = "",
        source: str = "text",
        image_ids: list[str] | None = None,
        skip_router: bool = False,
        replay_id: str = "",
    ) -> dict[str, Any]:
        """Persist user message and execute LM Studio streaming or Antigravity dispatch."""
        session = self.store.get_session(session_id)
        if session is None:
            raise KeyError(f"Session not found: {session_id}")

        chosen_engine = (engine or session["mode"] or self.active_engine).strip().lower()
        if chosen_engine not in {"lm_studio", "antigravity"}:
            chosen_engine = "lm_studio"

        with self._lock:
            self.active_session_id = session_id
            self.active_engine = chosen_engine
            if model:
                self.active_model = model

        attached_ids = [cid.strip() for cid in (image_ids or []) if cid and cid.strip()][:4]
        stored_content = content
        if attached_ids:
            img_tags = "\n".join(f"![screenshot](/api/vision/{cid})" for cid in attached_ids)
            stored_content = f"{content}\n\n{img_tags}"

        user_msg = self.store.add_message(
            session_id=session_id,
            role="user",
            content=stored_content,
            raw_transcript=raw_transcript,
            source=source,
        )
        ws_user_msg = dict(user_msg, replay_id=replay_id) if replay_id else user_msg
        self.broadcast({"type": "chat_message", "session_id": session_id, "message": ws_user_msg})
        self.broadcast({"type": "session_updated", "session": self.store.get_session(session_id)})

        # Support slash-prefixed & natural-language Desktop Commander commands or autonomous GUI handoffs
        if not skip_router and hasattr(self.pilot, "desktop_commander"):
            if content.lstrip().startswith("/"):
                threading.Thread(
                    target=self._run_slash_desktop_command,
                    args=(session_id, content, chosen_engine, model or self.active_model),
                    name="agy-desktop-cmd",
                    daemon=True,
                ).start()
                return user_msg

            if self.pilot.desktop_commander.config.enabled:
                if (
                    not attached_ids
                    and self.pilot.desktop_commander.parse_deterministic(content) is not None
                ):
                    threading.Thread(
                        target=self._run_slash_desktop_command,
                        args=(session_id, content, chosen_engine, model or self.active_model),
                        name="agy-desktop-cmd",
                        daemon=True,
                    ).start()
                    return user_msg

                if self.pilot.desktop_commander.is_gui_automation_request(content):
                    route_res = self.pilot.desktop_commander.route(
                        content,
                        game_blocklist=self.config.dispatcher.game_blocklist,
                        workspace_dir=self._effective_workspace_dir(),
                        mcp_enabled=self.mcp_enabled,
                        execute_fast=False,
                    )
                    if route_res.route == "confirm_required":
                        self.request_action_confirmation(
                            raw_transcript=content,
                            route_res=route_res,
                            session_id=session_id,
                            source=source,
                            skip_user_msg=True,
                        )
                        return user_msg
                    if route_res.route == "gui_handoff":
                        gui_prompt = self._append_screenshot_paths(
                            route_res.handoff_prompt, attached_ids
                        )
                        threading.Thread(
                            target=self.handle_gui_handoff,
                            kwargs={
                                "raw_transcript": content,
                                "handoff_prompt": gui_prompt,
                                "desktop_context": route_res.desktop_context,
                                "session_id": session_id,
                                "source": source,
                                "skip_user_msg": True,
                            },
                            name="agy-gui-handoff",
                            daemon=True,
                        ).start()
                        return user_msg

        if chosen_engine == "antigravity":
            ag_prompt = self._build_antigravity_prompt(content, attached_ids)
            if self._should_use_antigravity_cli():
                threading.Thread(
                    target=self._run_antigravity_cli_stream,
                    args=(session_id, ag_prompt),
                    name="agy-cli-stream",
                    daemon=True,
                ).start()
            else:
                threading.Thread(
                    target=self._run_antigravity_bridge,
                    args=(session_id, ag_prompt),
                    name="agy-bridge-dispatch",
                    daemon=True,
                ).start()
        else:
            threading.Thread(
                target=self._run_lm_studio_stream,
                args=(session_id, model or self.active_model, attached_ids),
                name="agy-lm-stream",
                daemon=True,
            ).start()

        return user_msg

    def _run_slash_desktop_command(
        self,
        session_id: str,
        content: str,
        chosen_engine: str,
        model: str,
    ) -> None:
        started = time.perf_counter()
        route_res = self.pilot.desktop_commander.route(
            content,
            game_blocklist=self.config.dispatcher.game_blocklist,
        )
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        if route_res.route == "fast_path" and route_res.fast_result is not None:
            res = route_res.fast_result
            self.on_pilot_status("IDLE", f"Desktop: {res.summary[:56]}")
            sys_msg = self.store.add_message(
                session_id=session_id,
                role="system",
                content=f"Desktop Commander: {res.summary}",
                source="desktop_commander",
                elapsed_ms=elapsed_ms,
            )
            self.broadcast({"type": "chat_message", "session_id": session_id, "message": sys_msg})
            self.broadcast(
                {"type": "session_updated", "session": self.store.get_session(session_id)}
            )
            if self.auto_read_tts and res.summary:
                self.speaking_message_id = sys_msg["id"]
                self.pilot.tts.speak(res.summary)
            return

        if route_res.route == "confirm_required":
            self.request_action_confirmation(
                raw_transcript=content,
                route_res=route_res,
                session_id=session_id,
                skip_user_msg=True,
            )
            return

        if route_res.route == "gui_handoff":
            self.handle_gui_handoff(
                raw_transcript=content,
                handoff_prompt=route_res.handoff_prompt,
                desktop_context=route_res.desktop_context,
                session_id=session_id,
                skip_user_msg=True,
            )
            return

        # Fall through cleanly to selected chat engine for non-desktop slash commands (e.g. /plan)
        if chosen_engine == "antigravity":
            if self._should_use_antigravity_cli():
                self._run_antigravity_cli_stream(session_id, content)
            else:
                self._run_antigravity_bridge(session_id, content)
        else:
            self._run_lm_studio_stream(session_id, model)

    def _run_antigravity_cli_stream(
        self,
        session_id: str,
        content: str,
        is_gui_handoff: bool = False,
    ) -> None:
        """Stream response directly from local agy/antigravity CLI subprocess into chat + TTS."""
        cancel_event = self._begin_generation()
        started = time.perf_counter()
        first_token_ms = 0.0
        cli_info = getattr(self.antigravity_runner, "cli_info", None)
        cli_name = cli_info.name if cli_info is not None else "agy"
        workspace = self._effective_workspace_dir()

        self.on_pilot_status("THINKING", f"Running {cli_name} in {workspace.name}...")
        self.broadcast(
            {
                "type": "chat_stream_start",
                "session_id": session_id,
                "model": f"antigravity:{cli_name}",
            }
        )

        tts_gen = self.progressive_tts.begin_utterance() if self.auto_read_tts else -1
        sentence_buf = SentenceStreamBuffer()
        collected: list[str] = []
        error_text: str | None = None

        try:
            for chunk in self.antigravity_runner.stream_prompt(
                prompt=content,
                workspace_dir=workspace,
                cancel_event=cancel_event,
                auto_mode=is_gui_handoff,
            ):
                if cancel_event.is_set():
                    break
                if first_token_ms == 0.0:
                    first_token_ms = (time.perf_counter() - started) * 1000.0
                collected.append(chunk)
                self.broadcast(
                    {
                        "type": "chat_stream_delta",
                        "session_id": session_id,
                        "delta": chunk,
                    }
                )
                if self.auto_read_tts and tts_gen >= 0:
                    for completed in sentence_buf.push(chunk):
                        self.progressive_tts.enqueue(tts_gen, completed)
        except Exception as exc:
            error_text = f"Antigravity CLI error: {exc}"
            logger.warning("Antigravity CLI stream failed: %s", exc)
        finally:
            self._finish_generation(cancel_event)
            if is_gui_handoff:
                self._set_gui_progress(False, "")

        if self.auto_read_tts and tts_gen >= 0 and not cancel_event.is_set():
            tail = sentence_buf.flush()
            if tail:
                self.progressive_tts.enqueue(tts_gen, tail)

        elapsed_ms = (time.perf_counter() - started) * 1000.0
        final_content = "".join(collected).strip()
        if not final_content:
            final_content = error_text or (
                "[Stopped by user]" if cancel_event.is_set() else "[Empty response]"
            )

        msg = self.store.add_message(
            session_id=session_id,
            role="assistant",
            content=final_content,
            source=f"antigravity_cli:{cli_name}",
            elapsed_ms=elapsed_ms,
        )
        self.broadcast(
            {
                "type": "chat_stream_done",
                "session_id": session_id,
                "message": msg,
                "cancelled": cancel_event.is_set(),
                "error": error_text,
            }
        )
        self.broadcast({"type": "session_updated", "session": self.store.get_session(session_id)})
        self.record_turn_metric(
            {
                "route_tier": "gui_handoff" if is_gui_handoff else "chat",
                "llm_first_token_ms": round(first_token_ms, 1),
                "total_turn_ms": round(elapsed_ms, 1),
            }
        )
        if not cancel_event.is_set():
            self.on_pilot_status("IDLE", f"Ready ({self.pilot.stt.backend_label})")

    def _run_antigravity_bridge(
        self,
        session_id: str,
        content: str,
        is_gui_handoff: bool = False,
    ) -> None:
        started = time.perf_counter()
        try:
            if self._focus_window_fn is not None:
                focused = self._focus_window_fn()
                if focused is not None:
                    time.sleep(0.08)
            result = self.pilot.dispatcher.dispatch(content)
            elapsed_ms = (time.perf_counter() - started) * 1000.0

            status_text = (
                f"Dispatched to Antigravity ({result.status})"
                if result.status in {"PASTED", "SENT"}
                else f"Antigravity Bridge: {result.status} ({result.reason})"
            )
            if result.status in {"PASTED", "SENT"}:
                self.on_pilot_status("IDLE", f"{result.status}: {content[:44]}")
            elif result.status == "CANCELLED":
                self.on_pilot_status("IDLE", "Cancelled auto-send")

            sys_msg = self.store.add_message(
                session_id=session_id,
                role="system",
                content=status_text,
                source="antigravity_bridge",
                elapsed_ms=elapsed_ms,
            )
            self.broadcast({"type": "chat_message", "session_id": session_id, "message": sys_msg})
        finally:
            if is_gui_handoff:
                self._set_gui_progress(False, "")

    def _run_lm_studio_stream(
        self,
        session_id: str,
        model: str,
        image_ids: list[str] | None = None,
    ) -> None:
        cancel_event = self._begin_generation()
        started = time.perf_counter()
        self.on_pilot_status("THINKING", f"Streaming from {model}...")

        history = self.store.get_messages(session_id, limit=40)
        latest_query = ""
        for item in reversed(history):
            if item["role"] == "user":
                latest_query = str(item.get("content") or "")
                break
        sys_prompt = (
            "You are agy-voice-pilot, a concise, accurate Windows coding assistant. "
            "Answer clearly in the user's language (Vietnamese or English)."
        )
        mem_block = self._memory_block_for_query(latest_query)
        if mem_block:
            sys_prompt = f"{sys_prompt}\n\n{mem_block}"
        api_messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": sys_prompt,
            }
        ]
        user_items = [item for item in history if item["role"] in {"user", "assistant"}]
        for idx, item in enumerate(user_items):
            content_val: Any = item["content"]
            # Attach OpenAI multimodal image_url payloads to the latest user turn
            if image_ids and idx == len(user_items) - 1 and item["role"] == "user":
                data_urls: list[str] = []
                for cid in image_ids:
                    try:
                        loaded = self.read_vision_capture(cid)
                        if loaded is not None:
                            raw_bytes, mime, _path = loaded
                            data_urls.append(encode_image_data_url(raw_bytes, mime))
                    except ValueError:
                        pass
                if data_urls:
                    clean_text = re.sub(
                        r"\n*!\[screenshot\]\(/api/vision/[^)]+\)", "", str(content_val)
                    ).strip()
                    content_val = build_multimodal_user_content(
                        clean_text or "Describe this image.", data_urls
                    )
            api_messages.append({"role": item["role"], "content": content_val})

        self.broadcast(
            {
                "type": "chat_stream_start",
                "session_id": session_id,
                "model": model,
            }
        )

        tts_gen = self.progressive_tts.begin_utterance() if self.auto_read_tts else -1
        sentence_buf = SentenceStreamBuffer()
        collected: list[str] = []
        error_text: str | None = None
        lm_unreachable = False
        first_token_ms = 0.0

        try:
            for token in stream_chat_completion(
                base_url=self.config.post_process.base_url,
                model=model,
                messages=api_messages,
                temperature=0.4,
                max_tokens=max(512, int(self.config.post_process.max_tokens) * 4),
                reasoning_effort=self.config.post_process.reasoning_effort,
                timeout_sec=60.0,
                cancel_event=cancel_event,
                opener_fn=self._llm_opener_fn,
            ):
                if cancel_event.is_set():
                    break
                if first_token_ms == 0.0:
                    first_token_ms = (time.perf_counter() - started) * 1000.0
                collected.append(token)
                self.broadcast(
                    {
                        "type": "chat_stream_delta",
                        "session_id": session_id,
                        "delta": token,
                    }
                )
                if self.auto_read_tts and tts_gen >= 0:
                    for completed in sentence_buf.push(token):
                        self.progressive_tts.enqueue(tts_gen, completed)
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as exc:
            error_text = f"LM Studio error: {exc}"
            with self._lock:
                self.lm_studio_online = False
                self.lm_studio_error = str(exc)
            self.broadcast(
                {
                    "type": "lm_studio_status",
                    "online": False,
                    "error": str(exc),
                    "models": list(self.available_models),
                    "active_model": self.active_model,
                }
            )
            if not collected and not cancel_event.is_set():
                lm_unreachable = True
            logger.warning("LM Studio unreachable (%s) — checking Antigravity fallback", exc)
        except Exception as exc:
            error_text = f"LM Studio error: {exc}"
            logger.warning("LM Studio stream failed: %s", exc)
        finally:
            if collected:
                with self._lock:
                    self.lm_studio_online = True
                    self.lm_studio_error = None
            self._finish_generation(cancel_event)

        # Seamless auto-failover to Antigravity when Local AI (LM Studio) is not running
        if lm_unreachable:
            clean_query = re.sub(
                r"\n*!\[screenshot\]\(/api/vision/[^)]+\)", "", latest_query
            ).strip()
            self.broadcast(
                {
                    "type": "toast",
                    "message": "Local AI (LM Studio) offline — auto-routing directly to Antigravity",
                }
            )
            fallback_msg = self.store.add_message(
                session_id=session_id,
                role="system",
                content="Local AI (LM Studio) is offline — automatically routing directly to Antigravity.",
                source="antigravity_fallback",
            )
            self.broadcast(
                {"type": "chat_message", "session_id": session_id, "message": fallback_msg}
            )
            self.broadcast(
                {
                    "type": "chat_stream_done",
                    "session_id": session_id,
                    "message": None,
                    "cancelled": False,
                    "error": None,
                }
            )

            # Check if this is an on-screen gesture / GUI task -> hand off with windows-mcp snapshot
            if (
                clean_query
                and hasattr(self.pilot, "desktop_commander")
                and self.pilot.desktop_commander.config.enabled
                and self.pilot.desktop_commander.is_gui_automation_request(clean_query)
            ):
                route_res = self.pilot.desktop_commander.route(
                    clean_query,
                    game_blocklist=self.config.dispatcher.game_blocklist,
                    workspace_dir=self._effective_workspace_dir(),
                    mcp_enabled=self.mcp_enabled,
                    execute_fast=False,
                )
                gui_prompt = self._append_screenshot_paths(
                    route_res.handoff_prompt or clean_query, image_ids
                )
                self.handle_gui_handoff(
                    raw_transcript=clean_query,
                    handoff_prompt=gui_prompt,
                    desktop_context=route_res.desktop_context,
                    session_id=session_id,
                    skip_user_msg=True,
                )
                return

            ag_prompt = self._build_antigravity_prompt(clean_query or latest_query, image_ids)
            if self._should_use_antigravity_cli():
                self._run_antigravity_cli_stream(session_id, ag_prompt, False)
            else:
                self._run_antigravity_bridge(session_id, ag_prompt, False)
            return

        if self.auto_read_tts and tts_gen >= 0 and not cancel_event.is_set():
            tail = sentence_buf.flush()
            if tail:
                self.progressive_tts.enqueue(tts_gen, tail)

        elapsed_ms = (time.perf_counter() - started) * 1000.0
        final_content = "".join(collected).strip()
        if not final_content:
            final_content = error_text or (
                "[Stopped by user]" if cancel_event.is_set() else "[Empty response]"
            )

        msg = self.store.add_message(
            session_id=session_id,
            role="assistant",
            content=final_content,
            source=f"lm_studio:{model}",
            elapsed_ms=elapsed_ms,
        )
        self.broadcast(
            {
                "type": "chat_stream_done",
                "session_id": session_id,
                "message": msg,
                "cancelled": cancel_event.is_set(),
                "error": error_text,
            }
        )
        self.broadcast({"type": "session_updated", "session": self.store.get_session(session_id)})
        self.record_turn_metric(
            {
                "route_tier": "chat",
                "llm_first_token_ms": round(first_token_ms, 1),
                "total_turn_ms": round(elapsed_ms, 1),
            }
        )
        if not cancel_event.is_set():
            self.on_pilot_status("IDLE", f"Ready ({self.pilot.stt.backend_label})")

    def add_glossary_term(self, term: str) -> list[str]:
        """Add a custom technical term into post_process.glossary atomically and reload."""
        cleaned = term.strip()
        if not cleaned:
            raise ValueError("Glossary term cannot be empty")
        current = list(self.config.post_process.glossary)
        if not any(t.lower() == cleaned.lower() for t in current):
            current.append(cleaned)
            self.apply_config_patch({"post_process": {"glossary": current}})
            if hasattr(self.pilot.stt, "_glossary_cache"):
                self.pilot.stt._glossary_cache.invalidate()
        return list(self.config.post_process.glossary)

    def read_recent_logs(self, tail: int = 200) -> list[str]:
        log_path = self.config.paths.temp_dir / "agy-voice-pilot.log"
        if not log_path.is_file():
            return []
        try:
            lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            return lines[-max(1, min(1000, int(tail))) :]
        except OSError:
            return []

    def handle_ws_command(self, cmd: dict[str, Any]) -> None:
        action = str(cmd.get("action") or cmd.get("type") or "").strip().lower()
        if not action:
            return

        if action == "start_recording":
            self.pilot.handle_push_to_talk_press()
        elif action == "stop_recording":
            self.pilot.handle_push_to_talk_release()
        elif action == "cancel_countdown":
            self.pilot.dispatcher.cancel_pending()
            if hasattr(self.pilot, "desktop_commander"):
                self.pilot.desktop_commander.cancel_pending()
            self.on_pilot_status("IDLE", "Cancelled pending action (Esc)")
        elif action == "emergency_stop":
            self.pilot.emergency_stop.trigger(source="web_ui_button")
        elif action == "cancel_generation":
            self.cancel_generation()
        elif action == "stop_tts":
            self.progressive_tts.cancel()
        elif action == "speak_message":
            text = str(cmd.get("text") or "").strip()
            msg_id = cmd.get("message_id")
            if text:
                self.progressive_tts.cancel()
                self.speaking_message_id = int(msg_id) if msg_id is not None else None
                self.pilot.tts.speak(text)
        elif action == "toggle_mode":
            new_mode = self.pilot.toggle_mode()
            self.on_pilot_mode_change(new_mode)
        elif action == "set_mode":
            mode = str(cmd.get("mode") or "SAFE_PASTE").upper()
            self.pilot.dispatcher.set_mode("AUTO_SEND" if mode == "AUTO_SEND" else "SAFE_PASTE")
            self.on_pilot_mode_change(self.pilot.dispatcher.mode)
        elif action == "toggle_voice_guard":
            enabled = self.pilot.toggle_voice_guard()
            self.on_pilot_voice_guard_change(enabled)
        elif action == "toggle_mcp":
            desired = cmd.get("enable")
            threading.Thread(
                target=lambda: self.toggle_mcp(None if desired is None else bool(desired)),
                name="agy-mcp-toggle",
                daemon=True,
            ).start()
        elif action == "enable_mcp_and_retry":
            sid = str(cmd.get("session_id") or self.get_or_create_active_session_id())
            handoff_prompt = str(cmd.get("handoff_prompt") or "").strip()
            original = str(cmd.get("content") or "").strip()

            def _enable_and_retry() -> None:
                try:
                    res = self.toggle_mcp(enable=True)
                    if res.get("enabled"):
                        prompt_to_send = handoff_prompt or original
                        if prompt_to_send:
                            self._dispatch_gui_handoff_to_antigravity(
                                session_id=sid,
                                handoff_prompt=prompt_to_send,
                            )
                except Exception as exc:
                    self.on_pilot_status("BLOCKED", f"Enable MCP failed: {exc}")

            threading.Thread(target=_enable_and_retry, name="agy-mcp-retry", daemon=True).start()
        elif action == "toggle_auto_read":
            with self._lock:
                self.auto_read_tts = not self.auto_read_tts
                val = self.auto_read_tts
            if not val:
                self.progressive_tts.cancel()
            self.broadcast({"type": "auto_read_tts", "enabled": val})
        elif action == "toggle_hands_free":
            desired = cmd.get("enabled")
            cur = bool(getattr(getattr(self.pilot, "hands_free", None), "is_active", False))
            target = (not cur) if desired is None else bool(desired)
            try:
                self.pilot.set_hands_free(target)
            except Exception as exc:
                msg = f"Microphone unavailable or permission denied: {exc}"
                self.on_pilot_status("BLOCKED", f"Hands-Free mic error: {exc}")
                self.broadcast(
                    {
                        "type": "service_notice",
                        "kind": "mic_error",
                        "level": "warning",
                        "title": "Hands-Free Microphone Unavailable",
                        "message": msg,
                    }
                )
        elif action == "toggle_barge_in":
            desired = cmd.get("enabled")
            target = (
                not bool(self.config.call_mode.barge_in_enabled)
                if desired is None
                else bool(desired)
            )
            self.pilot.set_barge_in(target)
        elif action == "set_avatar_style":
            style = str(cmd.get("avatar_style") or "").strip().lower()
            if style in {"mascot", "orb", "pngtuber"}:
                self.apply_config_patch({"call_mode": {"avatar_style": style}})
        elif action == "confirm_action":
            cid = str(cmd.get("confirm_id") or "").strip()
            choice = str(cmd.get("choice") or "cancel").strip().lower()
            if cid:
                threading.Thread(
                    target=self.resolve_confirmation,
                    args=(cid, choice),
                    name="agy-confirm-action",
                    daemon=True,
                ).start()
        elif action == "set_engine":
            eng = str(cmd.get("engine") or "antigravity").lower()
            if eng in {"lm_studio", "antigravity"}:
                with self._lock:
                    self.active_engine = eng
                sid = str(cmd.get("session_id") or self.get_or_create_active_session_id())
                self.store.update_session_mode(sid, eng)
                self.broadcast(self.get_state_snapshot())
        elif action == "set_antigravity_mode":
            ag_mode = str(cmd.get("antigravity_mode") or "cli").lower()
            if ag_mode in {"cli", "window_bridge"}:
                with self._lock:
                    self.antigravity_mode = ag_mode
                self.broadcast(self.get_state_snapshot())
        elif action == "set_model":
            model = str(cmd.get("model") or "").strip()
            if model:
                with self._lock:
                    self.active_model = model
                self.broadcast(self.get_state_snapshot())
        elif action == "switch_workspace_profile":
            profile = str(cmd.get("profile") or "").strip()
            if profile:
                try:
                    self.switch_workspace_profile(profile)
                except KeyError as exc:
                    self.on_pilot_status("BLOCKED", str(exc))
        elif action == "set_active_session":
            sid = str(cmd.get("session_id") or "").strip()
            if sid and self.store.get_session(sid) is not None:
                with self._lock:
                    self.active_session_id = sid
        elif action == "send_message":
            sid = str(cmd.get("session_id") or self.get_or_create_active_session_id())
            content = str(cmd.get("content") or "").strip()
            if content:
                self.send_user_message_async(
                    session_id=sid,
                    content=content,
                    engine=cmd.get("engine"),
                    model=cmd.get("model"),
                    raw_transcript=str(cmd.get("raw_transcript") or ""),
                    source=str(cmd.get("source") or "text"),
                )
        elif action == "run_macro":
            trigger = str(cmd.get("trigger") or "").strip()
            sid = str(cmd.get("session_id") or self.get_or_create_active_session_id())
            self.run_macro(
                trigger=trigger, session_id=sid, engine=cmd.get("engine"), model=cmd.get("model")
            )
        elif action == "redispatch_antigravity":
            content = str(cmd.get("content") or "").strip()
            sid = str(cmd.get("session_id") or self.get_or_create_active_session_id())
            if content:
                threading.Thread(
                    target=self._run_antigravity_bridge,
                    args=(sid, content),
                    name="agy-redispatch",
                    daemon=True,
                ).start()

    def run_macro(
        self,
        trigger: str,
        session_id: str | None = None,
        engine: str | None = None,
        model: str | None = None,
    ) -> dict[str, Any] | None:
        """Expand a configured macro or prompts/*.md file and send into the active session."""
        sid = session_id or self.get_or_create_active_session_id()
        prompts = self.list_prompts_and_macros()
        norm = trigger.strip().lower()
        selected_text: str | None = None
        for item in prompts:
            if item["trigger"].strip().lower() == norm or item["label"].strip().lower() == norm:
                selected_text = item["content"]
                break

        if selected_text is None:
            match = self.pilot.voice_macro_router.match(trigger)
            if match is not None and match.action == "expand_prompt":
                selected_text = match.payload

        if not selected_text:
            return None

        return self.send_user_message_async(
            session_id=sid,
            content=selected_text,
            engine=engine,
            model=model,
            source=f"macro:{trigger}",
        )


def _is_allowed_local_origin(origin: str | None) -> bool:
    if not origin:
        return True
    parsed = urlparse(origin)
    return parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost"}


def _is_allowed_local_host(host: str | None) -> bool:
    if not host:
        return True
    raw = host.strip().lower()
    if raw.startswith("[::1]"):
        return True
    hostname = raw.split(":", 1)[0]
    return hostname in {"127.0.0.1", "localhost", "testserver"}


def _is_allowed_local_request(headers: Any) -> bool:
    origin = headers.get("origin")
    if not _is_allowed_local_origin(origin):
        return False
    fetch_site = str(headers.get("sec-fetch-site") or "").strip().lower()
    if fetch_site == "cross-site":
        return False
    host = headers.get("host")
    if not _is_allowed_local_host(host):
        return False
    return True


_HTML_CSP = (
    "default-src 'self'; "
    "img-src 'self' data: blob:; "
    "media-src 'self' blob:; "
    "connect-src 'self' ws://127.0.0.1:* ws://localhost:*; "
    "style-src 'self' 'unsafe-inline'; "
    "script-src 'self'; "
    "object-src 'none'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'"
)


def create_app(controller: VoiceChatbotController) -> FastAPI:
    """Create the localhost-only FastAPI application wired to `controller`."""

    @asynccontextmanager
    async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
        controller.bind_loop(asyncio.get_running_loop())
        controller.start_log_tailer()
        try:
            yield
        finally:
            controller.shutdown()

    app = FastAPI(
        title="agy-voice-pilot",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=_lifespan,
    )
    app.state.controller = controller

    @app.middleware("http")
    async def security_headers_middleware(request: Request, call_next: Callable[..., Any]) -> Response:
        if not _is_allowed_local_host(request.headers.get("host")):
            return PlainTextResponse("Forbidden host", status_code=403)
        response: Response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        path = request.url.path
        if path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        elif path == "/":
            response.headers["Cache-Control"] = "no-store"
            response.headers["Content-Security-Policy"] = _HTML_CSP
        return response

    def require_auth(
        request: Request,
        x_agy_token: str | None = Header(default=None, alias="X-Agy-Token"),
        token: str | None = Query(default=None),
    ) -> None:
        if not _is_allowed_local_request(request.headers):
            raise HTTPException(status_code=403, detail="Cross-origin access forbidden")
        provided = x_agy_token or token or ""
        if not provided or not secrets.compare_digest(provided, controller.auth_token):
            raise HTTPException(status_code=401, detail="Invalid or missing session token")

    # ---- Health (public minimal probe) ----

    @app.get("/api/health")
    async def api_health() -> dict[str, Any]:
        hf = getattr(controller.pilot, "hands_free", None)
        return {
            "status": "ok",
            "version": __version__,
            "stt_backend": controller.pilot.stt.backend_label,
            "noise_floor_rms": round(float(getattr(hf, "noise_floor_rms", 0.0)), 4)
            if hf is not None
            else 0.0,
            "effective_threshold": round(float(getattr(hf, "effective_threshold", 0.025)), 4)
            if hf is not None
            else 0.025,
        }

    # ---- Static Desktop UI ----

    @app.get("/", response_class=HTMLResponse)
    async def index_page() -> HTMLResponse:
        index_path = WEB_UI_DIR / "index.html"
        if not index_path.is_file():
            raise HTTPException(status_code=404, detail="Desktop UI assets not found")
        return HTMLResponse(index_path.read_text(encoding="utf-8"))

    @app.get("/static/{filename}")
    async def static_asset(filename: str) -> FileResponse:
        if "/" in filename or "\\" in filename or ".." in filename:
            raise HTTPException(status_code=400, detail="Invalid asset filename")
        asset = (WEB_UI_DIR / filename).resolve()
        try:
            asset.relative_to(WEB_UI_DIR.resolve())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid asset path") from exc
        if not asset.is_file():
            raise HTTPException(status_code=404, detail="Asset not found")
        media_type = None
        if asset.suffix == ".css":
            media_type = "text/css; charset=utf-8"
        elif asset.suffix == ".js":
            media_type = "application/javascript; charset=utf-8"
        return FileResponse(
            asset,
            media_type=media_type,
            headers={"Cache-Control": "no-cache"},
        )

    # ---- Authenticated State, Models, Prompts & Logs ----

    @app.get("/api/state", dependencies=[Depends(require_auth)])
    async def api_state() -> dict[str, Any]:
        return controller.get_state_snapshot()

    @app.get("/api/models", dependencies=[Depends(require_auth)])
    async def api_models() -> dict[str, Any]:
        models = await asyncio.to_thread(controller.refresh_models)
        return {
            "models": models,
            "active_model": controller.active_model,
            "lm_studio_online": controller.lm_studio_online,
            "lm_studio_error": controller.lm_studio_error,
            "lm_studio_latency_ms": controller.lm_studio_latency_ms,
        }

    @app.get("/api/prompts", dependencies=[Depends(require_auth)])
    async def api_prompts() -> dict[str, Any]:
        return {"items": controller.list_prompts_and_macros()}

    @app.get("/api/bridge-rules", dependencies=[Depends(require_auth)])
    async def api_bridge_rules() -> dict[str, str]:
        return controller.get_bridge_rules()

    @app.get("/api/audio-devices", dependencies=[Depends(require_auth)])
    async def api_audio_devices() -> dict[str, Any]:
        devices = await asyncio.to_thread(controller.list_audio_devices)
        return {
            "devices": devices,
            "selected": controller.config.stt.input_device,
        }

    @app.get("/api/mcp/status", dependencies=[Depends(require_auth)])
    async def api_mcp_status() -> dict[str, Any]:
        return await asyncio.to_thread(controller.get_mcp_status)

    @app.post("/api/mcp/toggle", dependencies=[Depends(require_auth)])
    async def api_mcp_toggle(body: McpToggleRequest | None = None) -> dict[str, Any]:
        desired = body.enable if body is not None else None
        try:
            return await asyncio.to_thread(controller.toggle_mcp, desired)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    # ---- Authenticated Call Mode (Hands-Free + Custom PNGTuber Avatars) ----

    @app.post("/api/commander/confirm", dependencies=[Depends(require_auth)])
    async def api_commander_confirm(body: ConfirmActionRequest) -> dict[str, Any]:
        return await asyncio.to_thread(
            controller.resolve_confirmation, body.confirm_id, body.choice
        )

    @app.get("/api/metrics", dependencies=[Depends(require_auth)])
    async def api_metrics() -> dict[str, Any]:
        hf = getattr(controller.pilot, "hands_free", None)
        return {
            "turns": controller.get_turn_metrics(),
            "noise_floor_rms": round(float(getattr(hf, "noise_floor_rms", 0.0)), 4)
            if hf is not None
            else 0.0,
            "effective_threshold": round(float(getattr(hf, "effective_threshold", 0.025)), 4)
            if hf is not None
            else 0.025,
        }

    @app.post("/api/glossary/add", dependencies=[Depends(require_auth)])
    async def api_glossary_add(body: GlossaryAddRequest) -> dict[str, Any]:
        try:
            glossary = controller.add_glossary_term(body.term)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"glossary": glossary, "added": body.term.strip()}

    @app.post("/api/call/hands-free", dependencies=[Depends(require_auth)])
    async def api_call_hands_free(body: HandsFreeRequest | None = None) -> dict[str, Any]:
        if body is not None and body.barge_in is not None:
            controller.pilot.set_barge_in(bool(body.barge_in))
        if body is None or body.enabled is not None:
            cur = bool(getattr(getattr(controller.pilot, "hands_free", None), "is_active", False))
            target = (not cur) if (body is None or body.enabled is None) else bool(body.enabled)
            try:
                await asyncio.to_thread(controller.pilot.set_hands_free, target)
            except Exception as exc:
                msg = f"Microphone unavailable or permission denied: {exc}"
                controller.broadcast(
                    {
                        "type": "service_notice",
                        "kind": "mic_error",
                        "level": "warning",
                        "title": "Hands-Free Microphone Unavailable",
                        "message": msg,
                    }
                )
                raise HTTPException(status_code=503, detail=msg) from exc
        return {
            "hands_free": bool(
                getattr(getattr(controller.pilot, "hands_free", None), "is_active", False)
            ),
            "barge_in": bool(controller.config.call_mode.barge_in_enabled),
            "avatar_style": controller.config.call_mode.avatar_style,
        }

    @app.get("/api/avatar/status", dependencies=[Depends(require_auth)])
    async def api_avatar_status() -> dict[str, Any]:
        return controller.get_avatar_status()

    @app.post("/api/avatar/{state}", dependencies=[Depends(require_auth)])
    async def api_avatar_upload(state: str, request: Request) -> dict[str, Any]:
        raw = await request.body()
        try:
            return controller.save_avatar_image(state.strip().lower(), raw)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/avatar/{state}", dependencies=[Depends(require_auth)])
    async def api_avatar_get(state: str) -> Response:
        try:
            result = controller.read_avatar_image(state.strip().lower())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if result is None:
            raise HTTPException(status_code=404, detail=f"Avatar state '{state}' not uploaded")
        data, mime = result
        return Response(content=data, media_type=mime, headers={"Cache-Control": "no-store"})

    @app.delete("/api/avatar/{state}", dependencies=[Depends(require_auth)])
    async def api_avatar_delete(state: str) -> dict[str, Any]:
        try:
            deleted = controller.delete_avatar_image(state.strip().lower())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"deleted": deleted, "state": state.strip().lower()}

    # ---- Authenticated Screen Vision Capture & Image Upload ----

    @app.post("/api/vision/capture", dependencies=[Depends(require_auth)])
    async def api_vision_capture(body: VisionCaptureRequest | None = None) -> dict[str, Any]:
        req_mode = body.mode if body is not None else "active_window"
        req_edge = body.max_edge if body is not None else 1280
        try:
            return await asyncio.to_thread(controller.capture_screen, req_mode, req_edge)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Screen capture failed: {exc}") from exc

    @app.post("/api/vision/upload", dependencies=[Depends(require_auth)])
    async def api_vision_upload(request: Request) -> dict[str, Any]:
        raw = await request.body()
        try:
            return controller.save_uploaded_capture(raw)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/vision/{capture_id}", dependencies=[Depends(require_auth)])
    async def api_vision_get(capture_id: str) -> Response:
        try:
            found = controller.read_vision_capture(capture_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if found is None:
            raise HTTPException(status_code=404, detail="Capture not found")
        data, mime, _path = found
        return Response(content=data, media_type=mime, headers={"Cache-Control": "no-store"})

    # ---- Authenticated Companion Memory & Workspace Profiles ----

    @app.get("/api/memories", dependencies=[Depends(require_auth)])
    async def api_list_memories(
        category: str = Query(default=""),
        q: str = Query(default=""),
    ) -> dict[str, Any]:
        return {
            "memories": controller.memory_store.list_memories(category=category, query=q),
            "enabled": bool(controller.config.memory.enabled),
        }

    @app.post("/api/memories", dependencies=[Depends(require_auth)])
    async def api_create_memory(body: MemoryCreateRequest) -> dict[str, Any]:
        try:
            created = controller.memory_store.add_memory(
                content=body.content,
                category=body.category,
                pinned=body.pinned,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        controller.broadcast({"type": "memories_updated", "memory": created})
        return {"memory": created}

    @app.patch("/api/memories/{memory_id}", dependencies=[Depends(require_auth)])
    async def api_update_memory(memory_id: int, body: MemoryUpdateRequest) -> dict[str, Any]:
        try:
            updated = controller.memory_store.update_memory(
                memory_id=memory_id,
                content=body.content,
                category=body.category,
                pinned=body.pinned,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if updated is None:
            raise HTTPException(status_code=404, detail="Memory not found")
        controller.broadcast({"type": "memories_updated", "memory": updated})
        return {"memory": updated}

    @app.get("/api/memories/export", dependencies=[Depends(require_auth)])
    async def api_export_memories() -> Response:
        payload = controller.memory_store.export_memories_payload()
        raw_json = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
        return Response(
            content=raw_json.encode("utf-8"),
            media_type="application/json; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="agy-memories-backup.json"',
                "Cache-Control": "no-store",
            },
        )

    @app.delete("/api/memories", dependencies=[Depends(require_auth)])
    async def api_clear_memories() -> dict[str, Any]:
        deleted_count = controller.memory_store.clear_memories()
        controller.broadcast(
            {"type": "memories_updated", "cleared": True, "deleted_count": deleted_count}
        )
        return {"cleared": True, "deleted_count": deleted_count}

    @app.delete("/api/memories/{memory_id}", dependencies=[Depends(require_auth)])
    async def api_delete_memory(memory_id: int) -> dict[str, Any]:
        deleted = controller.memory_store.delete_memory(memory_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Memory not found")
        controller.broadcast({"type": "memories_updated", "deleted_id": memory_id})
        return {"deleted": True, "id": memory_id}

    @app.post("/api/workspace/profile", dependencies=[Depends(require_auth)])
    async def api_switch_workspace_profile(body: WorkspaceProfileSwitchRequest) -> dict[str, Any]:
        try:
            return controller.switch_workspace_profile(body.profile)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    # ---- Authenticated Voice Audio Replay & Discovered Desktop Apps ----

    @app.get("/api/audio/replay/{turn_id}", dependencies=[Depends(require_auth)])
    async def api_audio_replay(turn_id: str) -> Response:
        try:
            wav_bytes = controller.get_voice_audio(turn_id.strip())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if wav_bytes is None:
            raise HTTPException(status_code=404, detail="Audio clip not found or evicted")
        return Response(
            content=wav_bytes,
            media_type="audio/wav",
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/desktop/apps", dependencies=[Depends(require_auth)])
    async def api_desktop_apps() -> dict[str, Any]:
        return {"apps": controller.list_discovered_desktop_apps()}

    @app.get("/api/logs", dependencies=[Depends(require_auth)])
    async def api_logs(tail: int = Query(default=200, ge=1, le=1000)) -> dict[str, Any]:
        return {"lines": controller.read_recent_logs(tail=tail)}

    # ---- Authenticated Chat Sessions CRUD & Export ----

    @app.get("/api/sessions", dependencies=[Depends(require_auth)])
    async def api_list_sessions(q: str = Query(default="")) -> dict[str, Any]:
        return {"sessions": controller.store.list_sessions(query=q)}

    @app.post("/api/sessions", dependencies=[Depends(require_auth)])
    async def api_create_session(body: SessionCreateRequest) -> dict[str, Any]:
        session = controller.store.create_session(title=body.title, mode=body.mode)
        controller.active_session_id = session["id"]
        controller.active_engine = session["mode"]
        controller.broadcast({"type": "session_updated", "session": session})
        return {"session": session}

    @app.patch("/api/sessions/{session_id}", dependencies=[Depends(require_auth)])
    async def api_update_session(session_id: str, body: SessionUpdateRequest) -> dict[str, Any]:
        session = controller.store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        try:
            if body.title is not None:
                session = controller.store.rename_session(session_id, body.title)
            if body.mode is not None:
                session = controller.store.update_session_mode(session_id, body.mode)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        controller.broadcast({"type": "session_updated", "session": session})
        return {"session": session}

    @app.delete("/api/sessions/{session_id}", dependencies=[Depends(require_auth)])
    async def api_delete_session(session_id: str) -> dict[str, Any]:
        deleted = controller.store.delete_session(session_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Session not found")
        if controller.active_session_id == session_id:
            controller.active_session_id = controller._ensure_initial_session()
        controller.broadcast({"type": "session_deleted", "session_id": session_id})
        return {"deleted": True, "active_session_id": controller.active_session_id}

    @app.get("/api/sessions/{session_id}/messages", dependencies=[Depends(require_auth)])
    async def api_get_messages(session_id: str) -> dict[str, Any]:
        session = controller.store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        controller.active_session_id = session_id
        return {"session": session, "messages": controller.store.get_messages(session_id)}

    @app.post("/api/sessions/{session_id}/messages", dependencies=[Depends(require_auth)])
    async def api_send_message(session_id: str, body: MessageSendRequest) -> dict[str, Any]:
        try:
            msg = controller.send_user_message_async(
                session_id=session_id,
                content=body.content,
                engine=body.engine,
                model=body.model,
                raw_transcript=body.raw_transcript,
                source=body.source,
                image_ids=body.image_ids,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"message": msg}

    @app.get("/api/sessions/{session_id}/export", dependencies=[Depends(require_auth)])
    async def api_export_session(session_id: str) -> PlainTextResponse:
        md = controller.store.export_session_markdown(session_id)
        if md is None:
            raise HTTPException(status_code=404, detail="Session not found")
        return PlainTextResponse(
            content=md,
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="chat-{session_id}.md"'},
        )

    # ---- Authenticated Safe Config Editor ----

    @app.get("/api/config", dependencies=[Depends(require_auth)])
    async def api_get_config() -> dict[str, Any]:
        return {"config": controller.get_editable_config_snapshot()}

    @app.patch("/api/config", dependencies=[Depends(require_auth)])
    async def api_patch_config(body: ConfigPatchRequest) -> dict[str, Any]:
        try:
            updated = controller.apply_config_patch(body.patch)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"config": updated}

    @app.post("/api/config/reset", dependencies=[Depends(require_auth)])
    async def api_reset_config() -> dict[str, Any]:
        updated = controller.reset_editable_config()
        return {"reset": True, "config": updated}

    # ---- Authenticated Direct Controls ----

    @app.post("/api/control/estop", dependencies=[Depends(require_auth)])
    async def api_estop() -> dict[str, Any]:
        res = controller.pilot.emergency_stop.trigger(source="api_estop")
        return {
            "source": res.source,
            "killed_pids": res.killed_pids,
            "elapsed_ms": res.elapsed_ms,
        }

    @app.post("/api/control/cancel-countdown", dependencies=[Depends(require_auth)])
    async def api_cancel_countdown() -> dict[str, Any]:
        controller.pilot.dispatcher.cancel_pending()
        if hasattr(controller.pilot, "desktop_commander"):
            controller.pilot.desktop_commander.cancel_pending()
        controller.on_pilot_status("IDLE", "Cancelled pending action (Esc)")
        return {"cancelled": True}

    @app.post("/api/control/tts/speak", dependencies=[Depends(require_auth)])
    async def api_tts_speak(body: SpeakRequest) -> dict[str, Any]:
        controller.progressive_tts.cancel()
        controller.speaking_message_id = body.message_id
        controller.pilot.tts.speak(body.text)
        return {"speaking": True}

    @app.post("/api/chat/cancel", dependencies=[Depends(require_auth)])
    async def api_chat_cancel() -> dict[str, Any]:
        controller.cancel_generation()
        return {"cancelled": True}

    @app.post("/api/shutdown", dependencies=[Depends(require_auth)])
    async def api_shutdown() -> dict[str, Any]:
        controller.request_server_shutdown()
        return {"shutting_down": True}

    @app.post("/api/control/tts/stop", dependencies=[Depends(require_auth)])
    async def api_tts_stop() -> dict[str, Any]:
        controller.progressive_tts.cancel()
        return {"stopped": True}

    @app.post("/api/control/redispatch", dependencies=[Depends(require_auth)])
    async def api_redispatch(body: RedispatchRequest) -> dict[str, Any]:
        sid = controller.get_or_create_active_session_id()
        threading.Thread(
            target=controller._run_antigravity_bridge,
            args=(sid, body.content),
            name="agy-api-redispatch",
            daemon=True,
        ).start()
        return {"dispatched": True}

    @app.post("/api/control/macro", dependencies=[Depends(require_auth)])
    async def api_run_macro(body: MacroRunRequest) -> dict[str, Any]:
        msg = controller.run_macro(
            trigger=body.trigger,
            session_id=body.session_id,
            engine=body.engine,
            model=body.model,
        )
        if msg is None:
            raise HTTPException(status_code=404, detail=f"Macro not found: {body.trigger}")
        return {"message": msg}

    # ---- Bidirectional Real-Time WebSocket (/ws) ----

    @app.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket, token: str = Query(default="")) -> None:
        if not _is_allowed_local_request(ws.headers) or not secrets.compare_digest(
            token, controller.auth_token
        ):
            await ws.close(code=4401, reason="Unauthorized")
            return

        with controller._lock:
            if len(controller._ws_clients) >= MAX_WS_CLIENTS:
                await ws.close(code=4429, reason="Too many WebSocket connections")
                return

        await ws.accept()
        if not await controller.register_ws(ws):
            await ws.close(code=4429, reason="Too many WebSocket connections")
            return
        try:
            await ws.send_json(controller.get_state_snapshot())
            while True:
                raw_text = await ws.receive_text()
                if len(raw_text.encode("utf-8")) > MAX_WS_INCOMING_BYTES:
                    continue
                try:
                    data = json.loads(raw_text)
                except json.JSONDecodeError:
                    continue
                if not isinstance(data, dict):
                    continue
                if str(data.get("action") or data.get("type") or "").strip().lower() == "ping":
                    await ws.send_json({"type": "pong", "ts": round(time.time(), 3)})
                    continue
                controller.handle_ws_command(data)
        except WebSocketDisconnect:
            pass
        except Exception as exc:
            logger.debug("WebSocket closed: %s", exc)
        finally:
            await controller.unregister_ws(ws)

    return app
