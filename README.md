<p align="center">
  <img src="src/agy_voice_pilot/assets/app_icon.png" width="72" alt="agy-voice-pilot" />
</p>

<h1 align="center">agy-voice-pilot v2.1.0</h1>

<p align="center">Ultra-minimal floating pill for Antigravity + <code>/computer-use</code> + Local LM Studio on Windows 11, built with PySide6.</p>

## v2.1.0 Highlights
- **Local Command Router** (`local_commands.py`, `<25ms`, 0 tokens, zero new deps, VN + EN): wraps `FastAppLauncher` plus instant quick folders (`open/mở downloads|desktop|documents|pictures|videos`), Win32 volume/media (`volume up/down`, `tăng/giảm âm lượng`, `mute/unmute`, `play/pause`, `next/prev track`), wheel scroll (`scroll down/up [N]`, `cuộn xuống/lên [N]`), safe hotkeys (`press/bấm ctrl+c`, `alt+tab`, `win+d`, `enter`), and screenshot (`screenshot` / `chụp màn hình` -> saves PNG to `Pictures\Screenshots` & copies to clipboard), with a strict exclusion guard so multi-step, question, or coding prompts always fall through to AI.
- **Emergency Stop** (`Stop` button + `Esc`): thread-safe `cancel()` on `AntigravityClient` (Windows `taskkill /T /F /PID` process-tree kill with fallback) and `LocalLLMClient`, compact `Stop` button in the response header + `Esc` hotkey displaying `Stopped (<X.Xs>)`.
- **Local LM Studio Backend Toggle** (0 Antigravity quota, text + vision): sleek lightning toggle on the `~560×56px` pill (emerald glow when active) synced with the system tray, plus one-off `/local <prompt>` and `/agy <prompt>` prefixes. Auto-detects the loaded model from `http://127.0.0.1:1234/v1/models` and sends attached/pasted images as base64 `image_url` data URIs for local vision models.
- **Compact 4-element pill bar** (`~560×56px`): `/computer-use` glow toggle (`default_computer_use: false`, or `/cu`), Local LM Studio lightning toggle, borderless prompt input with file Drag & Drop + `Ctrl+V` image paste as removable chips, and circular live-waveform voice button (click or hold `F9` via local `faster-whisper` CUDA/CPU + hallucination filter).
- **Headless Antigravity CLI runner** with `--dangerously-skip-permissions`, live `Working... X.Xs` timer, Copy, and optional interruptible `edge-tts` (`<20ms` stop).

## Core Modules
`src/agy_voice_pilot/`: `config.py`, `stt_tts.py`, `antigravity_client.py`, `local_commands.py`, `quick_launch.py`, `pill_ui.py`, `main.py`

## Quick Start
```powershell
uv sync
.\scripts\create-desktop-shortcut.ps1
```

Silent launch:
```powershell
.\.venv\Scripts\pythonw.exe -m agy_voice_pilot.main
```

## Config
- `config.local.json` (backward-compatible with v1 paths + `default_backend`, `local_api_base`, `local_model` + `AGY_VOICE_*` env vars)

## Verification
```powershell
uv run ruff format --check .
uv run ruff check .
uv run pytest -m "not live" -q
```
