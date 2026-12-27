"""CI-safe unit tests for SafeDispatcher whitelist and anti-cheat game hard-blocking."""

from __future__ import annotations

import threading
import time

from agy_voice_pilot.config import DispatcherConfig
from agy_voice_pilot.dispatcher import SafeDispatcher, WindowInfo, matches_window_list


def _make_config(mode: str = "SAFE_PASTE", countdown: float = 0.05) -> DispatcherConfig:
    return DispatcherConfig(
        default_mode=mode,
        auto_send_countdown_sec=countdown,
        window_whitelist=[
            "Antigravity",
            "WindowsTerminal",
            "Code",
            "pwsh",
            "powershell",
            "cmd",
        ],
        game_blocklist=[
            "VALORANT-Win64-Shipping",
            "Valorant",
            "TslGame",
            "PUBG",
            "League of Legends",
            "cs2",
            "RiotClientServices",
        ],
    )


def test_hard_blocks_anticheat_games_in_both_modes() -> None:
    blocked_windows = [
        WindowInfo(pid=1, process_name="VALORANT-Win64-Shipping.exe", title="VALORANT"),
        WindowInfo(pid=2, process_name="TslGame.exe", title="PUBG: BATTLEGROUNDS"),
        WindowInfo(pid=3, process_name="LeagueClientUx.exe", title="League of Legends"),
    ]

    for mode in ("SAFE_PASTE", "AUTO_SEND"):
        for win in blocked_windows:
            pasted = False
            entered = False
            clipboard_writes: list[str] = []

            dispatcher = SafeDispatcher(
                config=_make_config(mode=mode),
                get_window_fn=lambda w=win: w,
                set_clipboard_fn=lambda text, buf=clipboard_writes: buf.append(text) or True,
                paste_fn=lambda: False,
                enter_fn=lambda: False,
            )
            result = dispatcher.dispatch("test command")
            assert result.status == "BLOCKED", f"Expected BLOCKED for {win.process_name} in {mode}"
            assert result.reason.startswith("BLOCKED_GAME:")
            assert clipboard_writes == []
            assert pasted is False
            assert entered is False


def test_allows_whitelisted_agent_and_terminal_windows() -> None:
    allowed_windows = [
        WindowInfo(pid=10, process_name="WindowsTerminal.exe", title="PowerShell 7"),
        WindowInfo(pid=11, process_name="Antigravity.exe", title="Antigravity - Workspace"),
        WindowInfo(pid=13, process_name="Code.exe", title="Visual Studio Code"),
        WindowInfo(pid=14, process_name="pwsh.exe", title="pwsh"),
    ]

    for win in allowed_windows:
        events: list[str] = []
        dispatcher = SafeDispatcher(
            config=_make_config(mode="AUTO_SEND", countdown=0.01),
            get_window_fn=lambda w=win: w,
            set_clipboard_fn=lambda text, ev=events: ev.append(f"clip:{text}") or True,
            paste_fn=lambda ev=events: ev.append("paste") or True,
            enter_fn=lambda ev=events: ev.append("enter") or True,
        )
        res = dispatcher.dispatch("chạy pytest")
        assert res.status == "SENT", f"Expected SENT for {win}"
        assert events == ["clip:chạy pytest", "paste", "enter"]


def test_blocks_non_whitelisted_window_in_auto_send_but_allows_safe_paste() -> None:
    browser_win = WindowInfo(pid=20, process_name="chrome.exe", title="YouTube - Google Chrome")

    auto_dispatcher = SafeDispatcher(
        config=_make_config(mode="AUTO_SEND", countdown=0.01),
        get_window_fn=lambda: browser_win,
        set_clipboard_fn=lambda _: True,
        paste_fn=lambda: True,
        enter_fn=lambda: True,
    )
    assert auto_dispatcher.dispatch("hello").status == "BLOCKED"

    pasted: list[str] = []
    safe_dispatcher = SafeDispatcher(
        config=_make_config(mode="SAFE_PASTE"),
        get_window_fn=lambda: browser_win,
        set_clipboard_fn=lambda text: pasted.append(text) or True,
        paste_fn=lambda: pasted.append("CTRL+V") or True,
        enter_fn=lambda: pasted.append("ENTER") or True,
    )
    res = safe_dispatcher.dispatch("hello")
    assert res.status == "PASTED"
    assert pasted == ["hello", "CTRL+V"]


def test_matches_window_list_avoids_browser_tab_false_positives() -> None:
    cfg = _make_config()
    leetcode_tab = WindowInfo(pid=40, process_name="chrome.exe", title="LeetCode - Google Chrome")
    codepen_tab = WindowInfo(pid=41, process_name="chrome.exe", title="CodePen - Google Chrome")
    valorant_yt = WindowInfo(
        pid=42, process_name="chrome.exe", title="Valorant highlights - YouTube"
    )
    cs2_yt = WindowInfo(pid=43, process_name="chrome.exe", title="cs2 major finals - YouTube")

    assert matches_window_list(leetcode_tab, cfg.window_whitelist) is None
    assert matches_window_list(codepen_tab, cfg.window_whitelist) is None
    assert matches_window_list(valorant_yt, cfg.game_blocklist) is None
    assert matches_window_list(cs2_yt, cfg.game_blocklist) is None

    # Exact stem still matches
    vscode = WindowInfo(pid=44, process_name="Code.exe", title="main.py")
    assert matches_window_list(vscode, cfg.window_whitelist) == "Code"

    # Multi-word title rule still matches
    lol_win = WindowInfo(pid=45, process_name="LeagueClient.exe", title="League of Legends (TM)")
    assert matches_window_list(lol_win, cfg.game_blocklist) == "League of Legends"


def test_auto_send_aborts_when_cancelled_during_countdown() -> None:
    term_win = WindowInfo(pid=30, process_name="WindowsTerminal.exe", title="Terminal")
    pasted = False
    entered = False
    countdown_started = threading.Event()
    countdown_updates: list[tuple[str, float, float]] = []

    def _paste() -> bool:
        nonlocal pasted
        pasted = True
        return True

    def _enter() -> bool:
        nonlocal entered
        entered = True
        return True

    def _on_countdown(preview: str, remaining: float, total: float) -> None:
        countdown_updates.append((preview, remaining, total))
        if remaining > 0:
            countdown_started.set()

    dispatcher = SafeDispatcher(
        config=_make_config(mode="AUTO_SEND", countdown=1.2),
        get_window_fn=lambda: term_win,
        set_clipboard_fn=lambda _: True,
        paste_fn=_paste,
        enter_fn=_enter,
        on_countdown=_on_countdown,
    )

    cancel_at = 0.0

    def _cancel_soon() -> None:
        nonlocal cancel_at
        assert countdown_started.wait(timeout=0.5)
        assert dispatcher.is_countdown_active is True
        cancel_at = time.monotonic()
        dispatcher.cancel_pending()

    canceller = threading.Thread(target=_cancel_soon, daemon=True)
    canceller.start()

    res = dispatcher.dispatch("should be cancelled")
    finished_at = time.monotonic()
    canceller.join(timeout=1.0)

    assert res.status == "CANCELLED"
    assert dispatcher.is_countdown_active is False
    assert pasted is False
    assert entered is False
    assert (finished_at - cancel_at) < 0.15, "Countdown abort must finish in <150ms"
    assert countdown_updates[-1][1] == 0.0


def test_auto_send_rechecks_focus_after_countdown() -> None:
    # Starts on WindowsTerminal, switches to Valorant before countdown ends
    windows = [
        WindowInfo(pid=30, process_name="WindowsTerminal.exe", title="Terminal"),
        WindowInfo(pid=99, process_name="VALORANT-Win64-Shipping.exe", title="VALORANT"),
    ]
    call_idx = 0

    def _switching_window() -> WindowInfo:
        nonlocal call_idx
        win = windows[min(call_idx, len(windows) - 1)]
        call_idx += 1
        return win

    pasted = False

    def _paste() -> bool:
        nonlocal pasted
        pasted = True
        return True

    dispatcher = SafeDispatcher(
        config=_make_config(mode="AUTO_SEND", countdown=0.05),
        get_window_fn=_switching_window,
        set_clipboard_fn=lambda _: True,
        paste_fn=_paste,
        enter_fn=lambda: True,
    )
    res = dispatcher.dispatch("alt-tab race test")
    assert res.status == "BLOCKED"
    assert res.reason.startswith("BLOCKED_GAME:")
    assert pasted is False
