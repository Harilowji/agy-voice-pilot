# agy-voice-pilot v2.0.0

Ultra-minimal floating pill for Antigravity + `/computer-use` on Windows 11, using PySide6.

## Features

- Frameless dark pill (`~560x56px`), `Alt+Space` toggle, system tray icon.
- 3-element bar: `/computer-use` toggle, borderless input with drag & drop, live-waveform voice button (F9 push-to-talk).
- Compact streaming response card with `Esc` to stop, copy, and optional `edge-tts`.

## Core Files

- `config.py`
- `stt_tts.py`
- `antigravity_client.py`
- `pill_ui.py`
- `main.py`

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

- `config.local.json` (backward-compatible with v1 paths on `D:`)
- `AGY_VOICE_*` environment variables

## Verification

```powershell
uv run ruff format --check .
uv run ruff check .
uv run pytest -m "not live" -q
```
