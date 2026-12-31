<p align="center">
  <img src="src/agy_voice_pilot/assets/app_icon.png" width="72" alt="agy-voice-pilot" />
</p>

<h1 align="center">agy-voice-pilot v2.2.0</h1>

<p align="center">Ultra-minimal floating pill for Antigravity + <code>/computer-use</code> + Local LM Studio + Windows UI Automation on Windows 11, built with PySide6.</p>

## v2.2.0 Highlights
- **Windows UI Automation Screen Numbering & Highlight** (`ui_inspector.py`, `overlay_ui.py`, 0 tokens, DPI-aware for 2K & multi-monitor Windows 11):
  - `show numbers` / `hiện số` / `đánh số` overlays dark-indigo `#1e1b4b` / cyan `#38bdf8` 1-based badges on interactive UIA controls (`<350ms` budget), then `click <N>` / `bấm <N>` / `nhấp <N>`, `double click <N>` / `nhấp đúp <N>`, or `right click <N>` / `chuột phải <N>` clicks cleanly at physical DPI coordinates.
  - `highlight <name>` / `chỉ <name>` / `tìm nút <name>` performs accent-insensitive fuzzy matching (exact, substring, `SequenceMatcher >= 0.6`) and displays a glowing cyan highlight box + label pill for 4s without clicking.
  - `hide numbers` / `ẩn số` / `tắt số` or `Esc` clears the click-through overlay immediately.
- **Local Command Router** (`local_commands.py`, `<25ms`, 0 tokens, VN + EN): wraps `FastAppLauncher` plus instant quick folders (`open/mở downloads|desktop|documents|pictures|videos`), Win32 volume/media (`volume up/down`, `tăng/giảm âm lượng`, `mute/unmute`, `play/pause`, `next/prev track`), wheel scroll (`scroll down/up [N]`, `cuộn xuống/lên [N]`), safe hotkeys (`press/bấm ctrl+c`, `alt+tab`, `win+d`, `enter`), and screenshot (`screenshot` / `chụp màn hình` -> `Pictures\Screenshots` + clipboard), with a strict exclusion guard so multi-step, question, or coding prompts always fall through to AI.
- **Emergency Stop** (`Stop` button + `Esc`): thread-safe `cancel()` on `AntigravityClient` (Windows `taskkill /T /F /PID` process-tree kill with fallback) and `LocalLLMClient`, compact `Stop` button in the response header + `Esc` hotkey displaying `Stopped (<X.Xs>)`.
- **Local LM Studio Backend Toggle** (0 Antigravity quota, text + vision): sleek lightning toggle on the `~560×56px` pill (emerald glow when active) synced with the system tray, plus one-off `/local <prompt>` and `/agy <prompt>` prefixes. Auto-detects the loaded model from `http://127.0.0.1:1234/v1/models` and sends attached/pasted images as base64 `image_url` data URIs for local vision models.
- **Compact 4-element pill bar** (`~560×56px`): `/computer-use` glow toggle (`default_computer_use: false`, or `/cu`), Local LM Studio lightning toggle, borderless prompt input with file Drag & Drop + `Ctrl+V` image paste as removable chips, and circular live-waveform voice button (click or hold `F9` via local `faster-whisper` CUDA/CPU + hallucination filter).

## Core Modules
`src/agy_voice_pilot/`: `config.py`, `stt_tts.py`, `antigravity_client.py`, `local_commands.py`, `ui_inspector.py`, `overlay_ui.py`, `quick_launch.py`, `pill_ui.py`, `main.py`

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
