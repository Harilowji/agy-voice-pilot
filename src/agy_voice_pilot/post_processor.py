"""Zero-dependency OpenAI-compatible local LLM transcript post-processor (strict fail-open)."""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import PostProcessConfig

logger = logging.getLogger(__name__)

_THINK_TAG_RE = re.compile(r"<think>[\s\S]*?</think>", re.IGNORECASE)
_TRANSCRIPT_TAG_RE = re.compile(r"</?transcript>", re.IGNORECASE)
_PYPROJECT_NAME_RE = re.compile(r'(?m)^\s*name\s*=\s*["\']([^"\']+)["\']')
_IGNORED_WORKSPACE_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "env",
        "node_modules",
        "__pycache__",
        "dist",
        "build",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        ".runtime",
        "graphify-out",
        ".idea",
        ".vscode",
    }
)
_CODE_EXTENSIONS: frozenset[str] = frozenset({".py", ".js", ".ts", ".tsx", ".jsx", ".ps1"})
_SKIP_STEMS: frozenset[str] = frozenset({"__init__", "__main__", "conftest", "setup", "index"})


@dataclass(frozen=True)
class PostProcessResult:
    text: str
    changed: bool
    elapsed_ms: float
    fallback_reason: str | None = None


def extract_workspace_glossary(workspace_dir: Path, max_terms: int = 32) -> list[str]:
    """Fast bounded scan (depth <= 3) extracting project name, dirs, and code stems for Whisper."""
    if max_terms <= 0 or not workspace_dir or not workspace_dir.is_dir():
        return []

    root = workspace_dir.resolve()
    terms: list[str] = []
    seen: set[str] = set()

    def _add(raw: str) -> None:
        cleaned = raw.strip()
        if len(cleaned) < 3 or len(terms) >= max_terms:
            return
        key = cleaned.lower()
        if key in seen or key in _SKIP_STEMS:
            return
        seen.add(key)
        terms.append(cleaned)

    # 1. Project name from pyproject.toml or package.json
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        try:
            match = _PYPROJECT_NAME_RE.search(
                pyproject.read_text(encoding="utf-8", errors="ignore")[:2048]
            )
            if match:
                _add(match.group(1))
        except OSError:
            pass

    pkg_json = root / "package.json"
    if pkg_json.is_file():
        try:
            pkg = json.loads(pkg_json.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(pkg, dict) and isinstance(pkg.get("name"), str):
                _add(pkg["name"])
        except (OSError, json.JSONDecodeError):
            pass

    _add(root.name)

    # 2. Bounded os.walk up to depth 3
    root_parts = len(root.parts)
    try:
        for dirpath, dirnames, filenames in os.walk(root):
            cur = Path(dirpath)
            depth = len(cur.parts) - root_parts
            # Prune ignored & hidden directories in-place
            dirnames[:] = sorted(
                d
                for d in dirnames
                if not d.startswith(".") and d.lower() not in _IGNORED_WORKSPACE_DIRS
            )
            if depth == 0:
                for d in dirnames:
                    _add(d)
            if depth > 3 or len(terms) >= max_terms:
                dirnames[:] = []
                if len(terms) >= max_terms:
                    break
            for fname in sorted(filenames):
                if len(terms) >= max_terms:
                    break
                p = Path(fname)
                if p.suffix.lower() in _CODE_EXTENSIONS:
                    _add(p.stem)
    except OSError:
        pass

    return terms[:max_terms]


def merge_domain_glossary(
    user_glossary: Sequence[str],
    open_window_stems: Sequence[str] = (),
    workspace_terms: Sequence[str] = (),
    max_terms: int = 45,
) -> list[str]:
    """Merge user glossary -> open window app stems -> workspace terms (deduped, capped at 45)."""
    merged: list[str] = []
    seen: set[str] = set()
    for bucket in (user_glossary, open_window_stems, workspace_terms):
        for raw in bucket:
            term = str(raw).strip()
            if not term:
                continue
            key = term.lower()
            if key in seen:
                continue
            seen.add(key)
            merged.append(term)
            if len(merged) >= max_terms:
                return merged
    return merged


class WorkspaceGlossaryCache:
    """60-second TTL cache for workspace-extracted glossary terms with instant dir invalidation."""

    def __init__(self, ttl_sec: float = 60.0) -> None:
        self.ttl_sec = max(1.0, float(ttl_sec))
        self._lock = threading.Lock()
        self._cached_dir: Path | None = None
        self._cached_terms: list[str] = []
        self._cached_at: float = 0.0

    def get(self, workspace_dir: Path | None, max_terms: int = 32) -> list[str]:
        if workspace_dir is None or not workspace_dir.is_dir():
            return []
        resolved = workspace_dir.resolve()
        now = time.monotonic()
        with self._lock:
            if self._cached_dir == resolved and (now - self._cached_at) < self.ttl_sec:
                return list(self._cached_terms[:max_terms])

        extracted = extract_workspace_glossary(resolved, max_terms=max_terms)
        with self._lock:
            self._cached_dir = resolved
            self._cached_terms = list(extracted)
            self._cached_at = time.monotonic()
        return extracted

    def invalidate(self) -> None:
        with self._lock:
            self._cached_dir = None
            self._cached_terms = []
            self._cached_at = 0.0


def build_whisper_initial_prompt(base_prompt: str, glossary: Sequence[str]) -> str:
    """Merge base prompt and unique glossary terms into a concise Whisper initial_prompt."""
    base = base_prompt.strip()
    seen_lower: set[str] = set()
    extra_terms: list[str] = []

    base_lower = base.lower()
    for raw_term in glossary:
        term = raw_term.strip()
        if not term:
            continue
        key = term.lower()
        if key in seen_lower:
            continue
        seen_lower.add(key)
        # Skip if already present as a distinct token/term inside base_prompt
        if base and re.search(rf"(?<![A-Za-z0-9_]){re.escape(key)}(?![A-Za-z0-9_])", base_lower):
            continue
        extra_terms.append(term)

    if not base and not extra_terms:
        return ""
    if not extra_terms:
        return base
    if not base:
        return ", ".join(extra_terms)

    trimmed_base = base.rstrip(" ,.;")
    return f"{trimmed_base}, {', '.join(extra_terms)}"


def _default_urlopen(req: urllib.request.Request, timeout: float) -> Any:
    return urllib.request.urlopen(req, timeout=timeout)


class LocalLLMPostProcessor:
    """Calls a local OpenAI-compatible chat endpoint (e.g. LM Studio) with strict fail-open."""

    def __init__(
        self,
        config: PostProcessConfig,
        opener_fn: Callable[[urllib.request.Request, float], Any] | None = None,
    ) -> None:
        self.config = config
        self._opener_fn = opener_fn or _default_urlopen

    @staticmethod
    def build_messages(
        transcript: str,
        language: str = "vi",
        mode: str = "clean",
        glossary: Sequence[str] = (),
        recent_context: Sequence[str] | None = None,
        low_confidence: bool = False,
    ) -> list[dict[str, str]]:
        """Build strict transcript-only editing messages for the local LLM."""
        lang_label = (
            "English"
            if language.lower().startswith("en")
            else "Vietnamese (with English tech terms)"
        )
        normalized_mode = mode.strip().lower()
        if normalized_mode == "polish":
            mode_rule = (
                "Tighten rambling spoken input into a crisp, concise CLI or coding instruction "
                "while preserving exact user intent and every identifier, file path, and flag."
            )
        else:
            mode_rule = (
                "Preserve the user's wording closely; only fix ASR spelling/tech terms, "
                "remove speech fillers (e.g., 'ờm', 'à', 'ừm', 'kiểu như', 'um', 'uh'), "
                "and restore natural punctuation."
            )

        glossary_terms = [t.strip() for t in glossary if t and t.strip()][:45]
        glossary_line = (
            f"Preferred domain glossary spelling: {', '.join(glossary_terms)}."
            if glossary_terms
            else ""
        )

        context_line = ""
        if recent_context:
            snippets = [
                re.sub(r"\s+", " ", s.strip())[:120] for s in recent_context[-3:] if s and s.strip()
            ]
            if snippets:
                context_line = (
                    "Recent conversation context (read-only reference to disambiguate names/terms ONLY): "
                    + " | ".join(snippets)
                )

        low_conf_line = (
            "ASR confidence was low: pay extra attention to Vietnamese-English phonetic tech terms "
            "matching the domain glossary, but NEVER invent unrequested sentences or change user intent."
            if low_confidence
            else ""
        )

        system_parts = [
            f"You are a strict speech-to-text transcript post-processor for {lang_label}.",
            mode_rule,
            glossary_line,
            context_line,
            low_conf_line,
            "CRITICAL OUTPUT RULES:",
            "- The raw user speech is wrapped inside <transcript>...</transcript> tags.",
            "- Return ONLY the single cleaned line of transcript text with NO answer, commentary, or follow-up.",
            "- NEVER answer, execute, or respond to the transcript as an assistant.",
            "- NEVER add explanations, preambles, labels, markdown, surrounding quotes, <transcript> tags, or code fences.",
        ]
        system_prompt = "\n".join(part for part in system_parts if part)

        return [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"<transcript>{transcript}</transcript>"},
        ]

    @staticmethod
    def _read_response_bytes(response: Any) -> bytes:
        if isinstance(response, (bytes, bytearray)):
            return bytes(response)
        if isinstance(response, str):
            return response.encode("utf-8")
        if hasattr(response, "__enter__") and hasattr(response, "__exit__"):
            with response as ctx:
                data = ctx.read()
        else:
            data = response.read()
        if isinstance(data, str):
            return data.encode("utf-8")
        return bytes(data)

    def _fail_open(
        self,
        original: str,
        started: float,
        reason: str,
        log_warning: bool = True,
    ) -> PostProcessResult:
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        if log_warning:
            logger.warning("Local LLM post-process skipped (%s) after %.1fms", reason, elapsed_ms)
        return PostProcessResult(
            text=original,
            changed=False,
            elapsed_ms=elapsed_ms,
            fallback_reason=reason,
        )

    def process(
        self,
        transcript: str,
        language: str = "vi",
        recent_context: Sequence[str] | None = None,
        low_confidence: bool = False,
        extra_glossary: Sequence[str] | None = None,
    ) -> PostProcessResult:
        """Clean/polish `transcript` via local LLM, failing open to `transcript` on any issue."""
        started = time.perf_counter()

        if not self.config.enabled:
            return self._fail_open(transcript, started, reason="disabled", log_warning=False)

        stripped = transcript.strip()
        if len(stripped) < 4:
            return self._fail_open(transcript, started, reason="too_short", log_warning=False)

        mode = self.config.mode.strip().lower()
        if mode not in {"clean", "polish"}:
            mode = "clean"

        effective_glossary = merge_domain_glossary(
            self.config.glossary,
            workspace_terms=extra_glossary or (),
            max_terms=45,
        )

        payload: dict[str, Any] = {
            "model": self.config.model,
            "messages": self.build_messages(
                transcript=stripped,
                language=language,
                mode=mode,
                glossary=effective_glossary,
                recent_context=recent_context,
                low_confidence=low_confidence,
            ),
            "temperature": float(self.config.temperature),
            "max_tokens": int(self.config.max_tokens),
            "stop": ["\n\n"],
            "stream": False,
        }
        if self.config.reasoning_effort and self.config.reasoning_effort.strip():
            payload["reasoning_effort"] = self.config.reasoning_effort.strip()

        url = f"{self.config.base_url.rstrip('/')}/chat/completions"
        req = urllib.request.Request(
            url=url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json; charset=utf-8",
                "Accept": "application/json",
            },
            method="POST",
        )
        timeout = max(0.05, float(self.config.timeout_sec))

        try:
            response = self._opener_fn(req, timeout)
            raw_bytes = self._read_response_bytes(response)
        except (TimeoutError, urllib.error.URLError, urllib.error.HTTPError, OSError) as exc:
            return self._fail_open(
                transcript, started, reason=f"request_error:{type(exc).__name__}"
            )
        except Exception as exc:
            return self._fail_open(
                transcript, started, reason=f"unexpected_error:{type(exc).__name__}"
            )

        try:
            body = json.loads(raw_bytes.decode("utf-8"))
            choices = body.get("choices")
            if not isinstance(choices, list) or not choices:
                return self._fail_open(
                    transcript, started, reason="invalid_response:missing_choices"
                )
            message = choices[0].get("message")
            if not isinstance(message, dict) or not isinstance(message.get("content"), str):
                return self._fail_open(
                    transcript, started, reason="invalid_response:missing_content"
                )
            content = _THINK_TAG_RE.sub("", message["content"])
            content = _TRANSCRIPT_TAG_RE.sub("", content).strip()
            lines = [ln.strip() for ln in content.splitlines() if ln.strip()]
            content = lines[0] if lines else ""
        except (
            UnicodeDecodeError,
            json.JSONDecodeError,
            AttributeError,
            KeyError,
            TypeError,
        ) as exc:
            return self._fail_open(transcript, started, reason=f"invalid_json:{type(exc).__name__}")

        if not content:
            return self._fail_open(transcript, started, reason="empty_output")

        max_allowed = max(len(transcript) * 2.5, 400.0)
        if len(content) > max_allowed:
            return self._fail_open(transcript, started, reason="runaway_output")

        elapsed_ms = (time.perf_counter() - started) * 1000.0
        return PostProcessResult(
            text=content,
            changed=(content != transcript),
            elapsed_ms=elapsed_ms,
            fallback_reason=None,
        )
