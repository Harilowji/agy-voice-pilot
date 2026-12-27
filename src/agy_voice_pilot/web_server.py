"""Local-only FastAPI + WebSocket backend for the agy-voice-pilot Desktop Voice Chatbot App."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import queue
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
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
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from pydantic import BaseModel, Field

from . import __version__
from .chat_store import ChatStore
from .config import AppConfig, save_local_config_updates
from .hotkeys import HotkeyMatcher
from .llm_client import SentenceStreamBuffer, list_models, stream_chat_completion
from .stt_engine import list_audio_input_devices
from .voice_macros import VoiceMacroRouter

logger = logging.getLogger(__name__)

WEB_UI_DIR = Path(__file__).resolve().parent / "web_ui"
RUNTIME_INSTANCE_FILENAME = "runtime_instance.json"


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
        self.config_local_path = config_local_path or (self.config.project_root / "config.local.json")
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

        self.status: str = "IDLE"
        self.detail: str = f"Ready ({pilot_app.stt.backend_label})"
        self._stt_device: str = str(getattr(pilot_app.stt, "active_device", "unloaded") or "unloaded")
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
        self.active_model: str = self.config.post_process.model
        self.available_models: list[str] = []
        self.active_session_id: str = self._ensure_initial_session()
        self.speaking_message_id: int | None = None

        self._stream_cancel = threading.Event()
        self._active_gen_cancel: threading.Event | None = None
        self._is_generating = False
        self._shutdown_requested = False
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
            self.mcp_enabled = bool(result["enabled"]) if result["status"] in {"ENABLED", "DISABLED"} else None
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

        if self._should_use_antigravity_cli():
            threading.Thread(
                target=self._run_antigravity_cli_stream,
                args=(session_id, handoff_prompt),
                name="agy-gui-cli-stream",
                daemon=True,
            ).start()
        else:
            threading.Thread(
                target=self._run_antigravity_bridge,
                args=(session_id, handoff_prompt),
                name="agy-gui-bridge",
                daemon=True,
            ).start()
        return {"dispatched": True, "mcp_required": False, "session_id": session_id}

    def shutdown(self) -> None:
        with self._lock:
            if self._active_gen_cancel is not None:
                self._active_gen_cancel.set()
            self._stream_cancel.set()
        if self.antigravity_runner is not None:
            try:
                self.antigravity_runner.kill_active()
            except Exception:
                pass
        self.stop_log_tailer()
        self.progressive_tts.shutdown()

    async def register_ws(self, ws: WebSocket) -> None:
        with self._lock:
            self._ws_clients.add(ws)

    async def unregister_ws(self, ws: WebSocket) -> None:
        with self._lock:
            self._ws_clients.discard(ws)

    async def _broadcast_async(self, payload: dict[str, Any]) -> None:
        with self._lock:
            clients = list(self._ws_clients)
        if not clients:
            return
        stale: list[WebSocket] = []
        for ws in clients:
            try:
                await ws.send_json(payload)
            except Exception:
                stale.append(ws)
        if stale:
            with self._lock:
                for ws in stale:
                    self._ws_clients.discard(ws)

    def broadcast(self, payload: dict[str, Any]) -> None:
        """Thread-safe JSON broadcast to all connected WebSocket clients."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None

        if running is loop:
            asyncio.create_task(self._broadcast_async(payload))
        else:
            try:
                loop.call_soon_threadsafe(asyncio.create_task, self._broadcast_async(payload))
            except RuntimeError:
                pass

    # ---- Callbacks invoked from VoicePilotApp ----

    def on_pilot_status(self, status: str, detail: str) -> None:
        with self._lock:
            self.status = status
            self.detail = detail
        self.broadcast({"type": "status", "status": status, "detail": detail})

    def on_pilot_rms(self, level: float) -> None:
        now = time.monotonic()
        if level > 0.0 and (now - self._last_rms_emit) < 0.04:  # ~25Hz throttle
            return
        self._last_rms_emit = now
        self.broadcast({"type": "rms_level", "level": round(float(level), 4)})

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

    def on_desktop_command_executed(self, raw_transcript: str, result: Any) -> None:
        """Record Desktop Commander execution into the active chat feed + brief TTS feedback."""
        session_id = self.get_or_create_active_session_id()
        user_msg = self.store.add_message(
            session_id=session_id,
            role="user",
            content=raw_transcript,
            source="voice_command",
        )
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
        if self.auto_read_tts and summary:
            self.speaking_message_id = sys_msg["id"]
            self.pilot.tts.speak(summary)

    def handle_voice_transcript(self, raw_transcript: str, final_text: str) -> bool:
        """Route completed voice transcription into active chatbot session.

        Returns True when handled directly (LM Studio mode), or False when the pilot should
        still run Antigravity SafeDispatcher (while logging into the active session).
        """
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
            }
        )

        self.send_user_message_async(
            session_id=session_id,
            content=final_text,
            engine=engine,
            model=self.active_model,
            raw_transcript=raw_transcript,
            source="voice",
        )
        return True

    # ---- Session & Dual Chat Engine operations ----

    def get_or_create_active_session_id(self) -> str:
        with self._lock:
            if self.store.get_session(self.active_session_id) is None:
                self.active_session_id = self._ensure_initial_session()
            return self.active_session_id

    def refresh_models(self) -> list[str]:
        models = list_models(
            base_url=self.config.post_process.base_url,
            timeout_sec=1.5,
            opener_fn=self._llm_opener_fn,
        )
        with self._lock:
            self.available_models = models
            if models and self.active_model not in models:
                self.active_model = models[0]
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
                "workspace_dir": str(self._effective_workspace_dir()),
                "active_model": self.active_model,
                "models": list(self.available_models),
                "active_session_id": self.get_or_create_active_session_id(),
                "post_process_enabled": bool(self.config.post_process.enabled),
                "mcp_enabled": self.mcp_enabled,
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
                "auto_read_tts": self.auto_read_tts,
                "show_mini_hud": cfg.ui.show_mini_hud,
                "app_window_mode": cfg.ui.app_window_mode,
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
            for field_name in ("enabled", "voice_vi", "voice_vi_alt", "voice_en", "rate", "volume"):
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
            if "auto_read_tts" in ui_p:
                self.auto_read_tts = bool(ui_p["auto_read_tts"])
                cfg.ui.auto_read_tts = self.auto_read_tts
            if "port" in ui_p:
                cfg.ui.port = int(ui_p["port"])
            if "show_mini_hud" in ui_p:
                cfg.ui.show_mini_hud = bool(ui_p["show_mini_hud"])
            if "app_window_mode" in ui_p:
                cfg.ui.app_window_mode = bool(ui_p["app_window_mode"])

        self.broadcast(self.get_state_snapshot())
        return self.get_editable_config_snapshot()

    def send_user_message_async(
        self,
        session_id: str,
        content: str,
        engine: str | None = None,
        model: str | None = None,
        raw_transcript: str = "",
        source: str = "text",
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

        user_msg = self.store.add_message(
            session_id=session_id,
            role="user",
            content=content,
            raw_transcript=raw_transcript,
            source=source,
        )
        self.broadcast({"type": "chat_message", "session_id": session_id, "message": user_msg})
        self.broadcast({"type": "session_updated", "session": self.store.get_session(session_id)})

        # Support slash-prefixed Desktop Commander commands or autonomous GUI handoff requests
        if hasattr(self.pilot, "desktop_commander"):
            if content.lstrip().startswith("/"):
                threading.Thread(
                    target=self._run_slash_desktop_command,
                    args=(session_id, content, chosen_engine, model or self.active_model),
                    name="agy-desktop-cmd",
                    daemon=True,
                ).start()
                return user_msg

            if chosen_engine == "antigravity" and self.pilot.desktop_commander.config.enabled:
                if self.pilot.desktop_commander.is_gui_automation_request(content):
                    route_res = self.pilot.desktop_commander.route(
                        content,
                        game_blocklist=self.config.dispatcher.game_blocklist,
                    )
                    if route_res.route == "gui_handoff":
                        threading.Thread(
                            target=self.handle_gui_handoff,
                            kwargs={
                                "raw_transcript": content,
                                "handoff_prompt": route_res.handoff_prompt,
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
            if self._should_use_antigravity_cli():
                threading.Thread(
                    target=self._run_antigravity_cli_stream,
                    args=(session_id, content),
                    name="agy-cli-stream",
                    daemon=True,
                ).start()
            else:
                threading.Thread(
                    target=self._run_antigravity_bridge,
                    args=(session_id, content),
                    name="agy-bridge-dispatch",
                    daemon=True,
                ).start()
        else:
            threading.Thread(
                target=self._run_lm_studio_stream,
                args=(session_id, model or self.active_model),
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
            self.broadcast({"type": "session_updated", "session": self.store.get_session(session_id)})
            if self.auto_read_tts and res.summary:
                self.speaking_message_id = sys_msg["id"]
                self.pilot.tts.speak(res.summary)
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

    def _run_antigravity_cli_stream(self, session_id: str, content: str) -> None:
        """Stream response directly from local agy/antigravity CLI subprocess into chat + TTS."""
        cancel_event = self._begin_generation()
        started = time.perf_counter()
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
            ):
                if cancel_event.is_set():
                    break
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
        if not cancel_event.is_set():
            self.on_pilot_status("IDLE", f"Ready ({self.pilot.stt.backend_label})")

    def _run_antigravity_bridge(self, session_id: str, content: str) -> None:
        started = time.perf_counter()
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

    def _run_lm_studio_stream(self, session_id: str, model: str) -> None:
        cancel_event = self._begin_generation()
        started = time.perf_counter()
        self.on_pilot_status("THINKING", f"Streaming from {model}...")

        history = self.store.get_messages(session_id, limit=40)
        api_messages: list[dict[str, str]] = [
            {
                "role": "system",
                "content": (
                    "You are agy-voice-pilot, a concise, accurate Windows coding assistant. "
                    "Answer clearly in the user's language (Vietnamese or English)."
                ),
            }
        ]
        for item in history:
            if item["role"] in {"user", "assistant"}:
                api_messages.append({"role": item["role"], "content": item["content"]})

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
        except Exception as exc:
            error_text = f"LM Studio error: {exc}"
            logger.warning("LM Studio stream failed: %s", exc)
        finally:
            self._finish_generation(cancel_event)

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
        if not cancel_event.is_set():
            self.on_pilot_status("IDLE", f"Ready ({self.pilot.stt.backend_label})")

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
            self.run_macro(trigger=trigger, session_id=sid, engine=cmd.get("engine"), model=cmd.get("model"))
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

    def require_auth(
        request: Request,
        x_agy_token: str | None = Header(default=None, alias="X-Agy-Token"),
        token: str | None = Query(default=None),
    ) -> None:
        origin = request.headers.get("origin")
        if not _is_allowed_local_origin(origin):
            raise HTTPException(status_code=403, detail="Cross-origin access forbidden")
        provided = x_agy_token or token or ""
        if not provided or not secrets.compare_digest(provided, controller.auth_token):
            raise HTTPException(status_code=401, detail="Invalid or missing session token")

    # ---- Health (public minimal probe) ----

    @app.get("/api/health")
    async def api_health() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": __version__,
            "stt_backend": controller.pilot.stt.backend_label,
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
        return FileResponse(asset, media_type=media_type)

    # ---- Authenticated State, Models, Prompts & Logs ----

    @app.get("/api/state", dependencies=[Depends(require_auth)])
    async def api_state() -> dict[str, Any]:
        return controller.get_state_snapshot()

    @app.get("/api/models", dependencies=[Depends(require_auth)])
    async def api_models() -> dict[str, Any]:
        models = await asyncio.to_thread(controller.refresh_models)
        return {"models": models, "active_model": controller.active_model}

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
        origin = ws.headers.get("origin")
        if not _is_allowed_local_origin(origin) or not secrets.compare_digest(
            token, controller.auth_token
        ):
            await ws.close(code=4401, reason="Unauthorized")
            return

        await ws.accept()
        await controller.register_ws(ws)
        try:
            await ws.send_json(controller.get_state_snapshot())
            while True:
                data = await ws.receive_json()
                if isinstance(data, dict):
                    controller.handle_ws_command(data)
        except WebSocketDisconnect:
            pass
        except Exception as exc:
            logger.debug("WebSocket closed: %s", exc)
        finally:
            await controller.unregister_ws(ws)

    return app
