"""Zero-dependency OpenAI-compatible streaming client for LM Studio & progressive TTS buffering."""

from __future__ import annotations

import json
import logging
import re
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator, Sequence
from typing import Any

logger = logging.getLogger(__name__)

_SENTENCE_END_RE = re.compile(r"(?<=[.!?…\n])\s*")


def _default_urlopen(req: urllib.request.Request, timeout: float) -> Any:
    return urllib.request.urlopen(req, timeout=timeout)


def list_models(
    base_url: str,
    timeout_sec: float = 2.0,
    opener_fn: Callable[[urllib.request.Request, float], Any] | None = None,
) -> list[str]:
    """Query GET {base_url}/models and return sorted model IDs (empty list if offline)."""
    url = f"{base_url.rstrip('/')}/models"
    req = urllib.request.Request(
        url=url,
        headers={"Accept": "application/json"},
        method="GET",
    )
    open_fn = opener_fn or _default_urlopen
    try:
        resp = open_fn(req, max(0.2, float(timeout_sec)))
        if hasattr(resp, "__enter__") and hasattr(resp, "__exit__"):
            with resp as ctx:
                raw = ctx.read()
        else:
            raw = resp.read()
        data = json.loads(raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw))
        items = data.get("data") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return []
        ids = [
            str(item["id"]).strip() for item in items if isinstance(item, dict) and item.get("id")
        ]
        return sorted(dict.fromkeys(ids))
    except Exception as exc:
        logger.debug("Could not fetch LM Studio models from %s: %s", url, exc)
        return []


def build_multimodal_user_content(
    text: str,
    image_data_urls: Sequence[str] = (),
) -> str | list[dict[str, Any]]:
    """Format user message content as plain string or OpenAI-compatible multimodal array."""
    urls = [u for u in image_data_urls if u and u.startswith("data:image/")]
    if not urls:
        return text
    parts: list[dict[str, Any]] = [{"type": "text", "text": text}]
    for url in urls:
        parts.append({"type": "image_url", "image_url": {"url": url}})
    return parts


def stream_chat_completion(
    base_url: str,
    model: str,
    messages: Sequence[dict[str, Any]],
    temperature: float = 0.4,
    max_tokens: int = 1024,
    reasoning_effort: str = "none",
    timeout_sec: float = 60.0,
    cancel_event: threading.Event | None = None,
    opener_fn: Callable[[urllib.request.Request, float], Any] | None = None,
) -> Iterator[str]:
    """Stream token deltas from OpenAI-compatible POST {base_url}/chat/completions."""
    payload: dict[str, Any] = {
        "model": model,
        "messages": list(messages),
        "temperature": float(temperature),
        "max_tokens": int(max_tokens),
        "stream": True,
    }
    if reasoning_effort and reasoning_effort.strip():
        payload["reasoning_effort"] = reasoning_effort.strip()

    url = f"{base_url.rstrip('/')}/chat/completions"
    req = urllib.request.Request(
        url=url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "text/event-stream",
        },
        method="POST",
    )
    open_fn = opener_fn or _default_urlopen
    resp = open_fn(req, max(1.0, float(timeout_sec)))

    def _iter_lines(stream_obj: Any) -> Iterator[str]:
        for raw_line in stream_obj:
            if cancel_event is not None and cancel_event.is_set():
                break
            if isinstance(raw_line, (bytes, bytearray)):
                line = raw_line.decode("utf-8", errors="replace").strip()
            else:
                line = str(raw_line).strip()
            if not line or not line.startswith("data:"):
                continue
            data_str = line[5:].strip()
            if data_str == "[DONE]":
                break
            try:
                chunk = json.loads(data_str)
            except json.JSONDecodeError:
                continue
            choices = chunk.get("choices")
            if not isinstance(choices, list) or not choices:
                continue
            delta = choices[0].get("delta")
            if isinstance(delta, dict):
                token = delta.get("content")
                if isinstance(token, str) and token:
                    yield token
            else:
                msg = choices[0].get("message")
                if isinstance(msg, dict) and isinstance(msg.get("content"), str) and msg["content"]:
                    yield msg["content"]

    if hasattr(resp, "__enter__") and hasattr(resp, "__exit__"):
        with resp as ctx:
            yield from _iter_lines(ctx)
    else:
        yield from _iter_lines(resp)


class SentenceStreamBuffer:
    """Buffers streaming LLM tokens, strips <think> blocks, and flushes completed sentences for TTS."""

    def __init__(self, min_sentence_chars: int = 24) -> None:
        self.min_sentence_chars = max(8, int(min_sentence_chars))
        self._buf = ""
        self._in_think = False

    def push(self, token: str) -> list[str]:
        """Add streamed token delta; return list of completed sentences ready to speak."""
        if not token:
            return []
        self._buf += token
        self._strip_think_segments()
        if self._in_think:
            return []

        ready: list[str] = []
        while True:
            match = re.search(r"[.!?…\n]", self._buf)
            if match is None:
                break
            end_idx = match.end()
            candidate = self._buf[:end_idx].strip()
            rest = self._buf[end_idx:]
            if len(candidate) < self.min_sentence_chars and "\n" not in candidate:
                # Wait for more text so tiny fragments aren't spoken individually
                next_match = re.search(r"[.!?…\n]", rest)
                if next_match is None:
                    break
                end_idx = end_idx + next_match.end()
                candidate = self._buf[:end_idx].strip()
                rest = self._buf[end_idx:]
            self._buf = rest.lstrip()
            if candidate:
                ready.append(candidate)
        return ready

    def flush(self) -> str:
        """Flush remaining buffered text when stream ends."""
        self._strip_think_segments()
        if self._in_think:
            self._buf = ""
            return ""
        rem = self._buf.strip()
        self._buf = ""
        return rem

    def _strip_think_segments(self) -> None:
        while True:
            if self._in_think:
                close_idx = self._buf.lower().find("</think>")
                if close_idx == -1:
                    # Keep only tail in case closing tag is split across tokens
                    self._buf = self._buf[-8:]
                    return
                self._buf = self._buf[close_idx + 8 :]
                self._in_think = False
            else:
                open_idx = self._buf.lower().find("<think>")
                if open_idx == -1:
                    return
                prefix = self._buf[:open_idx]
                tail = self._buf[open_idx + 7 :]
                close_idx = tail.lower().find("</think>")
                if close_idx != -1:
                    self._buf = prefix + tail[close_idx + 8 :]
                else:
                    # Emit nothing further until closing tag arrives; keep prefix if already complete
                    self._buf = prefix
                    self._in_think = True
                    return
