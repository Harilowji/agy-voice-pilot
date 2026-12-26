"""Local Voice Macros & Built-in Control Intent Router."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .config import VoiceMacrosConfig

logger = logging.getLogger(__name__)

MacroAction = Literal[
    "mute_tts",
    "read_clipboard",
    "set_mode_safe",
    "set_mode_auto",
    "expand_prompt",
]

_STRIP_PUNCT_RE = re.compile(r"[^\w\sÀ-ỹ]", re.UNICODE)

_BUILTIN_CONTROL_INTENTS: dict[str, MacroAction] = {
    "im lặng": "mute_tts",
    "ngưng đọc": "mute_tts",
    "be quiet": "mute_tts",
    "mute tts": "mute_tts",
    "đọc clipboard": "read_clipboard",
    "đọc lại": "read_clipboard",
    "read clipboard": "read_clipboard",
    "chế độ an toàn": "set_mode_safe",
    "safe mode": "set_mode_safe",
    "safe paste": "set_mode_safe",
    "bật auto send": "set_mode_auto",
    "auto send": "set_mode_auto",
    "tự động gửi": "set_mode_auto",
}


def normalize_macro_phrase(text: str) -> str:
    """Lowercase, strip punctuation, and collapse whitespace for strict phrase matching."""
    cleaned = _STRIP_PUNCT_RE.sub(" ", text.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


@dataclass(frozen=True)
class MacroMatch:
    action: MacroAction
    trigger: str
    payload: str = ""


class VoiceMacroRouter:
    """Routes short local control intents and custom prompt macros before LLM rewriting."""

    def __init__(
        self,
        config: VoiceMacrosConfig,
        base_dir: Path | None = None,
    ) -> None:
        self.config = config
        self.base_dir = base_dir.resolve() if base_dir is not None else None
        self._prompt_map: dict[str, tuple[str, str]] = {}
        for raw_trigger, raw_value in config.prompts.items():
            norm = normalize_macro_phrase(raw_trigger)
            if norm and raw_value and raw_value.strip():
                self._prompt_map[norm] = (raw_trigger, raw_value.strip())

    def _load_safe_file_prompt(self, rel_spec: str) -> str | None:
        if self.base_dir is None:
            logger.warning("Cannot resolve file macro %r without base_dir", rel_spec)
            return None

        raw_rel = rel_spec.strip()
        if not raw_rel:
            return None

        candidate_rel = Path(raw_rel)
        if candidate_rel.is_absolute() or ".." in candidate_rel.parts:
            logger.warning("Rejected unsafe macro file path: %r", rel_spec)
            return None

        resolved = (self.base_dir / candidate_rel).resolve()
        try:
            resolved.relative_to(self.base_dir)
        except ValueError:
            logger.warning("Rejected macro file path escaping base_dir: %r", rel_spec)
            return None

        if not resolved.is_file():
            logger.warning("Macro file not found: %s", resolved)
            return None

        try:
            content = resolved.read_text(encoding="utf-8").strip()
            return content or None
        except OSError as exc:
            logger.warning("Failed to read macro file %s: %s", resolved, exc)
            return None

    def match(self, transcript: str) -> MacroMatch | None:
        """Match short built-in control intents or exact custom prompt macros."""
        if not self.config.enabled:
            return None

        normalized = normalize_macro_phrase(transcript)
        if not normalized:
            return None

        tokens = normalized.split()

        # 1. Built-in control intents (strict short-phrase match only: <= 4 words)
        if len(tokens) <= 4:
            builtin_action = _BUILTIN_CONTROL_INTENTS.get(normalized)
            if builtin_action is not None:
                return MacroMatch(action=builtin_action, trigger=normalized)

        # 2. Custom prompt macros (exact case-insensitive normalized trigger match)
        custom = self._prompt_map.get(normalized)
        if custom is not None:
            raw_trigger, raw_value = custom
            if raw_value.lower().startswith("file:"):
                expanded = self._load_safe_file_prompt(raw_value[5:])
                if expanded is None:
                    return None
                return MacroMatch(action="expand_prompt", trigger=raw_trigger, payload=expanded)
            return MacroMatch(action="expand_prompt", trigger=raw_trigger, payload=raw_value)

        return None
