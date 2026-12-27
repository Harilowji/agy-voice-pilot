# agy-voice-pilot

[![CI](https://github.com/Harilowji/agy-voice-pilot/actions/workflows/ci.yml/badge.svg)](https://github.com/Harilowji/agy-voice-pilot/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB.svg)](pyproject.toml)
[![Platform: Windows](https://img.shields.io/badge/platform-Windows-0078D6.svg)](#)

> **Two-way voice pilot + OS-level 3-Layer Emergency Stop** for controlling **Antigravity** (and Windows CLI/IDE coding agents) alongside desktop automation (`windows-mcp`).
>
> 📖 Tiếng Việt: xem [README.vi.md](README.vi.md)

---

## What's New in v0.4.0 — Zero-Config Desktop Router & Silent Launcher

- **Zero-Config 2-Tier Desktop Automation Router:**
  - **Tier 1 — Fast Path (`<50ms`, 0 cloud tokens):** Auto-discovers Windows Start Menu `.lnk` shortcuts (`ProgramData` + `%APPDATA%`), Desktop `.lnk` shortcuts, and common `PATH` apps into an in-memory fuzzy index at startup (user `apps`/`links` in `config.local.json` stay optional overrides). Handles instant app/game launches (process launch only — anti-cheat safe), window focus/maximize/minimize/snap left-right, dual-monitor moves, media/volume controls, and `discord://` / URL deep-links.
  - **Tier 2 — Autonomous `Antigravity + windows-mcp` GUI Handoff:** Classifies multi-step in-app GUI tasks (heuristics + optional `0.8s` fail-open LM Studio classifier), attaches a **Live Desktop Context Snapshot** (foreground + visible windows via `EnumWindows`, excluding `agy-voice-pilot`), and hands off directly to Antigravity with strict `game_blocklist` safety directives while leaving coding prompts untouched.
- **Top Bar `MCP: ON / OFF` Live Toggle & 1-Click Retry:** Arm or disarm `windows-mcp` in 1 click directly from the Desktop App header (`GET /api/mcp/status`, `POST /api/mcp/toggle` wrapping `scripts/toggle_mcp.ps1`), with an inline **"Enable MCP & Retry"** banner whenever a GUI task is requested while MCP is off.
- **Silent Desktop Shortcut Installer (`scripts/create-desktop-shortcut.ps1`):** Creates an `AGY Voice Pilot.lnk` Desktop shortcut targeting `.venv\Scripts\pythonw.exe -m agy_voice_pilot.main --app` with a custom multi-size dark-purple app icon (`app_icon.ico`) for zero black console window flash (supports `-Remove`).

---

## What's New in v0.3.0 — Windows Desktop Voice Chatbot App

- **Native-Feeling Desktop App (`--app`, zero Electron bloat):** Local-only FastAPI + Uvicorn + WebSockets backend (`127.0.0.1:8765`, auto-picking a free port if busy) secured with a per-session random auth/CSRF token, opening in frameless Microsoft Edge/Chrome `--app` mode with 100% offline Dark-Glass UI (no external CDNs).
- **Dual Chat Engine (Switchable per Session / Message):**
  - **LM Studio Streaming Mode:** Live model picker (`GET /v1/models`), SSE token streaming (`stream: true`), and progressive sentence-by-sentence TTS playback when Auto-Read is ON.
  - **Antigravity Bridge Mode:** Dispatches text/voice prompts safely through `SafeDispatcher` (`SAFE_PASTE` / `AUTO_SEND`, whitelist, anti-cheat blocklist, `Esc`-cancellable 1.2s countdown) and streams `reply.txt` responses back into the chat thread.
- **Persistent SQLite History (`chat_history.db`, WAL mode):** Stored cleanly inside `config.temp_dir` with full CRUD, search across titles & messages, raw-vs-polished transcript diff badge, per-message Speak/Copy/Re-dispatch actions, and clean `.md` export.
- **Live Voice Composer, Settings & Logs Drawer:** Animated ~25Hz RMS waveform bar, click/hold Mic button synced with global `F9`, inline `1.2s` countdown banner, prominent red `STOP (F12)` Emergency Stop button, atomic `config.local.json` settings editor, and live `agy-voice-pilot.log` stream.
- **CLI Modes:** `agy-voice-pilot` / `--app` (Desktop Chatbot), `--hud` (classic floating `tkinter` HUD), `--web-only` (server without launching browser), `--mini-hud` (Desktop App + floating HUD), `--smoke-hud`, `--check-stt`.

---

## What's New in v0.2.0

- **Sentence-Chunked TTS + Code/Traceback Sanitizer:** Strips Python tracebacks, collapses fenced code blocks into a short spoken notice, replaces raw URLs, and streams chunks via a Producer–Consumer prefetch pipeline (reusing `OutputStream` across identical sample rates while preserving `<20ms` immediate abort).
- **Live HUD Audio Meter & `Esc`-Cancellable Countdown:** 4px real-time RMS audio meter on the floating HUD plus a shrinking `1.2s` `AUTO_SEND` preview bar cancellable instantaneously via `Esc` (without intercepting `Enter`).
- **Optional Zero-Dependency Local LLM Post-Processor + Whisper Glossary:** OpenAI-compatible LM Studio transcript cleaner/polisher (strict fail-open with timeout & runaway guards, disabled by default) paired with deduplicated Whisper `initial_prompt` domain glossaries.
- **Hardened Hotkeys, Single-Instance Guard, Rotating Logs & Voice Macros:** Config-driven hotkeys with Win32 `GetAsyncKeyState` anti-stuck modifier checks and per-action debounce, named mutex single-instance guard, `2 MB` rotating UTF-8 log (`agy-voice-pilot.log`), and local VI/EN control intents & prompt macros (`file:` path-traversal safe).
- **Stability Fixes:** Dual-monitor negative-coordinate failsafe guard (`0 <= x,y <= threshold`), exact `process_stem` window matching to eliminate browser-tab false positives, recursive `windows-mcp` child process termination, and mic lock/duration-cap hardening.

---

## Why agy-voice-pilot?

Giving an AI agent mouse and keyboard control via `windows-mcp` is powerful — until an unexpected popup steals focus or the agent loops in the wrong window. **`agy-voice-pilot`** pairs fast local speech-to-text (`faster-whisper`) and neural voice feedback (`edge-tts`) with a **sub-100ms OS-level kill switch** that terminates *only* the `windows-mcp` worker process while keeping Antigravity, VS Code, and your terminals untouched.

---

## Architecture

```mermaid
flowchart TD
    Mic["Microphone (Push-to-Talk F9 / Voice Guard)"] --> STT["Local STT (faster-whisper: CUDA fp16 -> CPU int8)"]
    STT --> Intercept{"Layer 3: Voice Stop Intercept?"}
    Intercept -- "Match (stop / dừng lại / hủy)" --> EStop["3-Layer OS Emergency Stop (<100ms)"]
    Intercept -- "Normal Command" --> Dispatch["Safe Dispatcher (Whitelist + Game Hard-Block)"]
    Dispatch -- "SAFE_PASTE (default)" --> Paste["Ctrl+V into Focused Chat"]
    Dispatch -- "AUTO_SEND (1.2s countdown)" --> Send["Ctrl+V + Enter (Whitelisted Only)"]

    F12["Layer 1: Global Hotkey F12"] --> EStop
    Corner["Layer 2: Mouse Corner Failsafe (x<=5, y<=5 for 0.25s)"] --> EStop
    HudBtn["HUD Red STOP Button"] --> EStop

    EStop --> CutAudio["Abort Mic + Cancel Queue + Cut TTS"]
    EStop --> KillMCP["psutil terminate/kill ONLY windows-mcp"]
    EStop --> CtrlC["Optional Ctrl+C to Whitelisted Target"]

    Reply["<temp_dir>/reply.txt Watcher + Ctrl+Alt+R Clipboard"] --> Phonetics["Phonetic Normalizer (tts_phonetics.json)"]
    Phonetics --> TTS["In-Process TTS (edge-tts + PyAV + sounddevice)"]
```

---

## 3-Layer OS Emergency Stop (< 100ms)

| Layer | Trigger | Default State | How It Works |
| :--- | :--- | :--- | :--- |
| **Layer 1** | Global Hotkey **`F12`** | Always ON | Global hook works regardless of focused window (no Admin needed). |
| **Layer 2** | **Mouse Corner Failsafe** | ON (configurable) | Slam mouse into top-left `(x <= 5, y <= 5)` and hold `0.25s`. |
| **Layer 3** | **Voice Stop Intercept** + **Voice Guard** | Intercept ON / Guard OFF | Keywords (`stop`, `abort`, `cancel`, `dừng`, `dừng lại`, `hủy`, `ngưng`, `tắt ngay`) are **never** pasted into chat; instead they fire E-Stop. Toggle **Voice Guard** on the HUD for hands-free listening while AI controls GUI. |

When triggered, `EmergencyStopController` immediately:
1. Aborts microphone capture, cancels any pending `AUTO_SEND` countdown, and cuts in-process TTS output.
2. Uses `psutil` to `terminate()` (fallback `kill()`) **strictly** `windows-mcp` worker processes — protected host apps (`Antigravity`, `Code`, `WindowsTerminal`, `pwsh`, `powershell`, `cmd`, `explorer`) are **never** touched.
3. Optionally sends `Ctrl+C` if the foreground window is a whitelisted agent/terminal window.
4. Emits a short confirmation beep and switches the floating HUD to **`STOPPED (MCP CUT)`**.

---

## Quickstart

### 1. Prerequisites
- Windows 10/11 (standard user — **no Administrator rights required**)
- [`uv`](https://docs.astral.sh/uv/) (`uv` and `uvx` on `PATH`)

### 2. Install dependencies into local `.venv`
```powershell
uv python install 3.12
uv sync --python 3.12 --extra dev
# Optional: enable NVIDIA CUDA runtime DLLs for faster-whisper float16
# uv sync --python 3.12 --extra dev --extra cuda
```

### 3. Configure local paths (optional)
`config.example.json` uses portable relative defaults (`./.runtime/models`, `./.runtime/temp`). To redirect Whisper models, temp files, or `uv` cache to another drive (e.g. `D:`), create a gitignored `config.local.json`:
```json
{
  "paths": {
    "whisper_model_dir": "D:\\Models\\whisper",
    "temp_dir": "D:\\Temp\\agy_voice",
    "uv_cache_dir": "D:\\Cache\\uv"
  }
}
```
Environment variables (`AGY_VOICE_LANGUAGE`, `AGY_VOICE_WHISPER_MODEL_DIR`, `AGY_VOICE_TEMP_DIR`, `AGY_VOICE_STT_DEVICE`, `AGY_VOICE_DISPATCH_MODE`, etc.) also override config values.

### 4. Toggle `windows-mcp` in Antigravity
```powershell
.\scripts\toggle_mcp.ps1 -Status
.\scripts\toggle_mcp.ps1 -Enable
# Save tokens when pure coding (no GUI automation needed):
.\scripts\toggle_mcp.ps1 -Disable
```
Every `-Enable` or `-Disable` automatically creates a timestamped backup (`mcp_config.json.bak.<timestamp>`), preserves all other MCP servers, writes UTF-8 (no BOM), and validates JSON.

### 5. Launch Voice Pilot (1-click or Silent Desktop Shortcut)
```powershell
# Optional: install silent Desktop shortcut (zero console window + custom icon)
.\scripts\create-desktop-shortcut.ps1
# Remove shortcut later:
# .\scripts\create-desktop-shortcut.ps1 -Remove

# Desktop Voice Chatbot App (default — opens frameless Edge/Chrome --app window)
.\scripts\start-voice-pilot.ps1

# Classic lightweight floating tkinter HUD only
.\scripts\start-voice-pilot.ps1 --hud

# Local server only (no browser window — dev/testing)
.\scripts\start-voice-pilot.ps1 --web-only
```
Paste [prompts/antigravity_voice_rules.en.md](prompts/antigravity_voice_rules.en.md) (or [prompts/antigravity_voice_rules.md](prompts/antigravity_voice_rules.md) for Vietnamese) into your Antigravity session so the agent follows CLI-first safety and writes 1–2 sentence voice summaries to `<temp_dir>\reply.txt`.

---

## Hotkeys & Controls

| Shortcut / Control | Action |
| :--- | :--- |
| **`F9`** (Hold & Release) | Push-to-Talk: hold to speak, release to transcribe & dispatch |
| **`F12`** | Emergency Stop: cut recording, TTS, queue, and terminate `windows-mcp` |
| **Mouse `(0, 0)` hold `0.25s`** | Mouse Corner Failsafe: same OS-level Emergency Stop |
| **`Ctrl + Alt + R`** | Read current Windows clipboard aloud via `edge-tts` |
| **HUD `SAFE / AUTO`** | Switch between `SAFE_PASTE` (paste only) and `AUTO_SEND` (`1.2s` cancellable countdown) |
| **HUD `GUARD: OFF/ON`** | Toggle hands-free Voice Guard during autonomous GUI runs |
| **HUD `STOP (F12)`** | One-click Emergency Stop (uses `WS_EX_NOACTIVATE` — never steals focus) |

---

## Security & Anti-Cheat Safety

- **No Administrator privileges:** Uses standard user-space APIs (`pynput`, `GetCursorPos`, `SendInput`, `psutil`).
- **Hard Game Blocklist (Anti-Cheat Safe):** Synthetic keystrokes (`Ctrl+V` / `Enter`) are **hard-blocked in BOTH `SAFE_PASTE` and `AUTO_SEND`** whenever the foreground window matches protected games/anti-cheat processes (`VALORANT-Win64-Shipping`, `Valorant`, `TslGame`, `PUBG`, `RiotClientServices`, `cs2`, `EasyAntiCheat`, `BEService`).
- **Strict `AUTO_SEND` Whitelist:** Auto-sending is restricted exclusively to `Antigravity`, `WindowsTerminal`, `Code`, `pwsh`, `powershell`, and `cmd`, and re-checks the foreground window *after* the `1.2s` countdown to defeat Alt-Tab race conditions.
- **Zero Hardcoded Personal Paths:** Machine-specific paths live solely in gitignored `config.local.json`.

---

## Development & Testing

```powershell
# Lint
uv run ruff check .

# Fast CI-safe unit tests (no network, GPU, or audio hardware required)
uv run pytest -m "not live"

# Full test suite including live edge-tts, faster-whisper, and HUD smoke tests
uv run pytest
```

## License

[MIT](LICENSE)
