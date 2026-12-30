<p align="center">
  <img src="src/agy_voice_pilot/assets/app_icon.png" width="72" alt="agy-voice-pilot" />
</p>

<h1 align="center">agy-voice-pilot v2.0.1</h1>

<p align="center">Ultra-minimal floating pill for Antigravity + <code>/computer-use</code> on Windows 11, built with PySide6.</p>

## v2.0.1 Highlights  
- Frameless Copilot/Spotlight-style dark PySide6 floating pill (`~560×56px`), `Alt+Space` global toggle, Win32 single-instance refocus, native system tray.  
- 3-element bar: Left `/computer-use` glow toggle (`default_computer_use: false` by default — click the left icon or prefix `/cu` to enable), Center borderless prompt input with Windows file Drag & Drop + `Ctrl+V` image paste as removable chips, Right circular live-waveform voice button (click or hold `F9` push-to-talk via local `faster-whisper` CUDA/CPU + hallucination filter).  
- `<50ms` zero-token `FastAppLauncher` (scans Start Menu & Desktop `.lnk`/`.url` shortcuts once at startup; instant `"bật valorant"` / `"mở chrome"` / `"open notepad"` while safely routing coding/multi-step prompts to Antigravity).  
- Headless Antigravity CLI runner with `--dangerously-skip-permissions` (eliminates `print_timeout` stalls), live `Working... X.Xs` elapsed timer in the compact slide-down response card, `Esc` / Stop instant process-tree kill, Copy, and optional interruptible `edge-tts` (`<20ms` stop).  

## Core Modules  
`src/agy_voice_pilot/`: `config.py`, `stt_tts.py`, `antigravity_client.py`, `quick_launch.py`, `pill_ui.py`, `main.py`  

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
- `config.local.json` (backward-compatible with v1 paths + `AGY_VOICE_*` env vars)  

## Verification  
```powershell
uv run ruff format --check .
uv run ruff check .
uv run pytest -m "not live" -q
```
