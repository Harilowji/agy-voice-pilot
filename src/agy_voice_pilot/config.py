"""Minimal v2 configuration with full backward compatibility for v1 config.local.json."""

from __future__ import annotations

import copy
import json
import os
import sys
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

DEFAULT_INITIAL_PROMPT_VI = (
    "Antigravity, /computer-use, GitHub, Windows, Playwright, PowerShell, "
    "VS Code, Chrome, npm, pytest, uv, PySide6."
)
DEFAULT_INITIAL_PROMPT_EN = (
    "Antigravity, /computer-use, GitHub, Windows, Playwright, PowerShell, "
    "VS Code, Chrome, npm, pytest, uv, PySide6."
)


def ensure_utf8_stdio() -> None:
    """Reconfigure stdout and stderr to UTF-8 when attached (safe under pythonw.exe)."""
    for stream in (sys.stdout, sys.stderr):
        if stream is None:
            continue
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


@dataclass
class SttConfig:
    model_size: str = "small"
    device: str = "auto"
    compute_type_cuda: str = "float16"
    compute_type_cpu: str = "int8"
    sample_rate: int = 16000
    beam_size: int = 3
    vad_filter: bool = True
    input_device: int | str | None = None
    initial_prompt: str = ""
    initial_prompt_vi: str = DEFAULT_INITIAL_PROMPT_VI
    initial_prompt_en: str = DEFAULT_INITIAL_PROMPT_EN


@dataclass
class TtsConfig:
    enabled: bool = True
    voice_vi: str = "vi-VN-HoaiMyNeural"
    voice_vi_alt: str = "vi-VN-NamMinhNeural"
    voice_en: str = "en-US-AriaNeural"
    rate: str = "+5%"
    volume: str = "+0%"
    offline_fallback: bool = True


@dataclass
class AppConfig:
    project_root: Path
    workspace_dir: Path
    temp_dir: Path
    whisper_model_dir: Path
    uv_cache_dir: Path | None = None
    language: str = "vi"
    stt: SttConfig = field(default_factory=SttConfig)
    tts: TtsConfig = field(default_factory=TtsConfig)
    toggle_hotkey: str = "alt+space"
    ptt_hotkey: str = "f9"
    default_computer_use: bool = False
    default_backend: str = "antigravity"
    local_api_base: str = "http://127.0.0.1:1234/v1"
    local_model: str = ""

    @property
    def active_voice(self) -> str:
        if self.language.lower().startswith("en"):
            return self.tts.voice_en
        return self.tts.voice_vi

    @property
    def active_initial_prompt(self) -> str:
        if self.stt.initial_prompt.strip():
            return self.stt.initial_prompt.strip()
        if self.language.lower().startswith("en"):
            return self.stt.initial_prompt_en
        return self.stt.initial_prompt_vi

    def ensure_directories(self) -> None:
        self.whisper_model_dir.mkdir(parents=True, exist_ok=True)
        self.temp_dir.mkdir(parents=True, exist_ok=True)
        if self.uv_cache_dir is not None:
            self.uv_cache_dir.mkdir(parents=True, exist_ok=True)


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def _resolve_path(raw: str, base_dir: Path) -> Path:
    expanded = os.path.expandvars(os.path.expanduser(raw))
    path = Path(expanded)
    if not path.is_absolute():
        path = (base_dir / path).resolve()
    return path


def _parse_bool(raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def _filter_dataclass_kwargs(cls: type[Any], raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    valid = {f.name for f in fields(cls)}
    return {k: v for k, v in raw.items() if k in valid}


def find_project_root(start_dir: Path | None = None) -> Path:
    """Locate repository root containing pyproject.toml or config.example.json."""
    candidates: list[Path] = []
    if start_dir is not None:
        candidates.append(start_dir.resolve())
    candidates.append(Path.cwd().resolve())
    candidates.append(Path(__file__).resolve().parents[2])

    for candidate in candidates:
        for current in (candidate, *candidate.parents):
            if (current / "pyproject.toml").is_file() or (
                current / "config.example.json"
            ).is_file():
                return current
    return Path.cwd().resolve()


def _load_json_dict(path: Path) -> dict[str, Any]:
    loaded = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return loaded


def load_config(
    project_root: Path | None = None,
    example_path: Path | None = None,
    local_path: Path | None = None,
    env: dict[str, str] | None = None,
    create_dirs: bool = True,
) -> AppConfig:
    """Load defaults, optional config.example.json, config.local.json, and AGY_VOICE_* env vars."""
    root = find_project_root(project_root)
    base_file = example_path or (root / "config.example.json")
    override_file = local_path or (root / "config.local.json")
    env_map = os.environ if env is None else env

    merged: dict[str, Any] = {}
    if base_file.is_file():
        merged = _deep_merge(merged, _load_json_dict(base_file))
    if override_file.is_file():
        merged = _deep_merge(merged, _load_json_dict(override_file))

    paths_sec = merged.get("paths") if isinstance(merged.get("paths"), dict) else {}
    ui_sec = merged.get("ui") if isinstance(merged.get("ui"), dict) else {}
    hotkeys_sec = merged.get("hotkeys") if isinstance(merged.get("hotkeys"), dict) else {}

    language = str(merged.get("language", "vi") or "vi").strip()
    if env_map.get("AGY_VOICE_LANGUAGE"):
        language = env_map["AGY_VOICE_LANGUAGE"].strip()

    raw_workspace = str(
        env_map.get("AGY_VOICE_WORKSPACE_DIR")
        or merged.get("workspace_dir")
        or ui_sec.get("workspace_dir")
        or ""
    ).strip()
    workspace_dir = _resolve_path(raw_workspace, root) if raw_workspace else root

    raw_temp = str(
        env_map.get("AGY_VOICE_TEMP_DIR")
        or merged.get("temp_dir")
        or paths_sec.get("temp_dir")
        or "./.runtime/temp"
    ).strip()
    temp_dir = _resolve_path(raw_temp, root)

    raw_models = str(
        env_map.get("AGY_VOICE_WHISPER_MODEL_DIR")
        or merged.get("whisper_model_dir")
        or paths_sec.get("whisper_model_dir")
        or "./.runtime/models"
    ).strip()
    whisper_model_dir = _resolve_path(raw_models, root)

    raw_uv_cache = str(
        env_map.get("AGY_VOICE_UV_CACHE_DIR")
        or merged.get("uv_cache_dir")
        or paths_sec.get("uv_cache_dir")
        or ""
    ).strip()
    uv_cache_dir = _resolve_path(raw_uv_cache, root) if raw_uv_cache else None

    stt_kwargs = _filter_dataclass_kwargs(SttConfig, merged.get("stt"))
    if env_map.get("AGY_VOICE_STT_DEVICE"):
        stt_kwargs["device"] = env_map["AGY_VOICE_STT_DEVICE"].strip()
    stt_cfg = SttConfig(**stt_kwargs)

    tts_kwargs = _filter_dataclass_kwargs(TtsConfig, merged.get("tts"))
    if env_map.get("AGY_VOICE_TTS_VOICE"):
        lang_key = "voice_en" if language.lower().startswith("en") else "voice_vi"
        tts_kwargs[lang_key] = env_map["AGY_VOICE_TTS_VOICE"].strip()
    tts_cfg = TtsConfig(**tts_kwargs)

    toggle_hotkey = str(
        env_map.get("AGY_VOICE_TOGGLE_HOTKEY")
        or merged.get("toggle_hotkey")
        or hotkeys_sec.get("toggle_pill")
        or "alt+space"
    ).strip()

    ptt_hotkey = str(
        env_map.get("AGY_VOICE_PTT_HOTKEY")
        or merged.get("ptt_hotkey")
        or hotkeys_sec.get("push_to_talk")
        or "f9"
    ).strip()

    if "AGY_VOICE_DEFAULT_COMPUTER_USE" in env_map and env_map["AGY_VOICE_DEFAULT_COMPUTER_USE"]:
        default_computer_use = _parse_bool(env_map["AGY_VOICE_DEFAULT_COMPUTER_USE"])
    elif "default_computer_use" in merged:
        default_computer_use = _parse_bool(merged["default_computer_use"])
    else:
        default_computer_use = False

    raw_backend = (
        str(
            env_map.get("AGY_VOICE_DEFAULT_BACKEND")
            or merged.get("default_backend")
            or "antigravity"
        )
        .strip()
        .lower()
    )
    default_backend = "local" if raw_backend == "local" else "antigravity"

    local_api_base = (
        str(
            env_map.get("AGY_VOICE_LOCAL_API_BASE")
            or merged.get("local_api_base")
            or "http://127.0.0.1:1234/v1"
        )
        .strip()
        .rstrip("/")
    )

    local_model = str(
        env_map.get("AGY_VOICE_LOCAL_MODEL") or merged.get("local_model") or ""
    ).strip()

    cfg = AppConfig(
        project_root=root,
        workspace_dir=workspace_dir,
        temp_dir=temp_dir,
        whisper_model_dir=whisper_model_dir,
        uv_cache_dir=uv_cache_dir,
        language=language,
        stt=stt_cfg,
        tts=tts_cfg,
        toggle_hotkey=toggle_hotkey,
        ptt_hotkey=ptt_hotkey,
        default_computer_use=default_computer_use,
        default_backend=default_backend,
        local_api_base=local_api_base,
        local_model=local_model,
    )
    if create_dirs:
        cfg.ensure_directories()
    return cfg
