"""Direct Antigravity CLI subprocess runner with streaming stdout and E-Stop process-tree kill."""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psutil

logger = logging.getLogger(__name__)

_CLI_CANDIDATES: tuple[str, ...] = ("agy", "antigravity", "gemini")
MAX_RUNNER_PROMPT_CHARS = 32_000
_WINDOWS_MCP_SESSION_SETTINGS: str = json.dumps(
    {"permissions": {"allow": ["mcp(windows-mcp)", "mcp(windows-mcp/*)", "mcp(windows-mcp:*)"]}},
    separators=(",", ":"),
)


def sanitize_runner_prompt(prompt: str, max_chars: int = MAX_RUNNER_PROMPT_CHARS) -> str:
    """Strip NUL bytes and bound prompt length before passing to CLI argv."""
    cleaned = str(prompt or "").replace("\x00", "").strip()
    if not cleaned:
        raise ValueError("Runner prompt cannot be empty")
    cap = max(64, int(max_chars))
    if len(cleaned) > cap:
        cleaned = cleaned[:cap]
    return cleaned


@dataclass(frozen=True)
class AntigravityCliInfo:
    executable: Path
    name: str
    supports_print: bool = True


def detect_antigravity_cli(
    which_fn: Callable[[str], str | None] | None = None,
) -> AntigravityCliInfo | None:
    """Detect an installed Antigravity/agy/gemini CLI supporting non-interactive -p execution."""
    resolver = which_fn or shutil.which
    for candidate in _CLI_CANDIDATES:
        found = resolver(candidate)
        if found:
            path = Path(found)
            return AntigravityCliInfo(executable=path, name=candidate, supports_print=True)

    # Fallback check for standard Windows user-local agy install location when not on PATH
    if which_fn is None and sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA", "")
        if local_app_data:
            fallback_agy = Path(local_app_data) / "agy" / "bin" / "agy.exe"
            if fallback_agy.is_file():
                return AntigravityCliInfo(executable=fallback_agy, name="agy", supports_print=True)
    return None


def build_cli_command(
    cli_info: AntigravityCliInfo,
    prompt: str,
    workspace_dir: Path | None = None,
    auto_mode: bool = False,
) -> list[str]:
    """Construct non-interactive CLI arguments for agy/antigravity/gemini."""
    cmd = [str(cli_info.executable), "-p", prompt]
    if cli_info.name in {"agy", "antigravity"}:
        cmd.extend(["--output-format", "text"])
        if auto_mode:
            cmd.extend(
                [
                    "--mode",
                    "auto",
                    "--print-timeout",
                    "90s",
                    "--settings",
                    _WINDOWS_MCP_SESSION_SETTINGS,
                ]
            )
        if workspace_dir is not None and workspace_dir.is_dir():
            cmd.extend(["--add-dir", str(workspace_dir)])
    return cmd


def _kill_process_tree(proc: Any) -> list[int]:
    """Terminate and force-kill `proc` plus all recursive child processes."""
    killed_pids: list[int] = []
    pid = getattr(proc, "pid", None)

    if isinstance(pid, int) and pid > 0:
        try:
            parent = psutil.Process(pid)
            children = parent.children(recursive=True)
            for child in reversed(children):
                try:
                    c_pid = child.pid
                    child.terminate()
                    killed_pids.append(c_pid)
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
            _, alive = psutil.wait_procs(children, timeout=0.05)
            for child in alive:
                try:
                    child.kill()
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

    try:
        proc.terminate()
        if isinstance(pid, int) and pid > 0 and pid not in killed_pids:
            killed_pids.append(pid)
    except Exception:
        pass

    try:
        proc.wait(timeout=0.08)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass

    return killed_pids


class AntigravityCliRunner:
    """Runs non-interactive prompts via agy/antigravity/gemini CLI with live stdout streaming."""

    def __init__(
        self,
        which_fn: Callable[[str], str | None] | None = None,
        popen_fn: Callable[..., Any] | None = None,
        kill_tree_fn: Callable[[Any], list[int]] | None = None,
        dry_run: bool | None = None,
    ) -> None:
        self._which_fn = which_fn
        self._popen_fn = popen_fn or subprocess.Popen
        self._kill_tree_fn = kill_tree_fn or _kill_process_tree
        if dry_run is None:
            env_dry = os.environ.get("AGY_VOICE_RUNNER_DRY_RUN", "").strip().lower()
            self._dry_run = env_dry in {"1", "true", "yes", "on"}
        else:
            self._dry_run = bool(dry_run)
        self._cli_info: AntigravityCliInfo | None = (
            AntigravityCliInfo(executable=Path("dry-run"), name="dry-run", supports_print=True)
            if self._dry_run
            else detect_antigravity_cli(which_fn=which_fn)
        )
        self._lock = threading.Lock()
        self._active_proc: Any = None

    @property
    def is_dry_run(self) -> bool:
        return self._dry_run

    @property
    def cli_info(self) -> AntigravityCliInfo | None:
        return self._cli_info

    @property
    def is_available(self) -> bool:
        return self._cli_info is not None and self._cli_info.supports_print

    @property
    def active_pid(self) -> int | None:
        with self._lock:
            proc = self._active_proc
            return int(proc.pid) if proc is not None and getattr(proc, "pid", None) else None

    def kill_active(self) -> list[int]:
        """Immediately terminate any active CLI subprocess tree (wired to E-Stop)."""
        with self._lock:
            proc = self._active_proc
        if proc is None:
            return []
        killed = self._kill_tree_fn(proc)
        with self._lock:
            if self._active_proc is proc:
                self._active_proc = None
        return killed

    def stream_prompt(
        self,
        prompt: str,
        workspace_dir: Path | None = None,
        cancel_event: threading.Event | None = None,
        auto_mode: bool = False,
    ) -> Iterator[str]:
        """Execute `prompt` non-interactively and yield UTF-8 stdout chunks as they arrive."""
        safe_prompt = sanitize_runner_prompt(prompt)

        if self._dry_run:
            if cancel_event is not None and cancel_event.is_set():
                return
            ws_name = workspace_dir.name if workspace_dir is not None else "workspace"
            mode_label = "auto" if auto_mode else "standard"
            preview = safe_prompt.splitlines()[0][:120]
            yield (
                f"[DRY-RUN Antigravity runner ({mode_label}, {ws_name})] "
                f"No OS command executed. Prompt received: {preview}\n"
            )
            return

        if not self.is_available or self._cli_info is None:
            raise FileNotFoundError("No supported Antigravity/agy/gemini CLI found on PATH")

        # Ensure any previous active subprocess is cleaned up before starting a new turn
        self.kill_active()

        cwd: str | None = None
        if workspace_dir is not None and workspace_dir.is_dir():
            cwd = str(workspace_dir)

        cmd = build_cli_command(
            self._cli_info,
            prompt=safe_prompt,
            workspace_dir=workspace_dir,
            auto_mode=auto_mode,
        )
        popen_kwargs: dict[str, Any] = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "stdin": subprocess.DEVNULL,
            "cwd": cwd,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "bufsize": 1,
        }
        if self._popen_fn is subprocess.Popen and sys.platform == "win32":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        proc = self._popen_fn(cmd, **popen_kwargs)
        with self._lock:
            self._active_proc = proc

        try:
            stdout = getattr(proc, "stdout", None)
            if stdout is not None:
                for line in iter(stdout.readline, ""):
                    if cancel_event is not None and cancel_event.is_set():
                        self.kill_active()
                        break
                    if line:
                        yield line
            try:
                proc.wait(timeout=5.0)
            except Exception:
                self.kill_active()
        finally:
            poll_fn = getattr(proc, "poll", None)
            if callable(poll_fn):
                try:
                    if poll_fn() is None:
                        self._kill_tree_fn(proc)
                except Exception:
                    pass
            stdout = getattr(proc, "stdout", None)
            if stdout is not None:
                try:
                    stdout.close()
                except Exception:
                    pass
            with self._lock:
                if self._active_proc is proc:
                    self._active_proc = None
