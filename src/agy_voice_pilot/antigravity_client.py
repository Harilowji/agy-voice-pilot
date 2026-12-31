"""Direct Antigravity CLI subprocess runner + Local LM Studio (OpenAI-compatible) client."""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.request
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
_LOCAL_PREFIX_RE = re.compile(r"^/local(?:\s+(.*))?$", re.IGNORECASE | re.DOTALL)
_AGY_PREFIX_RE = re.compile(r"^/agy(?:\s+(.*))?$", re.IGNORECASE | re.DOTALL)

_IMAGE_MIME_TYPES: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
}


def resolve_backend_prompt(
    prompt: str,
    default_backend: str = "antigravity",
) -> tuple[str, str]:
    """Resolve one-off /local or /agy (and /cu) prefixes into (backend, cleaned_prompt)."""
    cleaned = str(prompt or "").replace("\x00", "").strip()
    local_match = _LOCAL_PREFIX_RE.match(cleaned)
    if local_match:
        return "local", (local_match.group(1) or "").strip()

    agy_match = _AGY_PREFIX_RE.match(cleaned)
    if agy_match:
        return "antigravity", (agy_match.group(1) or "").strip()

    if _CU_SHORT_RE.match(cleaned) or _CU_FULL_RE.match(cleaned):
        return "antigravity", cleaned

    normalized = "local" if str(default_backend or "").strip().lower() == "local" else "antigravity"
    return normalized, cleaned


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
    """Terminate and force-kill `proc` plus recursive children (Windows taskkill /T /F + fallback)."""
    killed_pids: list[int] = []
    pid = getattr(proc, "pid", None)
    taskkill_ok = False

    if sys.platform == "win32" and isinstance(pid, int) and pid > 0:
        try:
            res = subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3.0,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if res.returncode == 0:
                taskkill_ok = True
                killed_pids.append(pid)
        except Exception:
            pass

    if not taskkill_ok and isinstance(pid, int) and pid > 0:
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

    poll_fn = getattr(proc, "poll", None)
    still_alive = True
    if callable(poll_fn):
        try:
            still_alive = poll_fn() is None
        except Exception:
            still_alive = True

    if still_alive or not taskkill_ok:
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
        self._was_cancelled = False

    @property
    def was_cancelled(self) -> bool:
        with self._lock:
            return self._was_cancelled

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
            if cancel_ev is not None or proc is not None:
                self._was_cancelled = True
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
            self._was_cancelled = False
            self._active_proc = proc
            self._active_cancel = local_cancel

        saw_timeout = False
        try:
            stdout = getattr(proc, "stdout", None)
            if stdout is not None:
                try:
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
                except (OSError, ValueError):
                    if not local_cancel.is_set():
                        raise
            if local_cancel.is_set():
                self.kill_active()
            else:
                rc: int | None = None
                try:
                    rc = proc.wait(timeout=5.0)
                except Exception:
                    self.kill_active()
                if (
                    isinstance(rc, int)
                    and rc != 0
                    and not saw_timeout
                    and not local_cancel.is_set()
                ):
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


class LocalLLMClient:
    """Zero-dependency OpenAI-compatible LM Studio client with streaming, vision & cancel()."""

    def __init__(
        self,
        api_base: str = "http://127.0.0.1:1234/v1",
        model: str = "",
        *,
        timeout: float = 120.0,
        urlopen_fn: Callable[..., Any] | None = None,
    ) -> None:
        self.api_base = str(api_base or "http://127.0.0.1:1234/v1").strip().rstrip("/")
        self.model = str(model or "").strip()
        self.timeout = float(timeout)
        self._urlopen = urlopen_fn or urllib.request.urlopen
        self._lock = threading.Lock()
        self._active_response: Any = None
        self._active_cancel: threading.Event | None = None
        self._was_cancelled = False

    @property
    def was_cancelled(self) -> bool:
        with self._lock:
            return self._was_cancelled

    def cancel(self) -> bool:
        """Abort any in-flight LM Studio HTTP request cleanly."""
        with self._lock:
            cancel_ev = self._active_cancel
            resp = self._active_response
            had_active = cancel_ev is not None or resp is not None
            if had_active:
                self._was_cancelled = True
        if cancel_ev is not None:
            cancel_ev.set()
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass
        with self._lock:
            if self._active_response is resp:
                self._active_response = None
        return had_active

    def resolve_model(self) -> str:
        """Return configured model or query GET {api_base}/models for the first loaded model."""
        if self.model:
            return self.model

        url = f"{self.api_base}/models"
        req = urllib.request.Request(url, method="GET")
        try:
            with self._urlopen(req, timeout=5.0) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise RuntimeError(
                f"LM Studio is not running or unreachable at {self.api_base}. "
                "Start LM Studio Local Server and load a model."
            ) from exc

        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"Invalid response from {url}.") from exc

        items = data.get("data") if isinstance(data, dict) else None
        if not isinstance(items, list) or not items:
            raise RuntimeError(
                f"No model is loaded in LM Studio ({self.api_base}). Load a model first."
            )

        model_ids = [
            str(entry.get("id", "")).strip()
            for entry in items
            if isinstance(entry, dict) and str(entry.get("id", "")).strip()
        ]
        if not model_ids:
            raise RuntimeError(
                f"No model is loaded in LM Studio ({self.api_base}). Load a model first."
            )
        for mid in model_ids:
            if "embed" not in mid.lower():
                return mid
        return model_ids[0]

    @staticmethod
    def build_payload(
        prompt: str,
        model: str,
        *,
        attachments: Sequence[Path | str] = (),
        stream: bool = True,
    ) -> dict[str, Any]:
        """Build OpenAI-compatible chat payload with base64 image_url data URIs for vision."""
        cleaned = str(prompt or "").replace("\x00", "").strip()
        image_parts: list[dict[str, Any]] = []
        other_files: list[str] = []

        for item in attachments:
            raw_path = str(item or "").replace("\x00", "").strip()
            if not raw_path:
                continue
            path = Path(raw_path)
            mime = _IMAGE_MIME_TYPES.get(path.suffix.lower())
            if mime and path.is_file():
                b64 = base64.b64encode(path.read_bytes()).decode("ascii")
                image_parts.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{mime};base64,{b64}"},
                    }
                )
            else:
                other_files.append(str(path))

        if not cleaned and not image_parts and not other_files:
            raise ValueError("Prompt cannot be empty")

        text_body = cleaned
        if other_files:
            listing = "\n".join(f"- {p}" for p in other_files)
            prefix = text_body or "Inspect the attached file(s)."
            text_body = f"{prefix}\n\nAttached files:\n{listing}"

        if image_parts:
            content: Any = [
                {"type": "text", "text": text_body or "Describe the attached image(s)."},
                *image_parts,
            ]
        else:
            content = text_body

        return {
            "model": model,
            "messages": [{"role": "user", "content": content}],
            "stream": stream,
        }

    def stream_prompt(
        self,
        prompt: str,
        *,
        attachments: Sequence[Path | str] = (),
        workspace_dir: Path | None = None,
        computer_use: bool = False,
        cancel_event: threading.Event | None = None,
    ) -> Iterator[str]:
        """Stream chat completion chunks from local LM Studio with clean cancellation."""
        del workspace_dir, computer_use
        local_cancel = cancel_event or threading.Event()
        with self._lock:
            self._was_cancelled = False
            self._active_cancel = local_cancel

        if local_cancel.is_set():
            return

        try:
            model_id = self.resolve_model()
        except RuntimeError as exc:
            if not local_cancel.is_set():
                yield f"[Local LM Studio] {exc}\n"
            return

        if local_cancel.is_set():
            return

        payload = self.build_payload(prompt, model_id, attachments=attachments, stream=True)
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{self.api_base}/chat/completions",
            data=body,
            headers={
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
            },
            method="POST",
        )

        resp: Any = None
        try:
            resp = self._urlopen(req, timeout=self.timeout)
            with self._lock:
                self._active_response = resp
            if local_cancel.is_set():
                return

            first_line = True
            for raw_line in resp:
                if local_cancel.is_set():
                    break
                line = (
                    raw_line.decode("utf-8", errors="replace")
                    if isinstance(raw_line, (bytes, bytearray))
                    else str(raw_line)
                ).strip()
                if not line:
                    continue

                if first_line and line.startswith("{"):
                    # Non-streaming JSON fallback
                    first_line = False
                    rest = resp.read()
                    tail = (
                        rest.decode("utf-8", errors="replace")
                        if isinstance(rest, (bytes, bytearray))
                        else str(rest)
                    )
                    parsed = json.loads(line + tail)
                    choices = parsed.get("choices") or []
                    if choices and isinstance(choices[0], dict):
                        msg = choices[0].get("message") or {}
                        text = msg.get("content")
                        if text and not local_cancel.is_set():
                            yield str(text)
                    break

                first_line = False
                if not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if data_str == "[DONE]":
                    break
                try:
                    chunk_obj = json.loads(data_str)
                except json.JSONDecodeError:
                    continue
                choices = chunk_obj.get("choices") or []
                if not choices or not isinstance(choices[0], dict):
                    continue
                delta = choices[0].get("delta") or {}
                content = delta.get("content")
                if content and not local_cancel.is_set():
                    yield str(content)
        except (urllib.error.URLError, OSError, TimeoutError, ValueError) as exc:
            if not local_cancel.is_set():
                yield (
                    f"[Local LM Studio] Request failed ({self.api_base}): {exc}. "
                    "Ensure LM Studio Local Server is running.\n"
                )
        finally:
            if resp is not None:
                try:
                    resp.close()
                except Exception:
                    pass
            with self._lock:
                if self._active_response is resp:
                    self._active_response = None
                if self._active_cancel is local_cancel:
                    self._active_cancel = None
