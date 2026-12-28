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
        "input_device": None,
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
        "offline_fallback": True,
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
        "base_url": "http://127.0.0.1:1234/v1",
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
    "desktop_commander": {
        "enabled": True,
        "use_llm_intent_parser": True,
        "scan_start_menu": True,
        "confirm_destructive_only": True,
        "llm_timeout_sec": 0.8,
        "close_window_countdown_sec": 1.5,
        "apps": {
            "vscode": "code",
            "chrome": "chrome",
            "edge": "msedge",
            "terminal": "wt",
            "discord": "discord://",
            "notepad": "notepad",
            "explorer": "explorer",
        },
        "links": {
            "youtube": "https://youtube.com",
            "github": "https://github.com",
            "gmail": "https://mail.google.com",
        },
    },
    "ui": {
        "host": "127.0.0.1",
        "port": 8765,
        "auto_open_browser": True,
        "app_window_mode": True,
        "default_engine": "antigravity",
        "antigravity_mode": "cli",
        "workspace_dir": "",
        "workspace_profiles": {},
        "active_workspace_profile": "",
        "auto_read_tts": True,
        "show_mini_hud": False,
    },
    "memory": {
        "enabled": True,
        "max_context_chars": 600,
    },
    "call_mode": {
        "avatar_style": "mascot",
        "hands_free_silence_sec": 0.9,
        "hands_free_speech_threshold": 0.025,
        "hands_free_max_utterance_sec": 25.0,
        "barge_in_enabled": False,
        "barge_in_multiplier": 2.5,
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
    input_device: int | str | None = None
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
    offline_fallback: bool = True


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
    base_url: str = "http://127.0.0.1:1234/v1"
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
class DesktopCommanderConfig:
    enabled: bool = True
    use_llm_intent_parser: bool = True
    scan_start_menu: bool = True
    confirm_destructive_only: bool = True
    llm_timeout_sec: float = 0.8
    close_window_countdown_sec: float = 1.5
    apps: dict[str, str] = field(default_factory=dict)
    links: dict[str, str] = field(default_factory=dict)


@dataclass
class UiConfig:
    host: str = "127.0.0.1"
    port: int = 8765
    auto_open_browser: bool = True
    app_window_mode: bool = True
    default_engine: str = "antigravity"
    antigravity_mode: str = "cli"
    workspace_dir: str = ""
    workspace_profiles: dict[str, str] = field(default_factory=dict)
    active_workspace_profile: str = ""
    auto_read_tts: bool = True
    show_mini_hud: bool = False


@dataclass
class MemoryConfig:
    enabled: bool = True
    max_context_chars: int = 600


@dataclass
class CallModeConfig:
    avatar_style: str = "mascot"
    hands_free_silence_sec: float = 0.9
    hands_free_speech_threshold: float = 0.025
    hands_free_max_utterance_sec: float = 25.0
    barge_in_enabled: bool = False
    barge_in_multiplier: float = 2.5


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
    desktop_commander: DesktopCommanderConfig = field(default_factory=DesktopCommanderConfig)
    ui: UiConfig = field(default_factory=UiConfig)
    memory: MemoryConfig = field(default_factory=MemoryConfig)
    call_mode: CallModeConfig = field(default_factory=CallModeConfig)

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
    if env_map.get("AGY_VOICE_LLM_BASE_URL"):
        merged.setdefault("post_process", {})["base_url"] = (
            env_map["AGY_VOICE_LLM_BASE_URL"].strip()
        )
    if env_map.get("AGY_VOICE_UI_PORT"):
        try:
            merged.setdefault("ui", {})["port"] = int(env_map["AGY_VOICE_UI_PORT"].strip())
        except ValueError:
            pass
    if env_map.get("AGY_VOICE_AUTO_OPEN_BROWSER"):
        merged.setdefault("ui", {})["auto_open_browser"] = _parse_bool(
            env_map["AGY_VOICE_AUTO_OPEN_BROWSER"]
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

    raw_desktop_cmd = merged.get("desktop_commander")
    desktop_cmd_cfg = (
        DesktopCommanderConfig(**raw_desktop_cmd)
        if isinstance(raw_desktop_cmd, dict)
        else DesktopCommanderConfig()
    )

    raw_ui = merged.get("ui")
    ui_cfg = UiConfig(**raw_ui) if isinstance(raw_ui, dict) else UiConfig()

    raw_memory = merged.get("memory")
    memory_cfg = MemoryConfig(**raw_memory) if isinstance(raw_memory, dict) else MemoryConfig()

    raw_call_mode = merged.get("call_mode")
    call_mode_cfg = (
        CallModeConfig(**raw_call_mode) if isinstance(raw_call_mode, dict) else CallModeConfig()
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
        desktop_commander=desktop_cmd_cfg,
        ui=ui_cfg,
        memory=memory_cfg,
        call_mode=call_mode_cfg,
    )

    if create_dirs:
        cfg.ensure_directories()
    return cfg


_SAFE_EDITABLE_FIELDS: dict[str, set[str]] = {
    "stt": {"input_device"},
    "dispatcher": {"default_mode", "auto_send_countdown_sec"},
    "post_process": {
        "enabled",
        "base_url",
        "model",
        "mode",
        "timeout_sec",
        "temperature",
        "max_tokens",
        "reasoning_effort",
        "glossary",
    },
    "tts": {
        "enabled",
        "voice_vi",
        "voice_vi_alt",
        "voice_en",
        "rate",
        "volume",
        "offline_fallback",
    },
    "hotkeys": {"push_to_talk", "emergency_stop", "read_clipboard"},
    "voice_macros": {"enabled", "prompts"},
    "desktop_commander": {
        "enabled",
        "use_llm_intent_parser",
        "scan_start_menu",
        "confirm_destructive_only",
        "apps",
        "links",
    },
    "emergency_stop": {"mouse_corner_failsafe", "send_ctrl_c_on_stop", "beep_on_stop"},
    "ui": {
        "port",
        "default_engine",
        "antigravity_mode",
        "workspace_dir",
        "workspace_profiles",
        "active_workspace_profile",
        "auto_read_tts",
        "show_mini_hud",
        "app_window_mode",
    },
    "memory": {"enabled", "max_context_chars"},
    "call_mode": {
        "avatar_style",
        "hands_free_silence_sec",
        "hands_free_speech_threshold",
        "hands_free_max_utterance_sec",
        "barge_in_enabled",
        "barge_in_multiplier",
    },
}


def sanitize_editable_config_patch(patch: dict[str, Any]) -> dict[str, Any]:
    """Validate and filter user config edits strictly to safe, non-destructive settings."""
    if not isinstance(patch, dict):
        raise ValueError("Config update payload must be a JSON object")

    cleaned: dict[str, Any] = {}
    if "language" in patch:
        lang = str(patch["language"]).strip().lower()
        if lang not in {"vi", "en"}:
            raise ValueError("language must be 'vi' or 'en'")
        cleaned["language"] = lang

    for section, allowed_keys in _SAFE_EDITABLE_FIELDS.items():
        raw_section = patch.get(section)
        if raw_section is None:
            continue
        if not isinstance(raw_section, dict):
            raise ValueError(f"Section '{section}' must be an object")
        sec_clean: dict[str, Any] = {}
        for key, value in raw_section.items():
            if key not in allowed_keys:
                raise ValueError(f"Field '{section}.{key}' is not editable via UI")
            if section == "stt" and key == "input_device":
                if value is None or value == "":
                    sec_clean[key] = None
                elif isinstance(value, bool):
                    raise ValueError(
                        "stt.input_device must be an integer index, device name, or null"
                    )
                elif isinstance(value, int):
                    if value < 0:
                        raise ValueError("stt.input_device index must be >= 0")
                    sec_clean[key] = value
                elif isinstance(value, str):
                    stripped = value.strip()
                    if not stripped:
                        sec_clean[key] = None
                    elif stripped.isdigit():
                        sec_clean[key] = int(stripped)
                    else:
                        sec_clean[key] = stripped
                else:
                    raise ValueError(
                        "stt.input_device must be an integer index, device name, or null"
                    )
            elif section == "dispatcher" and key == "default_mode":
                val = str(value).strip().upper()
                if val not in {"SAFE_PASTE", "AUTO_SEND"}:
                    raise ValueError("dispatcher.default_mode must be SAFE_PASTE or AUTO_SEND")
                sec_clean[key] = val
            elif section == "post_process" and key == "mode":
                val = str(value).strip().lower()
                if val not in {"clean", "polish"}:
                    raise ValueError("post_process.mode must be 'clean' or 'polish'")
                sec_clean[key] = val
            elif section == "post_process" and key == "glossary":
                if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
                    raise ValueError("post_process.glossary must be a list of strings")
                sec_clean[key] = [x.strip() for x in value if x.strip()]
            elif section == "voice_macros" and key == "prompts":
                if not isinstance(value, dict) or not all(
                    isinstance(k, str) and isinstance(v, str) for k, v in value.items()
                ):
                    raise ValueError("voice_macros.prompts must be a string-to-string mapping")
                sec_clean[key] = {k.strip(): v.strip() for k, v in value.items() if k.strip()}
            elif section == "desktop_commander" and key == "confirm_destructive_only":
                sec_clean[key] = bool(value)
            elif section == "desktop_commander" and key in {"apps", "links"}:
                if not isinstance(value, dict) or not all(
                    isinstance(k, str) and isinstance(v, str) for k, v in value.items()
                ):
                    raise ValueError(f"desktop_commander.{key} must be a string-to-string mapping")
                sec_clean[key] = {
                    k.strip(): v.strip() for k, v in value.items() if k.strip() and v.strip()
                }
            elif section == "ui" and key == "port":
                port = int(value)
                if not (1024 <= port <= 65535):
                    raise ValueError("ui.port must be between 1024 and 65535")
                sec_clean[key] = port
            elif section == "ui" and key == "default_engine":
                eng = str(value).strip().lower()
                if eng not in {"lm_studio", "antigravity"}:
                    raise ValueError("ui.default_engine must be 'lm_studio' or 'antigravity'")
                sec_clean[key] = eng
            elif section == "ui" and key == "antigravity_mode":
                mode_val = str(value).strip().lower()
                if mode_val not in {"cli", "window_bridge"}:
                    raise ValueError("ui.antigravity_mode must be 'cli' or 'window_bridge'")
                sec_clean[key] = mode_val
            elif section == "ui" and key == "workspace_dir":
                sec_clean[key] = str(value).strip()
            elif section == "ui" and key == "active_workspace_profile":
                sec_clean[key] = str(value).strip()
            elif section == "ui" and key == "workspace_profiles":
                if not isinstance(value, dict) or not all(
                    isinstance(k, str) and isinstance(v, str) for k, v in value.items()
                ):
                    raise ValueError("ui.workspace_profiles must be a string-to-string mapping")
                sec_clean[key] = {
                    k.strip(): v.strip() for k, v in value.items() if k.strip() and v.strip()
                }
            elif section == "memory" and key == "enabled":
                sec_clean[key] = bool(value)
            elif section == "memory" and key == "max_context_chars":
                mc = int(value)
                if not (100 <= mc <= 2000):
                    raise ValueError("memory.max_context_chars must be between 100 and 2000")
                sec_clean[key] = mc
            elif section == "call_mode" and key == "avatar_style":
                style_val = str(value).strip().lower()
                if style_val not in {"mascot", "orb", "pngtuber"}:
                    raise ValueError(
                        "call_mode.avatar_style must be 'mascot', 'orb', or 'pngtuber'"
                    )
                sec_clean[key] = style_val
            elif section == "call_mode" and key == "barge_in_enabled":
                sec_clean[key] = bool(value)
            elif section == "call_mode" and key in {
                "hands_free_silence_sec",
                "hands_free_speech_threshold",
                "hands_free_max_utterance_sec",
                "barge_in_multiplier",
            }:
                fval = float(value)
                if fval <= 0.0:
                    raise ValueError(f"call_mode.{key} must be > 0")
                sec_clean[key] = fval
            else:
                sec_clean[key] = value
        if sec_clean:
            cleaned[section] = sec_clean
    return cleaned


def save_local_config_updates(local_path: Path, patch: dict[str, Any]) -> dict[str, Any]:
    """Atomically merge validated safe updates into config.local.json (UTF-8, no BOM)."""
    validated = sanitize_editable_config_patch(patch)
    existing: dict[str, Any] = {}
    if local_path.is_file():
        existing = _load_json_file(local_path)

    merged = _deep_merge(existing, validated)
    serialized = json.dumps(merged, indent=2, ensure_ascii=False) + "\n"
    # Validate round-trip JSON before touching disk
    json.loads(serialized)

    local_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = local_path.with_name(f"{local_path.name}.tmp.{os.getpid()}")
    tmp_path.write_text(serialized, encoding="utf-8")
    os.replace(tmp_path, local_path)
    return merged


def reset_local_config_editable_fields(local_path: Path) -> dict[str, Any]:
    """Reset editable preferences in config.local.json while preserving local `paths`."""
    existing: dict[str, Any] = {}
    if local_path.is_file():
        existing = _load_json_file(local_path)

    preserved: dict[str, Any] = {}
    if isinstance(existing.get("paths"), dict):
        preserved["paths"] = copy.deepcopy(existing["paths"])

    serialized = json.dumps(preserved, indent=2, ensure_ascii=False) + "\n"
    json.loads(serialized)

    local_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = local_path.with_name(f"{local_path.name}.tmp.{os.getpid()}")
    tmp_path.write_text(serialized, encoding="utf-8")
    os.replace(tmp_path, local_path)
    return preserved
