# agy-voice-pilot

[![CI](https://github.com/Harilowji/agy-voice-pilot/actions/workflows/ci.yml/badge.svg)](https://github.com/Harilowji/agy-voice-pilot/actions/workflows/ci.yml)
[![Version: 1.0.0](https://img.shields.io/badge/version-1.0.0-7B2CBF.svg)](CHANGELOG.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB.svg)](pyproject.toml)
[![Platform: Windows](https://img.shields.io/badge/platform-Windows-0078D6.svg)](#)

> **Flagship Local-First Multimodal Voice & Screen OS Companion** for **Antigravity**, local LLMs (**LM Studio**), and safe Windows automation (`windows-mcp`) — guarded by a **sub-100ms 3-Layer OS Emergency Stop**.
>
> 📖 Tiếng Việt: xem [README.vi.md](README.vi.md) · 📜 Full history: [CHANGELOG.md](CHANGELOG.md)

---

## Highlights in v1.0.0

- **Zero-Dependency Screen Vision & Multimodal Chat:** Say *"what's on my screen"* / *"xem màn hình lỗi gì đây"*, click the Camera button, paste (`Ctrl+V`), or drag-and-drop screenshots into the Composer. Captures via native Win32 GDI `BitBlt` + `numpy` downscale (`<=1280px`) + stdlib PNG (excludes `agy-voice-pilot` windows, 24h TTL cleanup), sending OpenAI multimodal `image_url` payloads to LM Studio VLMs or local screenshot paths to Antigravity with click-to-zoom lightbox preview.
- **Transparent Local Companion Memory & Multi-Workspace Profiles:** Say *"nhớ giúp tôi là..."* / *"remember that..."* or manage facts directly in the Settings Drawer **Memory** tab (SQLite WAL inside `chat_history.db`, pinned + relevant facts capped at `<=600` chars). Switch Workspace Profiles in 1 click from the sidebar to update `workspace_dir` and refresh `WorkspaceGlossaryCache` automatically.
- **Native Windows System Tray:** Pure Win32 `ctypes` tray icon (`app_icon.ico`) with live status & MCP tooltip, double-click window reopen, and right-click quick controls (`Open`, `Call Mode`, `Hands-Free`, `Toggle windows-mcp`, `Emergency Stop (F12)`, `Quit & Free VRAM`).
- **Command Palette (`Ctrl+K`), Mic Audio Replay & Mascot v2:** Fuzzy-search `Ctrl+K` palette across Actions, Sessions, Workspace Profiles, Macros, and auto-discovered Desktop Apps; bounded 5-turn / `10 MB` RAM WAV ring buffer with **"Replay my mic"** on recent voice bubbles; Mascot v2 cursor eye tracking, `happy`/`focused`/`alert` expressions, and `visibilitychange` auto-pause (0% background GPU/CPU).
- **Precision Voice, Call Mode & Safe Desktop Automation:** Local `faster-whisper` (300ms pre-roll, hallucination filter, adaptive noise floor), sentence-chunked `edge-tts` with offline Windows `System.Speech` fallback, 60fps Call View (**Mascot v2 / Shadow Orb / PNGTuber**) with Hands-Free VAD + Barge-In, and a **103-case verified** (`>= 98%`, 0% coding hijacks, 0% E-Stop misses) 2-Tier Desktop Automation Router (`<50ms` Fast Path + Autonomous `Antigravity + windows-mcp` GUI Handoff + `confirm_required` safety cards).

---

## Architecture

```mermaid
flowchart TD
    Mic["Mic (F9 PTT / Hands-Free VAD + 300ms Pre-Roll)"] --> STT["Local STT (faster-whisper CUDA fp16 -> CPU int8 + Hallucination Filter + Workspace Glossary)"]
    STT --> Intercept{"Layer 3: Voice Stop Intercept?"}
    Intercept -- "Match (stop / dừng lại / hủy)" --> EStop["3-Layer OS Emergency Stop (<100ms)"]
    Intercept -- "Clean Transcript" --> Router["Multi-Tier Router (Macros -> Memory -> Vision -> Fast Path -> Confirm -> GUI Handoff -> Chat)"]

    Router -- "Vision" --> Vision["Win32 GDI BitBlt + PNG (<temp_dir>/captures, 24h TTL)"]
    Router -- "Memory" --> Memory["SQLite Companion Memory (<=600 char context)"]
    Router -- "Fast Path (<50ms)" --> Desktop["Start Menu/Desktop Launcher · Dual-Monitor Layout · Media Keys"]
    Router -- "GUI Handoff" --> Agy["Antigravity CLI / Bridge + windows-mcp + Live Desktop Snapshot"]
    Router -- "Chat" --> Dual["Dual Engine: Antigravity | LM Studio SSE Streaming (Multimodal)"]

    F12["Layer 1: F12 Hotkey"] --> EStop
    Corner["Layer 2: Top-Left Corner (0..5px, 0.25s)"] --> EStop
    TrayBtn["System Tray / HUD / Web STOP"] --> EStop

    EStop --> CutAll["Abort Mic + Cancel Streams + Cut TTS + Kill ONLY windows-mcp Tree"]

    Dual --> TTS["Chunked TTS (edge-tts -> System.Speech Offline Fallback) + 25Hz tts_level Lip-Sync"]
    TTS --> UI["Offline Dark-Glass Desktop UI (--app · Chat · Call Mode 60fps · Ctrl+K · Tray)"]
```

---

## 3-Layer OS Emergency Stop (< 100ms)

| Layer | Trigger | Default State | How It Works |
| :--- | :--- | :--- | :--- |
| **Layer 1** | Global Hotkey **`F12`** | Always ON | Global user-space hook works from any window (no Admin required). |
| **Layer 2** | **Mouse Corner Failsafe** | ON | Slam mouse into primary monitor top-left `(0 <= x <= 5, 0 <= y <= 5)` for `0.25s` (multi-monitor negative-coordinate safe). |
| **Layer 3** | **Voice Stop Intercept** + **Voice Guard** | Intercept ON / Guard OFF | Keywords (`stop`, `abort`, `cancel`, `dừng`, `dừng lại`, `hủy`, `ngưng`, `tắt ngay`) run **before** macros, LLM post-processing, or chat and immediately fire E-Stop. |

When triggered, `EmergencyStopController` immediately aborts mic/Hands-Free capture, cancels active streams/countdowns, cuts TTS in `<20ms`, and terminates **strictly** the `windows-mcp` process tree (`proc.children(recursive=True)` + parent) via `psutil` — protected host apps (`Antigravity`, `Code`, `WindowsTerminal`, `pwsh`, `powershell`, `cmd`, `explorer`) are never touched.

---

## Quickstart

### 1. Prerequisites & Install
- Windows 10/11 (standard user — **no Administrator rights required**)
- [`uv`](https://docs.astral.sh/uv/) (`uv` and `uvx` on `PATH`)

```powershell
uv python install 3.12
uv sync --python 3.12 --extra dev
# Optional: NVIDIA CUDA runtime DLLs for faster-whisper float16
# uv sync --python 3.12 --extra dev --extra cuda
```

### 2. Optional Local Path Overrides (`config.local.json`, gitignored)
`config.example.json` uses portable relative defaults (`./.runtime/models`, `./.runtime/temp`). To store Whisper models, SQLite DB, screenshots, avatars, and logs on another drive (e.g. `D:`), create `config.local.json`:
```json
{
  "paths": {
    "whisper_model_dir": "D:\\Models\\whisper",
    "temp_dir": "D:\\Temp\\agy_voice",
    "uv_cache_dir": "D:\\Cache\\uv"
  }
}
```

### 3. Toggle `windows-mcp` & Launch
```powershell
# Inspect or toggle windows-mcp safely (creates timestamped mcp_config.json.bak.<ts>)
.\scripts\toggle_mcp.ps1 -Status
.\scripts\toggle_mcp.ps1 -Enable

# Install silent Desktop shortcut (zero black console window + custom dark-purple icon)
.\scripts\create-desktop-shortcut.ps1

# Or launch directly from terminal:
.\scripts\start-voice-pilot.ps1              # Flagship Desktop App (--app + System Tray)
.\scripts\start-voice-pilot.ps1 --hud        # Classic lightweight floating tkinter HUD
.\scripts\start-voice-pilot.ps1 --web-only   # Headless local server (dev/testing)
```
Click **Copy Bridge Rules** in Antigravity Bridge mode (or paste [prompts/antigravity_voice_rules.en.md](prompts/antigravity_voice_rules.en.md) / [prompts/antigravity_voice_rules.md](prompts/antigravity_voice_rules.md)) into your Antigravity session.

---

## Keyboard Shortcuts & Controls

| Shortcut / Control | Action |
| :--- | :--- |
| **`F9`** (Hold & Release) | Push-to-Talk voice input (with 300ms pre-roll & mic replay) |
| **`F12`** | 3-Layer OS Emergency Stop (cuts mic, TTS, streams & `windows-mcp`) |
| **Mouse `(0..5, 0..5)` hold `0.25s`** | Mouse Corner Failsafe Emergency Stop |
| **`Ctrl + K`** | Open global Command Palette (Actions, Sessions, Profiles, Macros, Apps) |
| **`Ctrl + Shift + C`** | Toggle Live 60fps Animated Call View (Mascot v2 / Shadow Orb / PNGTuber) |
| **`Ctrl + V`** (in Composer) | Paste clipboard image directly as a multimodal Vision attachment |
| **`Ctrl + Alt + R`** | Read current Windows clipboard aloud via TTS |
| **`Esc`** | Cancel `1.2s` `AUTO_SEND` / confirmation card / close modals |
| **System Tray (Double-Click / Right-Click)** | Reopen window, toggle Call Mode / Hands-Free / `windows-mcp`, E-Stop, or Quit & Free VRAM |

---

## Security & Anti-Cheat Safety

- **Localhost-Only & Token Authenticated:** Binds strictly to `127.0.0.1` with a per-session random `X-Agy-Token` + strict localhost `Origin` check (`401`/`403` on unauthorized or cross-origin requests), path-traversal guards on vision/avatar/macro paths, and magic-byte + size validation on uploads (`<=8 MB` vision, `<=5 MB` avatars).
- **Hard Anti-Cheat Game Blocklist:** Synthetic keyboard/mouse injection is **hard-blocked** for protected games/anti-cheat (`VALORANT-Win64-Shipping`, `Valorant`, `TslGame`, `PUBG`, `RiotClientServices`, `cs2`, `EasyAntiCheat`, `BEService`). Launching a game shortcut/executable via OS `startfile` is safe and allowed.
- **No Administrator Privileges & Zero Personal Path Leaks:** Uses standard user-space Windows APIs only; machine-specific paths live exclusively in gitignored `config.local.json`.

---

## Development & Verification

```powershell
uv run ruff format --check .
uv run ruff check .
uv run pytest -m "not live"   # Full offline suite + security audit + 103-case accuracy eval
uv run pytest                 # Includes live edge-tts, faster-whisper & HUD smoke tests
```

## License

[MIT](LICENSE)
