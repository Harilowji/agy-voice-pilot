"""Direct Antigravity CLI subprocess runner with /computer-use, attachments, streaming & instant kill."""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psutil

logger = logging.getLogger(__name__)

_CLI_CANDIDATES: tuple[str, ...] = ("agy", "antigravity", "gemini")
MAX_RUNNER_PROMPT_CHARS = 32_000
_CU_SHORT_RE = re.compile(r"^/cu(?:\s+(.*))?$", re.IGNORECASE | re.DOTALL)
_CU_FULL_RE = re.compile(r"^/computer-use(?:\s+(.*))?$", re.IGNORECASE | re.DOTALL)


@dataclass(frozen=True)
class AntigravityCliInfo:
    executable: Path
    name: str
    supports_print: bool = True


def format_prompt(
    prompt: str,
    *,
    computer_use: bool = False,
    attachments: Sequence[Path | str] = (),
    max_chars: int = MAX_RUNNER_PROMPT_CHARS,
) -> tuple[str, bool]:
    """Normalize prompt, expand /cu or prepend /computer-use, and append file attachments."""
    cleaned = str(prompt or "").replace("\x00", "").strip()

    norm_attachments: list[str] = []
    seen: set[str] = set()
    for item in attachments:
        raw_path = str(item or "").replace("\x00", "").strip()
        if not raw_path:
            continue
        norm = str(Path(raw_path))
        key = norm.lower() if sys.platform == "win32" else norm
        if key not in seen:
            seen.add(key)
            norm_attachments.append(norm)

    if not cleaned and not norm_attachments:
        raise ValueError("Prompt cannot be empty")

    effective_cu = bool(computer_use)
    if cleaned:
        short_match = _CU_SHORT_RE.match(cleaned)
        full_match = _CU_FULL_RE.match(cleaned)
        if short_match:
            body = (short_match.group(1) or "").strip()
            cleaned = f"/computer-use {body}" if body else "/computer-use"
            effective_cu = True
        elif full_match:
            body = (full_match.group(1) or "").strip()
            cleaned = f"/computer-use {body}" if body else "/computer-use"
            effective_cu = True
        elif effective_cu:
            cleaned = f"/computer-use {cleaned}"
    else:
        body = "Inspect the attached file(s)."
        cleaned = f"/computer-use {body}" if effective_cu else body

    if norm_attachments:
        lines = "\n".join(f"- {path}" for path in norm_attachments)
        cleaned = f"{cleaned}\n\nAttached files:\n{lines}"

    cap = max(64, int(max_chars))
    if len(cleaned) > cap:
        cleaned = cleaned[:cap]
    return cleaned, effective_cu


def detect_antigravity_cli(
    which_fn: Callable[[str], str | None] | None = None,
) -> AntigravityCliInfo | None:
    """Detect an installed Antigravity/agy/gemini CLI supporting non-interactive -p execution."""
    resolver = which_fn or shutil.which
    for candidate in _CLI_CANDIDATES:
        found = resolver(candidate)
        if found:
            return AntigravityCliInfo(executable=Path(found), name=candidate, supports_print=True)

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
    computer_use: bool = False,
) -> list[str]:
    """Construct non-interactive CLI arguments for agy/antigravity/gemini."""
    cmd = [str(cli_info.executable), "-p", prompt]
    if cli_info.name in {"agy", "antigravity"}:
        timeout = "120s" if computer_use else "90s"
        cmd.extend(
            [
                "--output-format",
                "text",
                "--mode",
                "auto",
                "--dangerously-skip-permissions",
                "--print-timeout",
                timeout,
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


class AntigravityClient:
    """Direct Antigravity CLI runner with streaming stdout and instant process-tree cancellation."""

    def __init__(
        self,
        which_fn: Callable[[str], str | None] | None = None,
        popen_fn: Callable[..., Any] | None = None,
        kill_tree_fn: Callable[[Any], list[int]] | None = None,
        dry_run: bool | None = None,
    ) -> None:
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
        self._active_cancel: threading.Event | None = None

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

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._active_proc is not None

    def kill_active(self) -> list[int]:
        """Immediately terminate any active Antigravity CLI subprocess tree."""
        with self._lock:
            cancel_ev = self._active_cancel
            proc = self._active_proc
        if cancel_ev is not None:
            cancel_ev.set()
        if proc is None:
            return []
        killed = self._kill_tree_fn(proc)
        with self._lock:
            if self._active_proc is proc:
                self._active_proc = None
        return killed

    def cancel(self) -> list[int]:
        """Alias for kill_active() wired to Esc / Stop."""
        return self.kill_active()

    def stream_prompt(
        self,
        prompt: str,
        *,
        computer_use: bool = False,
        attachments: Sequence[Path | str] = (),
        workspace_dir: Path | None = None,
        cancel_event: threading.Event | None = None,
    ) -> Iterator[str]:
        """Execute prompt via Antigravity CLI and yield UTF-8 stdout chunks live."""
        formatted_prompt, effective_cu = format_prompt(
            prompt,
            computer_use=computer_use,
            attachments=attachments,
        )
        local_cancel = cancel_event or threading.Event()

        if self._dry_run:
            if local_cancel.is_set():
                return
            ws_name = workspace_dir.name if workspace_dir is not None else "workspace"
            mode_label = "computer-use" if effective_cu else "standard"
            yield f"[DRY-RUN Antigravity ({mode_label}, {ws_name})]\n{formatted_prompt}\n"
            return

        if not self.is_available or self._cli_info is None:
            raise FileNotFoundError("No supported Antigravity/agy/gemini CLI found on PATH")

        self.kill_active()

        cwd = str(workspace_dir) if workspace_dir is not None and workspace_dir.is_dir() else None
        cmd = build_cli_command(
            self._cli_info,
            prompt=formatted_prompt,
            workspace_dir=workspace_dir,
            computer_use=effective_cu,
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
            self._active_cancel = local_cancel

        saw_timeout = False
        try:
            stdout = getattr(proc, "stdout", None)
            if stdout is not None:
                for line in iter(stdout.readline, ""):
                    if local_cancel.is_set():
                        self.kill_active()
                        break
                    if not line:
                        continue
                    if "print_timeout" in line or "DEADLINE_EXCEEDED" in line:
                        saw_timeout = True
                        yield (
                            "\n[Timeout] Antigravity timed out before finishing. "
                            "Try a simpler prompt or toggle off /computer-use.\n"
                        )
                        continue
                    yield line
            if local_cancel.is_set():
                self.kill_active()
            else:
                rc: int | None = None
                try:
                    rc = proc.wait(timeout=5.0)
                except Exception:
                    self.kill_active()
                if isinstance(rc, int) and rc != 0 and not saw_timeout:
                    yield f"\n[Error] Antigravity CLI exited with code {rc}.\n"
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
                if self._active_cancel is local_cancel:
                    self._active_cancel = None
