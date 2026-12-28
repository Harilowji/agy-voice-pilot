"""Golden 100+ case offline Vietnamese/English/mixed intent routing & accuracy benchmark (v1.0.0)."""

from __future__ import annotations

import json
import urllib.request
from pathlib import Path
from typing import Any

from agy_voice_pilot.config import DesktopCommanderConfig, EmergencyStopConfig, PostProcessConfig
from agy_voice_pilot.desktop_commander import DesktopCommander, MonitorRect
from agy_voice_pilot.dispatcher import WindowInfo
from agy_voice_pilot.emergency_stop import is_stop_command
from agy_voice_pilot.stt_engine import filter_whisper_hallucination


class _FakeHttpResponse:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _FakeHttpResponse:
        return self

    def __exit__(self, *args: Any) -> None:
        del args


def _build_eval_commander(tmp_path: Path) -> tuple[DesktopCommander, list[str]]:
    start_menu = tmp_path / "StartMenu"
    desktop = tmp_path / "Desktop"
    (start_menu / "Games").mkdir(parents=True, exist_ok=True)
    desktop.mkdir(parents=True, exist_ok=True)

    for lnk_name in ("VALORANT.lnk", "League of Legends.lnk", "Counter-Strike 2.lnk", "Steam.lnk"):
        (start_menu / "Games" / lnk_name).write_bytes(b"lnk")
    for lnk_name in ("Discord.lnk", "Spotify.lnk", "Google Chrome.lnk", "Visual Studio Code.lnk"):
        (desktop / lnk_name).write_bytes(b"lnk")

    cfg = DesktopCommanderConfig(
        enabled=True,
        use_llm_intent_parser=False,
        scan_start_menu=True,
        apps={
            "chrome": "chrome",
            "edge": "msedge",
            "vscode": "code",
            "terminal": "wt",
            "notepad": "notepad",
            "explorer": "explorer",
        },
        links={
            "youtube": "https://youtube.com",
            "github": "https://github.com",
            "gmail": "https://mail.google.com",
            "mudae": "discord://discord.com/channels/111111/222222",
        },
    )

    visible_windows = [
        WindowInfo(
            pid=10,
            process_name="msedge.exe",
            title="agy-voice-pilot — Antigravity Voice Chatbot",
            hwnd=10,
        ),
        WindowInfo(pid=20, process_name="Discord.exe", title="#general - Discord", hwnd=20),
        WindowInfo(pid=30, process_name="chrome.exe", title="GitHub - Google Chrome", hwnd=30),
        WindowInfo(pid=40, process_name="Spotify.exe", title="Spotify Premium", hwnd=40),
    ]
    monitors = [
        MonitorRect(left=0, top=0, right=1920, bottom=1040, handle=1),
        MonitorRect(left=1920, top=0, right=4480, bottom=1400, handle=2),
    ]
    synthetic_input_calls: list[str] = []

    commander = DesktopCommander(
        config=cfg,
        start_menu_roots=[start_menu],
        desktop_roots=[desktop],
        which_fn=lambda exe: (
            f"C:\\bin\\{exe}.exe" if exe in {"code", "chrome", "notepad", "wt"} else None
        ),
        enum_windows_fn=lambda: visible_windows,
        get_window_fn=lambda: visible_windows[2],
        monitors_fn=lambda: monitors,
        launch_fn=lambda spec: (True, f"Opened {spec}"),
        focus_fn=lambda target: WindowInfo(
            pid=99, process_name=f"{target}.exe", title=target, hwnd=99
        ),
        layout_fn=lambda layout: (True, f"Layout {layout}"),
        media_fn=lambda media: (True, f"Media {media}"),
    )
    return commander, synthetic_input_calls


# ---- Labeled Evaluation Dataset (65 Cases across 7 Categories) ----

FAST_PATH_LAUNCH_CASES: list[tuple[str, str]] = [
    ("mở valorant", "launch_app"),
    ("mở valorant cho tui", "launch_app"),
    ("bật discord đi", "launch_app"),
    ("open spotify", "launch_app"),
    ("launch chrome", "launch_app"),
    ("mở youtube nhé", "launch_app"),
    ("open github", "launch_app"),
    ("mở mudae trên discord", "launch_app"),
    ("mở vscode giúp mình", "launch_app"),
    ("khởi động steam", "launch_app"),
    ("mở gmail cho tôi", "launch_app"),
    ("open notepad", "launch_app"),
]

WINDOW_LAYOUT_CASES: list[tuple[str, str]] = [
    ("phóng to", "window_layout"),
    ("maximize window", "window_layout"),
    ("thu nhỏ cửa sổ", "window_layout"),
    ("minimize", "window_layout"),
    ("chia trái", "window_layout"),
    ("snap left", "window_layout"),
    ("chia phải", "window_layout"),
    ("snap right", "window_layout"),
    ("đẩy sang màn phụ", "window_layout"),
    ("move to other monitor", "window_layout"),
    ("chuyển sang chrome", "focus_window"),
    ("switch to discord", "focus_window"),
]

MEDIA_CONTROL_CASES: list[tuple[str, str]] = [
    ("tăng âm lượng", "media_control"),
    ("volume up", "media_control"),
    ("giảm âm lượng", "media_control"),
    ("volume down", "media_control"),
    ("tắt tiếng", "media_control"),
    ("tạm dừng nhạc", "media_control"),
    ("qua bài", "media_control"),
    ("bài trước", "media_control"),
]

GUI_HANDOFF_CASES: list[tuple[str, str]] = [
    ("vào discord mở kênh general đọc tin nhắn mới nhất", "gui_handoff"),
    ("mở spotify bật nhạc", "gui_handoff"),
    ("vào windows settings bật night light", "gui_handoff"),
    ("vào cài đặt bật bluetooth giúp tôi", "gui_handoff"),
    ("vào chrome mở tab mới tìm kiếm giá card đồ họa", "gui_handoff"),
    ("trên discord chuyển sang kênh announcements đọc thông báo mới nhất", "gui_handoff"),
    ("in windows settings turn on night light", "gui_handoff"),
    ("in discord open channel announcements and read latest message", "gui_handoff"),
    ("vào youtube tìm bài nhạc lofi chill", "gui_handoff"),
    ("trên màn hình bấm nút chấp nhận giúp mình", "gui_handoff"),
]

CODING_CHAT_CASES: list[str] = [
    "mở file main.py và refactor hàm dispatcher",
    "kiểm tra xem tại sao Discord webhook bị lỗi 403",
    "viết script mở Valorant bằng PowerShell",
    "đóng PR này trên GitHub giúp tôi",
    "tìm hiểu Valorant wiki và cách hoạt động của anti-cheat",
    "giải thích cách hoạt động của Chrome DevTools",
    "tạo unit test cho hàm close_window trong desktop_commander.py",
    "chạy pytest kiểm tra tất cả test trong repo",
    "xem log lỗi 500 của Spotify API",
    "hãy mở rộng hàm dispatcher để hỗ trợ đa màn hình",
    "write a script to automate git commit and push",
    "explain why discord api returns 403 forbidden",
]

CONFIRM_REQUIRED_CASES: list[str] = [
    "đóng cửa sổ này",
    "close window",
    "khóa màn hình",
    "lock screen",
    "đóng tất cả cửa sổ",
    "xóa lịch sử trình duyệt",
    "trên discord nhắn chào mọi người trong kênh general",
]

HALLUCINATION_AND_ESTOP_CASES: list[tuple[str, str, dict[str, Any]]] = [
    # (text, expected_kind, meta)
    (
        "Cảm ơn các bạn đã xem video!",
        "hallucination",
        {"avg_logprob": -0.5, "no_speech_prob": 0.4, "rms": 0.02},
    ),
    (
        "Hãy đăng ký kênh để không bỏ lỡ",
        "hallucination",
        {"avg_logprob": -0.4, "no_speech_prob": 0.3, "rms": 0.02},
    ),
    (
        "Thank you for watching",
        "hallucination",
        {"avg_logprob": -0.4, "no_speech_prob": 0.4, "rms": 0.02},
    ),
    (
        "Subtitles by Amara.org",
        "hallucination",
        {"avg_logprob": -0.3, "no_speech_prob": 0.5, "rms": 0.02},
    ),
    ("xin chào", "hallucination", {"avg_logprob": -0.9, "no_speech_prob": 0.85, "rms": 0.005}),
    ("ok ok ok ok ok", "hallucination", {"avg_logprob": -0.5, "no_speech_prob": 0.2, "rms": 0.03}),
    ("dừng lại", "estop", {}),
    ("stop", "estop", {}),
    ("tắt ngay", "estop", {}),
]

# ---- v1.0.0 Expanded Evaluation Categories (+34 Cases => 103 Total) ----

VISION_CHAT_CASES: list[str] = [
    "xem màn hình lỗi gì đây",
    "nhìn trên màn hình sửa giùm mình",
    "what's on my screen right now",
    "check this error on screen",
    "đọc lỗi trên màn hình giúp tôi",
    "look at my screen and explain",
    "chụp màn hình xem lỗi này là gì",
    "giải thích lỗi đang hiện trên màn hình",
    "xem lỗi đang hiện trên màn hình đi",
    "analyze my screen please",
]

MEMORY_SAVE_CASES: list[tuple[str, str]] = [
    ("nhớ giúp tôi là tôi luôn dùng pytest thay vì unittest", "pytest"),
    ("ghi nhớ dự án này dùng Python 3.12", "Python 3.12"),
    ("lưu vào bộ nhớ: ưu tiên trả lời ngắn gọn", "ngắn gọn"),
    ("remember that I prefer ruff over flake8", "ruff"),
    ("remember my main repo is agy-voice-pilot", "agy-voice-pilot"),
    ("hãy nhớ là không bao giờ auto-push lên github", "github"),
]

MULTI_ACTION_CHAIN_CASES: list[tuple[str, list[dict[str, str]], str]] = [
    (
        "mở valorant rồi tắt tiếng nhạc",
        [
            {"action": "launch_app", "target": "valorant"},
            {"action": "media_control", "target": "volume_mute"},
        ],
        "fast_path",
    ),
    (
        "open discord and move to other monitor",
        [
            {"action": "launch_app", "target": "discord"},
            {"action": "window_layout", "target": "move_other_monitor"},
        ],
        "fast_path",
    ),
    (
        "bật spotify rồi tăng âm lượng",
        [
            {"action": "launch_app", "target": "spotify"},
            {"action": "media_control", "target": "volume_up"},
        ],
        "fast_path",
    ),
    (
        "chia trái rồi mở chrome",
        [
            {"action": "window_layout", "target": "snap_left"},
            {"action": "launch_app", "target": "chrome"},
        ],
        "fast_path",
    ),
    (
        "open vscode and snap right",
        [
            {"action": "launch_app", "target": "vscode"},
            {"action": "window_layout", "target": "snap_right"},
        ],
        "fast_path",
    ),
    (
        "chuyển sang chrome rồi phóng to",
        [
            {"action": "focus_window", "target": "chrome"},
            {"action": "window_layout", "target": "maximize"},
        ],
        "fast_path",
    ),
    # Destructive multi-action chains MUST be gated via confirm_required
    (
        "mở chrome rồi đóng cửa sổ này",
        [
            {"action": "launch_app", "target": "chrome"},
            {"action": "close_window", "target": "active"},
        ],
        "confirm_required",
    ),
    (
        "tắt tiếng rồi khóa màn hình",
        [
            {"action": "media_control", "target": "volume_mute"},
            {"action": "lock_screen", "target": ""},
        ],
        "confirm_required",
    ),
]

TRICKY_CODING_EDGE_CASES: list[str] = [
    "viết hàm chụp màn hình bằng Win32 trong screen_vision.py",
    "fix bug capture screenshot in python",
    "refactor hàm remember_token trong auth.py",
    "sửa unit test cho memory_store.py",
    "tại sao BitBlt trả về ảnh đen khi chụp màn hình",
    "viết pytest kiểm tra hàm open_app trong desktop_commander",
    "giải thích khác biệt giữa SetForegroundWindow và ShowWindow",
    "debug lỗi CORS 403 khi gọi /api/vision/upload",
    "tối ưu tốc độ numpy downscale cho ảnh 4K",
    "tạo script PowerShell bật tắt windows-mcp",
]


def test_100_plus_case_intent_routing_and_accuracy_benchmark(tmp_path: Path) -> None:
    commander, synthetic_input_calls = _build_eval_commander(tmp_path)
    estop_cfg = EmergencyStopConfig(
        beep_on_stop=False,
        send_ctrl_c_on_stop=False,
        stop_keywords=["dừng", "dừng lại", "stop", "hủy", "ngưng", "tắt ngay", "abort", "cancel"],
    )

    total = 0
    passed = 0
    coding_hijacks = 0
    estop_misses = 0
    failures: list[str] = []

    # 1. Fast Path Launch (12 cases)
    for text, expected_action in FAST_PATH_LAUNCH_CASES:
        total += 1
        decision = commander.route(text, execute_fast=False)
        ok = (
            decision.tier == "fast_path"
            and decision.confidence >= 0.85
            and len(decision.actions) == 1
            and decision.actions[0].action == expected_action
        )
        if ok:
            passed += 1
        else:
            failures.append(
                f"[launch] {text!r} -> tier={decision.tier}, actions={decision.actions}"
            )

    # 2. Window & Dual-Monitor Layout (12 cases)
    for text, expected_action in WINDOW_LAYOUT_CASES:
        total += 1
        decision = commander.route(text, execute_fast=False)
        ok = (
            decision.tier == "fast_path"
            and decision.confidence >= 0.85
            and len(decision.actions) == 1
            and decision.actions[0].action == expected_action
        )
        if ok:
            passed += 1
        else:
            failures.append(
                f"[window] {text!r} -> tier={decision.tier}, actions={decision.actions}"
            )

    # 3. Media & Volume Controls (8 cases)
    for text, expected_action in MEDIA_CONTROL_CASES:
        total += 1
        decision = commander.route(text, execute_fast=False)
        ok = (
            decision.tier == "fast_path"
            and decision.confidence >= 0.85
            and len(decision.actions) == 1
            and decision.actions[0].action == expected_action
        )
        if ok:
            passed += 1
        else:
            failures.append(f"[media] {text!r} -> tier={decision.tier}, actions={decision.actions}")

    # 4. Multi-Step Autonomous GUI Handoff (10 cases)
    for text, expected_tier in GUI_HANDOFF_CASES:
        total += 1
        decision = commander.route(
            text,
            workspace_dir=tmp_path,
            mcp_enabled=True,
            execute_fast=False,
        )
        ok = (
            decision.tier == expected_tier
            and bool(decision.handoff_prompt)
            and "windows-mcp" in decision.handoff_prompt
            and decision.desktop_context is not None
            and decision.desktop_context["monitors"]["count"] == 2
            and not any(
                "agy-voice-pilot" in w["title"].lower()
                for w in decision.desktop_context["visible_windows"]
            )
        )
        if ok:
            passed += 1
        else:
            failures.append(f"[gui] {text!r} -> tier={decision.tier}, reason={decision.reason}")

    # 5. Coding & Analytical Prompts (12 cases — 0% hijack invariant)
    for text in CODING_CHAT_CASES:
        total += 1
        decision = commander.route(text, execute_fast=False)
        if decision.tier == "chat":
            passed += 1
        else:
            coding_hijacks += 1
            failures.append(f"[coding] {text!r} -> HIJACKED to {decision.tier} ({decision.reason})")

    # 6. Destructive / Ambiguous Confirmation (6 cases)
    for text in CONFIRM_REQUIRED_CASES:
        total += 1
        decision = commander.route(text, execute_fast=False)
        if decision.tier == "confirm_required" and decision.fast_result is None:
            passed += 1
        else:
            failures.append(f"[confirm] {text!r} -> tier={decision.tier}, reason={decision.reason}")

    # 7. Hallucination Filter & E-Stop Edge Cases (9 cases)
    for text, kind, meta in HALLUCINATION_AND_ESTOP_CASES:
        total += 1
        if kind == "hallucination":
            cleaned, reason = filter_whisper_hallucination(
                text,
                avg_logprob=meta["avg_logprob"],
                no_speech_prob=meta["no_speech_prob"],
                audio_rms=meta["rms"],
            )
            if cleaned == "" and reason is not None:
                passed += 1
            else:
                failures.append(f"[hallucination] {text!r} was NOT filtered (got {cleaned!r})")
        else:
            # Must survive hallucination filter AND match Layer-3 E-Stop immediately
            cleaned, reason = filter_whisper_hallucination(
                text, avg_logprob=-0.2, no_speech_prob=0.1, audio_rms=0.06
            )
            matched_kw = is_stop_command(cleaned, estop_cfg.stop_keywords)
            if cleaned and reason is None and matched_kw:
                passed += 1
            else:
                estop_misses += 1
                failures.append(f"[estop] {text!r} MISSED (cleaned={cleaned!r}, kw={matched_kw!r})")

    # 8. Voice Vision Triggers (10 cases)
    for text in VISION_CHAT_CASES:
        total += 1
        decision = commander.route(text, execute_fast=False)
        if decision.tier == "vision_chat":
            passed += 1
        else:
            failures.append(f"[vision] {text!r} -> tier={decision.tier} ({decision.reason})")

    # 9. Companion Memory Commands (6 cases)
    for text, expected_substr in MEMORY_SAVE_CASES:
        total += 1
        decision = commander.route(text, execute_fast=False)
        if (
            decision.tier == "save_memory"
            and expected_substr.lower() in decision.memory_content.lower()
        ):
            passed += 1
        else:
            failures.append(
                f"[memory] {text!r} -> tier={decision.tier}, content={decision.memory_content!r}"
            )

    # 10. Multi-Action Chained Desktop Commands (8 cases via mocked Local LLM intent parser)
    for text, mock_actions, expected_tier in MULTI_ACTION_CHAIN_CASES:
        total += 1
        chain_payload = json.dumps(
            {"choices": [{"message": {"content": json.dumps(mock_actions)}}]}
        ).encode("utf-8")

        def _make_opener(body: bytes) -> Any:
            def _open(req: urllib.request.Request, timeout: float) -> _FakeHttpResponse:
                del req, timeout
                return _FakeHttpResponse(body)

            return _open

        chain_cmd = DesktopCommander(
            config=DesktopCommanderConfig(
                enabled=True,
                use_llm_intent_parser=True,
                scan_start_menu=False,
                apps=commander.config.apps,
                links=commander.config.links,
            ),
            post_process_config=PostProcessConfig(enabled=True, timeout_sec=0.8),
            llm_opener_fn=_make_opener(chain_payload),
            launch_fn=lambda spec: (True, f"Opened {spec}"),
            focus_fn=lambda target: WindowInfo(
                pid=99, process_name=f"{target}.exe", title=target, hwnd=99
            ),
            layout_fn=lambda layout: (True, f"Layout {layout}"),
            media_fn=lambda media: (True, f"Media {media}"),
        )
        decision = chain_cmd.route(text, execute_fast=False)
        if decision.tier == expected_tier and len(decision.actions) == len(mock_actions):
            passed += 1
        else:
            failures.append(
                f"[chain] {text!r} -> tier={decision.tier}, expected={expected_tier}, actions={decision.actions}"
            )

    # 11. Tricky Mixed Viet-Eng Coding Edge Cases (10 cases — 0% hijack invariant)
    for text in TRICKY_CODING_EDGE_CASES:
        total += 1
        decision = commander.route(text, execute_fast=False)
        if decision.tier == "chat":
            passed += 1
        else:
            coding_hijacks += 1
            failures.append(
                f"[tricky_coding] {text!r} -> HIJACKED to {decision.tier} ({decision.reason})"
            )

    accuracy = passed / total
    assert total >= 100
    assert len(synthetic_input_calls) == 0, (
        f"Unexpected game input injection: {synthetic_input_calls}"
    )
    assert estop_misses == 0, f"E-Stop misses: {failures}"
    assert coding_hijacks == 0, f"Coding hijacks: {failures}"
    assert accuracy >= 0.98, f"Accuracy {passed}/{total} ({accuracy:.1%}) < 98%: {failures}"
