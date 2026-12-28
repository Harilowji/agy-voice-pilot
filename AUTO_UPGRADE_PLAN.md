# `agy-voice-pilot` Autonomous Upgrade & Verification Plan

**Branch:** `agy-auto-upgrade` (branched from clean v1.0.1 baseline checkpoint `eb74850`)  
**Pre-Flight Status:**
- `windows-mcp`: Verified **DISABLED** in `mcp_config.json`, zero running processes.
- Baseline Test Suite: **89/89 pytest tests passing** (including 103-case VI/EN intent routing accuracy benchmark), `ruff check` passing cleanly.

---

## Repository Architecture Map

| Layer | Key Files | Responsibility |
| --- | --- | --- |
| Entrypoint & Orchestration | `src/agy_voice_pilot/main.py`, `config.py`, `instance_guard.py` | CLI flags, layered config, single-instance mutex, background workers |
| Web Server & Realtime API | `src/agy_voice_pilot/web_server.py` | Localhost FastAPI REST + `/ws` WebSocket bridge, progressive TTS queue, mic replay ring buffer |
| Persistence (SQLite WAL) | `src/agy_voice_pilot/chat_store.py`, `memory_store.py` | Sessions/messages & Companion Memory tables in `chat_history.db` |
| Runners & Multimodal AI | `antigravity_runner.py`, `llm_client.py`, `post_processor.py`, `screen_vision.py` | Direct `agy`/`antigravity` CLI streaming, LM Studio SSE client, Win32 screen capture |
| Voice, Router & Safety | `desktop_commander.py`, `emergency_stop.py`, `hands_free.py`, `stt_engine.py`, `tts_engine.py`, `dispatcher.py`, `voice_macros.py` | 103-case router, 3-layer E-Stop, adaptive VAD, faster-whisper, edge-tts |
| Native Tray & HUD | `tray_icon.py`, `hud.py`, `hotkeys.py` | Pure-Win32 notification tray icon, optional tkinter HUD, global hotkeys |
| Desktop Web UI | `web_ui/index.html`, `web_ui/app.js`, `web_ui/call_stage.js`, `web_ui/styles.css` | Chat UI, 60fps Call Mode (Mascot v2 / Shadow Orb / PNGTuber), `Ctrl+K` palette, Memory & Logs drawer |

---

## Prioritized Audit Findings & Upgrade Plan (P0 → P1 → P2)

### P0 — Critical Security, Concurrency, Lifecycle & Isolation

- **P0.1 — Localhost Security Headers, `Sec-Fetch-Site` & DNS-Rebinding Guards (`web_server.py`)**
  - *Gap:* No security headers middleware (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, local CSP on HTML, `Cache-Control: no-store` on `/api/*`); `/api/vision/{id}` uses `private, max-age=3600` (allows disk caching of screenshots); auth checks `Origin` only without rejecting `Sec-Fetch-Site: cross-site` or non-local `Host` headers.
  - *Fix:* Add HTTP middleware enforcing `nosniff`, `DENY`, `no-referrer`, strict local CSP on HTML, and `Cache-Control: no-store` on all `/api/*` endpoints. Enforce `_is_allowed_local_request()` on HTTP and WebSocket routes (`Origin`, `Sec-Fetch-Site`, and `Host`).

- **P0.2 — WebSocket Lifecycle, Backpressure, Zombie Pruning & Reconnect Backoff (`web_server.py`, `app.js`)**
  - *Gap:* `_broadcast_async` awaits each client sequentially with no timeout, so one half-open/stalled WS client blocks broadcasts for all clients; no max connection cap; active WS clients are not closed on shutdown; client reconnects every fixed `1500ms` with no backoff/jitter, no stale-socket cleanup, and no `pagehide` close.
  - *Fix:* Send broadcasts concurrently with per-client `1.5s` timeout (`asyncio.wait_for`), prune dead sockets immediately, cap active WS connections (`MAX_WS_CLIENTS = 16`), add `ping`/`pong` heartbeat, and cleanly close sockets in `shutdown()`. On frontend, add exponential backoff with jitter (`1s → 10s`), stale socket teardown, non-blocking reconnect banner, and `pagehide`/`beforeunload` cleanup.

- **P0.3 — SQLite Concurrency Hygiene & Isolated E2E Env-Var Overrides (`chat_store.py`, `memory_store.py`, `config.py`, `main.py`)**
  - *Gap:* Separate SQLite connections in `ChatStore` and `MemoryStore` do not explicitly set `PRAGMA busy_timeout=10000` / `PRAGMA temp_store=MEMORY` or support context-manager/idempotent close tracking; `main.py` lacks env-var overrides for isolated DB path, config path, LM Studio URL, auto-open browser, and runner dry-run mode.
  - *Fix:* Enforce `PRAGMA journal_mode=WAL`, `PRAGMA busy_timeout=10000`, `PRAGMA temp_store=MEMORY`, idempotent `close()` and `__enter__`/`__exit__`. Add env-var overrides (`AGY_VOICE_DB_PATH`, `AGY_VOICE_CONFIG_LOCAL`, `AGY_VOICE_LLM_BASE_URL`, `AGY_VOICE_AUTO_OPEN_BROWSER`, `AGY_VOICE_RUNNER_DRY_RUN`) so E2E runs 100% isolated in `D:\Temp\agy-voice-pilot-e2e`.

- **P0.4 — Zero Raw `innerHTML` XSS Across Streamed Content, Transcripts & Memory (`app.js`)**
  - *Gap:* `renderMarkdown`, `highlightCode`, `createMessageCard`, `updateStreamingCard`, `renderPaletteList`, and `renderMemories` assign `innerHTML`; `escapeHtml` omits `'`; chained regex code highlighting can nest/corrupt spans; markdown links do not validate URL scheme with `new URL(...)`.
  - *Fix:* Replace dynamic `innerHTML` rendering with DOM-only `renderMarkdownToFragment()` + single-pass DOM syntax tokenizer + strict `http:`/`https:` URL validation + strict `/api/vision/<id>` regex validation. Use `document.createElement` + `textContent` across messages, transcripts, palette items, and memory cards.

- **P0.5 — Runner Input Safety, Guaranteed Stream Abort & LM Studio Offline Status (`antigravity_runner.py`, `llm_client.py`, `web_server.py`)**
  - *Gap:* `AntigravityCliRunner.stream_prompt` lacks NUL-byte sanitization, prompt length cap, guaranteed process cleanup if a consumer exits early, and dry-run test mode; `stream_chat_completion` can block on slow sockets until `timeout_sec=60s` after `cancel_event` is set; `/api/models` does not report explicit `lm_studio_online` / error status.
  - *Fix:* Sanitize NUL bytes, cap runaway prompt sizes, always terminate lingering subprocesses in `finally`, add safe `AGY_VOICE_RUNNER_DRY_RUN` fixture mode, abort blocked LM Studio HTTP streams immediately on `cancel_event` via response-close hook, and expose `lm_studio_online` + `lm_studio_error` in `/api/models` and `/api/state` (preserving existing auto-failover to Antigravity).

---

### P1 — Frontend Reliability, 60fps Call Mode, Guardrails & High-Impact Polish Upgrades

- **P1.1 — 60fps Call Mode Lifecycle Cleanup & Polish Upgrade #1: Live Call Mode FPS/Latency HUD (`call_stage.js`, `app.js`, `index.html`, `styles.css`)**
  - Add `CallStageController.destroy()` + `ResizeObserver`, skip unnecessary animation work when PNGTuber has no uploaded sprites or view is inactive/hidden, clean up `Audio` / `MediaStream` / `AudioContext` handles on mode switch & unload, and display a sleek non-intrusive Call Mode HUD (`FPS · Mode · WS · Latency`).

- **P1.2 — Zero Blocking `alert()`/`confirm()`/`prompt()` + 2-Step Confirmation Guards (`app.js`, `index.html`, `styles.css`)**
  - Replace all `window.prompt` / `window.confirm` calls (rename session, glossary add, quit server) with an accessible in-app dialog modal supporting `Enter`/`Esc` and explicit 2-step confirmation for destructive operations (delete memory, clear all memories, reset settings, delete session, quit server).

- **P1.3 — Companion Memory Search, Inspect, Delete Guard & Polish Upgrade #2: JSON Export/Backup (`memory_store.py`, `web_server.py`, `index.html`, `app.js`, `styles.css`)**
  - Add live search box, category filter, inline edit/inspect, per-item 2-step delete guard, JSON backup export (`GET /api/memories/export`), and Clear All Memories (`DELETE /api/memories`) behind a 2-step confirmation modal.

- **P1.4 — `Ctrl+K` Palette Search Ranking, Keyboard Navigation, Empty State & 2-Step Destructive Confirmation (`app.js`, `index.html`, `styles.css`)**
  - Improve fuzzy ranking (exact > prefix > word-boundary > substring > subsequence on label before group), add `scrollIntoView({ block: "nearest" })`, `Home`/`End`, `aria-selected`, helpful empty state, and inline 2-step confirmation for destructive palette commands (`Clear All Companion Memories`, `Reset Local Settings`, `Quit Server & Free VRAM`).

- **P1.5 — Polish Upgrade #3: Non-Blocking LM Studio Offline / Mic Fallback Status Banner (`web_server.py`, `app.js`, `index.html`, `styles.css`)**
  - Add live LM Studio status dot/chip and a dismissible non-blocking status banner (`#statusBanner`) for LM Studio offline/fallback mode (with Retry + Switch to Antigravity actions), Hands-Free microphone unavailable/permission-denied errors (clean structured HTTP `503` + banner, zero `alert()`, zero crash), and WebSocket reconnect status.

- **P1.6 — Responsive Layout & Compact Window Alignment + Dynamic Version Label (`styles.css`, `index.html`, `app.js`)**
  - Dynamically update version text from `/api/state` (`v1.0.1`), auto-collapse/overlay sidebar below `880px`, refine compact topbar spacing, and allow `.call-view` graceful vertical scaling without clipping at compact window sizes (`720×640` / `640×700`).

---

### P2 — OS Hygiene & Safety Defense-in-Depth

- **P2.1 — Win32 Tray Private `ctypes.WinDLL` Handles (`tray_icon.py`)**
  - Use module-private `ctypes.WinDLL("user32")`, `ctypes.WinDLL("shell32")`, `ctypes.WinDLL("kernel32")` instances so `tray_icon.py` never mutates shared `ctypes.windll.*` signatures.
- **P2.2 — Safe Target URI Guard & Local Config Reset (`desktop_commander.py`, `web_server.py`)**
  - Reject control chars (`\r`, `\n`, `\x00`), dangerous URI schemes (`javascript:`, `vbscript:`), and remote UNC paths in `win32_launch_target`, and provide authenticated `POST /api/config/reset` for safe 2-step confirmed settings reset.

---

## Verification & Real-Screen E2E Plan

1. **Automated Suite:** Run full `pytest` (all existing 89 tests including 103-case router eval + new regression tests for P0/P1/P2), `ruff check`, and `node --check` syntax validation on `app.js` and `call_stage.js`.
2. **Isolated Real-Screen E2E (`/computer-use` only):** Launch against `D:\Temp\agy-voice-pilot-e2e` (isolated DB, config, port, dry-run CLI runner, offline LM Studio port) and visually verify with screenshots + DevTools Console check (`0` JS/WS errors):
   - Main UI load, contrast, LM Studio offline banner/fallback indicator, and DevTools Console
   - Call Mode avatar switching (`Mascot` ↔ `Shadow Orb` ↔ `PNGTuber`) + live FPS/HUD rendering
   - `Ctrl+K` palette search, keyboard navigation, empty state, 2-step destructive confirmation, and clean close
   - Companion Memory add, search, inspect/edit, 2-step delete guard, JSON backup export, and `Ctrl+R` reload persistence
   - Hands-Free mic error / LM Studio offline non-blocking fallback UI (no `alert()`, no crash)
   - Compact window resize test + Win32 tray / server clean shutdown and full temp cleanup
