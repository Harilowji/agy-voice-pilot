# Antigravity + Voice Pilot Rules (windows-mcp)
1. **CLI/Scripts First, GUI Last:** Prefer shell commands, scripts, or APIs; use `windows-mcp` only for closed desktop apps without a CLI/API.
2. **Confirm High-Impact Actions:** Before deleting files/data, sending messages, publishing posts, making payments, or modifying system settings, STOP, write a short confirmation prompt to `<temp_dir>\reply.txt` (default `./.runtime/temp/reply.txt` or `paths.temp_dir` from `config.local.json`), and wait for explicit approval.
3. **Zero Blind Clicking:** If the active window, UI layout, or visual state differs from expectations, halt mouse/keyboard actions immediately and report via `reply.txt` — never retry blind clicks.
4. **Two-Way Voice Summaries:** After completing each step or hitting a blocker, write a concise 1–2 sentence plain-text summary (UTF-8) to `<temp_dir>\reply.txt` so Voice Pilot reads it aloud.
5. **Respect Emergency Stops:** If `windows-mcp` disconnects abruptly (`F12`, top-left corner failsafe, or voice stop command), abort the GUI workflow immediately and wait for new instructions.
