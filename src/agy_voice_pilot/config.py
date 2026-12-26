"""Configuration loading with layered defaults, local overrides, and env variables."""

from __future__ import annotations

import copy
import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def ensure_utf8_stdio() -> None:
    """Reconfigure stdout and stderr to UTF-8 when supported."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


DEFAULT_CONFIG_DICT: dict[str, Any] = {
    "language": "vi",
    "paths": {
        "whisper_model_dir": "./.runtime/models",
        "temp_dir": "./.runtime/temp",
        "reply_file": "reply.txt",
        "uv_cache_dir": "",
    },
    "stt": {
        "model_size": "small",
        "device": "auto",
        "compute_type_cuda": "float16",
        "compute_type_cpu": "int8",
        "sample_rate": 16000,
        "beam_size": 3,
        "vad_filter": True,
        "initial_prompt": "",
        "initial_prompt_vi": (
            "Antigravity, GitHub, Windows, CapCut, Playwright, PowerShell, "
            "VS Code, Chrome, npm, pytest, uvx, windows-mcp, dừng lại, hủy, ngưng, tắt ngay."
        ),
        "initial_prompt_en": (
            "Antigravity, GitHub, Windows, CapCut, Playwright, PowerShell, "
            "VS Code, Chrome, npm, pytest, uvx, windows-mcp, stop, abort, cancel."
        ),
    },
    "tts": {
        "enabled": True,
        "voice_vi": "vi-VN-HoaiMyNeural",
        "voice_vi_alt": "vi-VN-NamMinhNeural",
        "voice_en": "en-US-AriaNeural",
        "rate": "+5%",
        "volume": "+0%",
        "watch_reply_file": True,
        "reply_poll_interval_sec": 0.4,
    },
    "hotkeys": {
        "push_to_talk": "f9",
        "emergency_stop": "f12",
        "read_clipboard": "ctrl+alt+r",
    },
    "emergency_stop": {
        "mouse_corner_failsafe": True,
        "corner_threshold_px": 5,
        "corner_hold_sec": 0.25,
        "corner_poll_interval_sec": 0.025,
        "voice_guard_default_enabled": False,
        "voice_guard_chunk_sec": 1.4,
        "voice_guard_rms_threshold": 0.025,
        "send_ctrl_c_on_stop": True,
        "beep_on_stop": True,
        "stop_keywords": [
            "dừng",
            "dừng lại",
            "dừng ngay",
            "stop",
            "hủy",
            "hủy bỏ",
            "ngưng",
            "tắt ngay",
            "abort",
            "cancel",
        ],
    },
    "dispatcher": {
        "default_mode": "SAFE_PASTE",
        "auto_send_countdown_sec": 1.2,
        "restore_clipboard": False,
        "strict_whitelist_in_safe_paste": False,
        "window_whitelist": [
            "Antigravity",
            "WindowsTerminal",
            "Code",
            "pwsh",
            "powershell",
            "cmd",
        ],
        "game_blocklist": [
            "VALORANT-Win64-Shipping",
            "Valorant",
            "TslGame",
            "PUBG",
            "RiotClientServices",
            "League of Legends",
            "cs2",
            "Counter-Strike",
            "EasyAntiCheat",
            "BEService",
        ],
    },
    "hud": {
        "opacity": 0.92,
        "margin_right": 24,
        "margin_top": 24,
    },
    "post_process": {
        "enabled": False,
        "base_url": "http://localhost:1234/v1",
        "model": "qwen/qwen3-14b",
        "mode": "clean",
        "timeout_sec": 0.8,
        "temperature": 0.15,
        "max_tokens": 256,
        "reasoning_effort": "none",
        "glossary": [
            "Antigravity",
            "pytest",
            "ruff",
            "uv",
            "pyproject.toml",
            "LM Studio",
        ],
    },
    "voice_macros": {
        "enabled": True,
        "prompts": {
            "review diff": "Review the current git diff for bugs, edge cases, and missing tests.",
            "kiểm tra test": "Chạy ruff check và pytest rồi tóm tắt kết quả ngắn gọn.",
        },
    },
}

FLAT_PATH_KEYS = ("whisper_model_dir", "temp_dir", "reply_file", "uv_cache_dir")


@dataclass
class PathsConfig:
    whisper_model_dir: Path
    temp_dir: Path
    reply_file: str = "reply.txt"
    uv_cache_dir: Path | None = None

    @property
    def reply_file_path(self) -> Path:
        candidate = Path(self.reply_file)
        if candidate.is_absolute():
            return candidate
        return self.temp_dir / candidate


@dataclass
class SttConfig:
    model_size: str = "small"
    device: str = "auto"
    compute_type_cuda: str = "float16"
    compute_type_cpu: str = "int8"
    sample_rate: int = 16000
    beam_size: int = 3
    vad_filter: bool = True
    initial_prompt: str = ""
    initial_prompt_vi: str = ""
    initial_prompt_en: str = ""


@dataclass
class TtsConfig:
    enabled: bool = True
    voice_vi: str = "vi-VN-HoaiMyNeural"
    voice_vi_alt: str = "vi-VN-NamMinhNeural"
    voice_en: str = "en-US-AriaNeural"
    rate: str = "+5%"
    volume: str = "+0%"
    watch_reply_file: bool = True
    reply_poll_interval_sec: float = 0.4


@dataclass
class HotkeysConfig:
    push_to_talk: str = "f9"
    emergency_stop: str = "f12"
    read_clipboard: str = "ctrl+alt+r"


@dataclass
class EmergencyStopConfig:
    mouse_corner_failsafe: bool = True
    corner_threshold_px: int = 5
    corner_hold_sec: float = 0.25
    corner_poll_interval_sec: float = 0.025
    voice_guard_default_enabled: bool = False
    voice_guard_chunk_sec: float = 1.4
    voice_guard_rms_threshold: float = 0.025
    send_ctrl_c_on_stop: bool = True
    beep_on_stop: bool = True
    stop_keywords: list[str] = field(default_factory=list)


@dataclass
class DispatcherConfig:
    default_mode: str = "SAFE_PASTE"
    auto_send_countdown_sec: float = 1.2
    restore_clipboard: bool = False
    strict_whitelist_in_safe_paste: bool = False
    window_whitelist: list[str] = field(default_factory=list)
    game_blocklist: list[str] = field(default_factory=list)


@dataclass
class HudConfig:
    opacity: float = 0.92
    margin_right: int = 24
    margin_top: int = 24


@dataclass
class PostProcessConfig:
    enabled: bool = False
    base_url: str = "http://localhost:1234/v1"
    model: str = "qwen/qwen3-14b"
    mode: str = "clean"
    timeout_sec: float = 0.8
    temperature: float = 0.15
    max_tokens: int = 256
    reasoning_effort: str = "none"
    glossary: list[str] = field(default_factory=list)


@dataclass
class VoiceMacrosConfig:
    enabled: bool = True
    prompts: dict[str, str] = field(default_factory=dict)


@dataclass
class AppConfig:
    project_root: Path
    language: str
    paths: PathsConfig
    stt: SttConfig
    tts: TtsConfig
    hotkeys: HotkeysConfig
    emergency_stop: EmergencyStopConfig
    dispatcher: DispatcherConfig
    hud: HudConfig
    post_process: PostProcessConfig = field(default_factory=PostProcessConfig)
    voice_macros: VoiceMacrosConfig = field(default_factory=VoiceMacrosConfig)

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
        self.paths.whisper_model_dir.mkdir(parents=True, exist_ok=True)
        self.paths.temp_dir.mkdir(parents=True, exist_ok=True)
        if self.paths.uv_cache_dir is not None:
            self.paths.uv_cache_dir.mkdir(parents=True, exist_ok=True)


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def _normalize_flat_overrides(data: dict[str, Any]) -> dict[str, Any]:
    normalized = copy.deepcopy(data)
    paths_section = normalized.setdefault("paths", {})
    if not isinstance(paths_section, dict):
        paths_section = {}
        normalized["paths"] = paths_section
    for key in FLAT_PATH_KEYS:
        if key in normalized:
            paths_section[key] = normalized.pop(key)
    return normalized


def _resolve_path(raw: str, base_dir: Path) -> Path:
    expanded = os.path.expandvars(os.path.expanduser(raw))
    path = Path(expanded)
    if not path.is_absolute():
        path = (base_dir / path).resolve()
    return path


def _parse_bool(raw: str) -> bool:
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def find_project_root(start_dir: Path | None = None) -> Path:
    """Locate repository root containing config.example.json or pyproject.toml."""
    candidates: list[Path] = []
    if start_dir is not None:
        candidates.append(start_dir.resolve())
    candidates.append(Path.cwd().resolve())
    package_root = Path(__file__).resolve().parents[2]
    candidates.append(package_root)

    for candidate in candidates:
        for current in (candidate, *candidate.parents):
            if (current / "config.example.json").is_file() or (
                current / "pyproject.toml"
            ).is_file():
                return current
    return Path.cwd().resolve()


def _load_json_file(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    loaded = json.loads(text)
    if not isinstance(loaded, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return _normalize_flat_overrides(loaded)


def load_config(
    project_root: Path | None = None,
    example_path: Path | None = None,
    local_path: Path | None = None,
    env: dict[str, str] | None = None,
    create_dirs: bool = True,
) -> AppConfig:
    """Load config.example.json, merge config.local.json (if present) and AGY_VOICE_* env vars."""
    root = find_project_root(project_root)
    base_file = example_path or (root / "config.example.json")
    override_file = local_path or (root / "config.local.json")
    env_map = os.environ if env is None else env

    merged = copy.deepcopy(DEFAULT_CONFIG_DICT)
    if base_file.is_file():
        merged = _deep_merge(merged, _load_json_file(base_file))
    if override_file.is_file():
        merged = _deep_merge(merged, _load_json_file(override_file))

    # Apply AGY_VOICE_* environment variable overrides
    if env_map.get("AGY_VOICE_LANGUAGE"):
        merged["language"] = env_map["AGY_VOICE_LANGUAGE"].strip()
    if env_map.get("AGY_VOICE_WHISPER_MODEL_DIR"):
        merged["paths"]["whisper_model_dir"] = env_map["AGY_VOICE_WHISPER_MODEL_DIR"].strip()
    if env_map.get("AGY_VOICE_TEMP_DIR"):
        merged["paths"]["temp_dir"] = env_map["AGY_VOICE_TEMP_DIR"].strip()
    if env_map.get("AGY_VOICE_REPLY_FILE"):
        merged["paths"]["reply_file"] = env_map["AGY_VOICE_REPLY_FILE"].strip()
    if env_map.get("AGY_VOICE_UV_CACHE_DIR"):
        merged["paths"]["uv_cache_dir"] = env_map["AGY_VOICE_UV_CACHE_DIR"].strip()
    if env_map.get("AGY_VOICE_STT_DEVICE"):
        merged["stt"]["device"] = env_map["AGY_VOICE_STT_DEVICE"].strip()
    if env_map.get("AGY_VOICE_TTS_VOICE"):
        lang_key = "voice_en" if merged["language"].lower().startswith("en") else "voice_vi"
        merged["tts"][lang_key] = env_map["AGY_VOICE_TTS_VOICE"].strip()
    if env_map.get("AGY_VOICE_DISPATCH_MODE"):
        merged["dispatcher"]["default_mode"] = env_map["AGY_VOICE_DISPATCH_MODE"].strip().upper()
    if env_map.get("AGY_VOICE_MOUSE_CORNER_FAILSAFE"):
        merged["emergency_stop"]["mouse_corner_failsafe"] = _parse_bool(
            env_map["AGY_VOICE_MOUSE_CORNER_FAILSAFE"]
        )
    if env_map.get("AGY_VOICE_POST_PROCESS_ENABLED"):
        merged.setdefault("post_process", {})["enabled"] = _parse_bool(
            env_map["AGY_VOICE_POST_PROCESS_ENABLED"]
        )
    if env_map.get("AGY_VOICE_POST_PROCESS_MODE"):
        merged.setdefault("post_process", {})["mode"] = (
            env_map["AGY_VOICE_POST_PROCESS_MODE"].strip().lower()
        )

    raw_paths = merged["paths"]
    uv_cache_raw = str(raw_paths.get("uv_cache_dir", "") or "").strip()
    paths_cfg = PathsConfig(
        whisper_model_dir=_resolve_path(str(raw_paths["whisper_model_dir"]), root),
        temp_dir=_resolve_path(str(raw_paths["temp_dir"]), root),
        reply_file=str(raw_paths.get("reply_file", "reply.txt")),
        uv_cache_dir=_resolve_path(uv_cache_raw, root) if uv_cache_raw else None,
    )

    raw_post_process = merged.get("post_process")
    post_process_cfg = (
        PostProcessConfig(**raw_post_process)
        if isinstance(raw_post_process, dict)
        else PostProcessConfig()
    )

    raw_voice_macros = merged.get("voice_macros")
    voice_macros_cfg = (
        VoiceMacrosConfig(**raw_voice_macros)
        if isinstance(raw_voice_macros, dict)
        else VoiceMacrosConfig()
    )

    cfg = AppConfig(
        project_root=root,
        language=str(merged.get("language", "vi")),
        paths=paths_cfg,
        stt=SttConfig(**merged["stt"]),
        tts=TtsConfig(**merged["tts"]),
        hotkeys=HotkeysConfig(**merged["hotkeys"]),
        emergency_stop=EmergencyStopConfig(**merged["emergency_stop"]),
        dispatcher=DispatcherConfig(**merged["dispatcher"]),
        hud=HudConfig(**merged["hud"]),
        post_process=post_process_cfg,
        voice_macros=voice_macros_cfg,
    )

    if create_dirs:
        cfg.ensure_directories()
    return cfg
