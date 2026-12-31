# Changelog

All notable changes to **`agy-voice-pilot`** are documented in this file.

## [2.2.0] - 2026-12-31

### Added
- **Windows UI Automation Number Overlay (`ui_inspector.py`, `overlay_ui.py`):** 0-token `show numbers` / `hiện số` -> `click <N>` / `bấm <N>` (plus double/right click) with bounded `<350ms` foreground inspection, click-through badges, and 2K/mixed-DPI multi-monitor mapping.
- **On-Screen Highlight Mode:** `highlight <name>` / `chỉ <name>` draws a 4-second glowing cyan callout around matching UI controls without clicking.

## [2.1.0] - 2026-12-31

### Added
- **Local Command Router (`local_commands.py`):** `<25ms`, 0-token VN/EN commands for quick folders, Win32 volume/media keys, wheel scroll, safe hotkeys, and `Pictures\Screenshots` capture + clipboard, with strict AI-passthrough guards.
- **Emergency Stop:** Thread-safe `cancel()` (`taskkill /T /F /PID` for Antigravity CLI and abort for LM Studio) via drawer `Stop` button or `Esc`.
- **Local LM Studio Backend Toggle:** Lightning toggle on the pill (plus `/local` and `/agy` prefixes) with auto model discovery at `http://127.0.0.1:1234/v1` and base64 `image_url` vision support.

## [2.0.1] - 2026-12-30

### Fixed & Added
- Resolved `AGY_ERROR: print_timeout` stall by passing `--dangerously-skip-permissions` in headless print mode and setting `default_computer_use = false`.
- Added `<50ms` zero-token `FastAppLauncher` (`quick_launch.py`), live `Working... X.Xs` timer, and upgraded the app icon to a minimal indigo waveform squircle.

## [2.0.0] - 2026-12-30

### Changed
- Rebooted `main` as an ultra-minimal PySide6 floating pill (`Alt+Space`, `F9` `faster-whisper`, drag-and-drop / `Ctrl+V` attachments, `/computer-use` toggle, optional `edge-tts`). Previous v1 web chatbot archived on branch `archive/v1-full`.

## [1.0.0] — Flagship Multimodal Voice & Screen OS Companion

### Added
- **Zero-Dependency Screen Vision (`screen_vision.py`):** Native Win32 GDI `BitBlt` + `numpy` downscale (`max_edge=1280`) + stdlib PNG encoding (no Pillow required), excluding `agy-voice-pilot` windows, persisting captures in `<temp_dir>/captures/` with automatic 24-hour TTL cleanup.
- **Voice Vision & Multimodal Attachments:** Say *"xem màn hình lỗi gì đây"* / *"what's on my screen"* or click the Camera button / paste (`Ctrl+V`) / drag-and-drop images into the Composer; sends OpenAI multimodal `image_url` data URLs to LM Studio VLM models or attaches local screenshot paths to Antigravity, with click-to-zoom lightbox preview.
- **Local Companion Memory (`memory_store.py`) & Multi-Workspace Profiles:** Transparent SQLite `memories` table co-located in `chat_history.db`, voice memory capture (*"nhớ giúp tôi là..."* / *"remember that..."*), `<=600`-char pinned+relevant context injection, full CRUD UI in the Settings Drawer **Memory** tab, and instant sidebar Workspace Profile switching refreshing `WorkspaceGlossaryCache`.
- **Native Windows System Tray (`tray_icon.py`):** Pure Win32 `ctypes` notification-area icon (`app_icon.ico`) with dynamic status/MCP tooltip, double-click app reopen, and right-click menu (`Open AGY Voice Pilot`, `Toggle Call Mode`, `Toggle Hands-Free`, `Toggle windows-mcp`, `Emergency Stop (F12)`, `Quit & Free VRAM`), gracefully no-op on headless/CI runs.
- **Command Palette (`Ctrl+K`), Last-5 Voice Audio Replay & Mascot v2:** Fuzzy-search `Ctrl+K` modal over Actions, Sessions, Workspace Profiles, Macros, and discovered Desktop Apps; bounded in-memory 5-turn / `10 MB` WAV ring buffer (`GET /api/audio/replay/{turn_id}`) with subtle **Replay my mic** button; Mascot v2 cursor eye tracking, `happy`/`focused`/`alert` expressions, and automatic `visibilitychange` RAF pause (0% background GPU/CPU).
- **Security Audit & 103-Case Golden Eval:** Expanded `tests/test_intent_accuracy_eval.py` to 103 labeled VI/EN/mixed cases (`>= 98%` accuracy, 0% E-Stop misses, 0% coding hijacks, 0% game input injection) plus `tests/test_security_and_v1.py` auditing 401/403 auth & CORS, path traversal, and malicious upload rejection across all endpoints.

## [0.6.0] — Precision & Production Edition
- Whisper hallucination & repetition filter + cached dynamic workspace domain glossary (`WorkspaceGlossaryCache`, 60s TTL) + low-confidence (`avg_logprob < -0.65`) context-aware LLM repair.
- Confidence-scored multi-tier Desktop Automation Router with interactive `confirm_required` cards (`Run Now / Send to Chat / Cancel`) for destructive/batch actions.
- 300ms microphone pre-roll ring buffer, adaptive ambient noise floor (`max(base, 2.4 * floor)`), automatic hot-plug mic fallback, and zero-dependency Windows `System.Speech` offline TTS fallback.
- Live Noise Floor micro-meter, per-turn latency telemetry (`/api/metrics`), and 1-click `+ Glossary` correction.

## [0.5.0] — Live Animated Voice Call Mode
- Real-time `tts_level` RMS streaming (~25Hz) for true 4-stage mouth lip-sync.
- Full-stage 60fps Call View (`Ctrl+Shift+C`) with 3 switchable avatars (**Mascot**, **Shadow Orb**, custom **PNGTuber** uploader stored under `<temp_dir>/avatars`).
- Hands-Free 2-way Call Mode (`hands_free.py`) with VAD utterance framing and headphone-safe Barge-In.

## [0.4.0] — Zero-Config 2-Tier Desktop Automation Router & Silent Launcher
- Zero-config Start Menu `.lnk`, Desktop `.lnk`, and `PATH` fuzzy auto-discovery for `<50ms` Fast Path app/game launches, dual-monitor window layouts, media controls, and `discord://` / URL deep-links.
- Autonomous `Antigravity + windows-mcp` GUI Handoff with Live Desktop Context Snapshot and Top Bar `MCP: ON / OFF` live toggle + **"Enable MCP & Retry"** chat action.
- Silent Desktop Shortcut installer (`scripts/create-desktop-shortcut.ps1`) with custom multi-size `app_icon.ico`.

## [0.3.0] — Windows Desktop Voice Chatbot App
- Local-only FastAPI + Uvicorn + WebSockets backend (`127.0.0.1:8765`, per-session auth token, localhost-only Origin check) + 100% offline Dark-Glass Desktop UI (`--app` frameless Edge/Chrome window).
- Dual Chat Engine (Antigravity CLI/Bridge + LM Studio SSE streaming with progressive sentence TTS), SQLite WAL `chat_history.db`, atomic `config.local.json` Settings Drawer, Live Logs stream, mic selector, soft Stop Generating button, and clean Quit + re-open existing instance lifecycle.

## [0.2.0] — Hardening, Chunked TTS, Local LLM Post-Processor & Voice Macros
- Producer–Consumer sentence-chunked TTS with code-block/traceback sanitizer (`<20ms` abort).
- Floating HUD 4px RMS audio meter and `Esc`-cancellable `1.2s` `AUTO_SEND` preview.
- Optional zero-dependency Local LLM transcript cleaner/polisher (fail-open) + Whisper `initial_prompt` glossary.
- Config-driven hotkeys with Win32 `GetAsyncKeyState` anti-stuck modifiers & debounce, Windows single-instance mutex guard, rotating UTF-8 log file, and VI/EN local Voice Macros.

## [0.1.0] — Initial Release
- Local `faster-whisper` STT (`cuda` float16 with automatic `cpu` int8 fallback), in-process `edge-tts` + `tts_phonetics.json`, `reply.txt` watcher, and `Ctrl+Alt+R` clipboard reader.
- OS-level 3-Layer Emergency Stop (`F12`, Mouse Corner Failsafe, Voice Stop Intercept / Voice Guard) terminating strictly `windows-mcp` processes.
- Focus-safe (`WS_EX_NOACTIVATE`) floating dark-glass HUD, `SafeDispatcher` with anti-cheat game hard-block, and `scripts/toggle_mcp.ps1` with timestamped JSON backups.
