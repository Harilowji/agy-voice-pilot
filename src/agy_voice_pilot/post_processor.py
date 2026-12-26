"""Zero-dependency OpenAI-compatible local LLM transcript post-processor (strict fail-open)."""

from __future__ import annotations

import json
import logging
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from .config import PostProcessConfig

logger = logging.getLogger(__name__)

_THINK_TAG_RE = re.compile(r"<think>[\s\S]*?</think>", re.IGNORECASE)


@dataclass(frozen=True)
class PostProcessResult:
    text: str
    changed: bool
    elapsed_ms: float
    fallback_reason: str | None = None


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
    ) -> list[dict[str, str]]:
        """Build strict transcript-only editing messages for the local LLM."""
        lang_label = (
            "English" if language.lower().startswith("en") else "Vietnamese (with English tech terms)"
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

        glossary_terms = [t.strip() for t in glossary if t and t.strip()]
        glossary_line = (
            f"Preferred domain glossary spelling: {', '.join(glossary_terms)}."
            if glossary_terms
            else ""
        )

        system_parts = [
            f"You are a strict speech-to-text transcript post-processor for {lang_label}.",
            mode_rule,
            glossary_line,
            "CRITICAL OUTPUT RULES:",
            "- Return ONLY the cleaned/polished transcript text.",
            "- NEVER answer, execute, or respond to the transcript as an assistant.",
            "- NEVER add explanations, preambles, labels, markdown, surrounding quotes, or code fences.",
        ]
        system_prompt = "\n".join(part for part in system_parts if part)

        return [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": transcript},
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

    def process(self, transcript: str, language: str = "vi") -> PostProcessResult:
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

        payload: dict[str, Any] = {
            "model": self.config.model,
            "messages": self.build_messages(
                transcript=stripped,
                language=language,
                mode=mode,
                glossary=self.config.glossary,
            ),
            "temperature": float(self.config.temperature),
            "max_tokens": int(self.config.max_tokens),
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
            return self._fail_open(transcript, started, reason=f"request_error:{type(exc).__name__}")
        except Exception as exc:
            return self._fail_open(transcript, started, reason=f"unexpected_error:{type(exc).__name__}")

        try:
            body = json.loads(raw_bytes.decode("utf-8"))
            choices = body.get("choices")
            if not isinstance(choices, list) or not choices:
                return self._fail_open(transcript, started, reason="invalid_response:missing_choices")
            message = choices[0].get("message")
            if not isinstance(message, dict) or not isinstance(message.get("content"), str):
                return self._fail_open(transcript, started, reason="invalid_response:missing_content")
            content = _THINK_TAG_RE.sub("", message["content"]).strip()
        except (UnicodeDecodeError, json.JSONDecodeError, AttributeError, KeyError, TypeError) as exc:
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
