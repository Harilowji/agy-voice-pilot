"""CI-safe unit tests for 3-layer OS Emergency Stop."""

from __future__ import annotations

from dataclasses import dataclass, field

import psutil

from agy_voice_pilot.config import EmergencyStopConfig
from agy_voice_pilot.emergency_stop import (
    EmergencyStopController,
    MouseCornerFailsafe,
    is_stop_command,
    is_windows_mcp_process,
    terminate_windows_mcp_processes,
)

DEFAULT_STOP_KEYWORDS = [
    "dừng",
    "dừng lại",
    "dừng ngay",
    "stop",
    "hủy",
    "ngưng",
    "tắt ngay",
    "abort",
    "cancel",
]


@dataclass
class FakeProcess:
    pid: int
    name: str
    cmdline: list[str]
    fail_terminate_wait: bool = False
    terminated: bool = False
    killed: bool = False
    info: dict[str, object] = field(init=False)

    def __post_init__(self) -> None:
        self.info = {"pid": self.pid, "name": self.name, "cmdline": self.cmdline}

    def terminate(self) -> None:
        self.terminated = True

    def wait(self, timeout: float | None = None) -> int:
        del timeout
        if self.fail_terminate_wait:
            raise psutil.TimeoutExpired(seconds=0.01, pid=self.pid)
        return 0

    def kill(self) -> None:
        self.killed = True


def test_voice_stop_intercept_blocks_stop_phrases_and_allows_coding_prompts() -> None:
    for phrase in (
        "dừng",
        "dừng lại",
        "Dừng lại!",
        "dừng lại ngay",
        "stop",
        "STOP!",
        "stop now",
        "hủy",
        "hủy đi",
        "ngưng",
        "tắt ngay",
        "abort",
        "cancel please",
    ):
        assert is_stop_command(phrase, DEFAULT_STOP_KEYWORDS), f"Expected stop match for: {phrase!r}"

    for normal_prompt in (
        "viết hàm python để xử lý danh sách stop words trong tiếng anh",
        "hãy sửa nút stop màu đỏ trong thanh điều hướng của ứng dụng",
        "tạo unit test cho chức năng cancel subscription",
        "chạy pytest và báo kết quả",
    ):
        assert not is_stop_command(
            normal_prompt, DEFAULT_STOP_KEYWORDS
        ), f"Should NOT intercept normal prompt: {normal_prompt!r}"


def test_voice_stop_intercept_prevents_chat_dispatch() -> None:
    cfg = EmergencyStopConfig(stop_keywords=DEFAULT_STOP_KEYWORDS, beep_on_stop=False)
    dispatched: list[str] = []
    stopped_events: list[str] = []
    tts_cut = False
    rec_aborted = False

    def _cancel_rec() -> None:
        nonlocal rec_aborted
        rec_aborted = True

    def _stop_tts() -> None:
        nonlocal tts_cut
        tts_cut = True

    controller = EmergencyStopController(
        config=cfg,
        on_cancel_recording=_cancel_rec,
        on_stop_tts=_stop_tts,
        on_stopped=lambda ev: stopped_events.append(ev.source),
        process_iter_fn=lambda _attrs: [],
    )

    for text in ("dừng lại", "stop"):
        result = controller.check_voice_transcript(text)
        if result is None:
            dispatched.append(text)

    assert dispatched == [], "Stop words must NEVER be dispatched into chat"
    assert rec_aborted is True
    assert tts_cut is True
    assert len(stopped_events) == 2
    assert stopped_events[0].startswith("voice:")


def test_mouse_corner_failsafe_triggers_only_after_hold_duration() -> None:
    failsafe = MouseCornerFailsafe(threshold_px=5, hold_sec=0.25, enabled=True)

    # Outside corner -> never triggers
    assert failsafe.evaluate_position(100, 100, now=0.0) is False
    assert failsafe.evaluate_position(6, 0, now=0.1) is False

    # Enter (0, 0) at t=1.0 -> must wait full 0.25s
    assert failsafe.evaluate_position(0, 0, now=1.00) is False
    assert failsafe.evaluate_position(3, 4, now=1.20) is False
    assert failsafe.evaluate_position(0, 0, now=1.25) is True

    # Latched while remaining in corner -> no spam triggers
    assert failsafe.evaluate_position(0, 0, now=1.50) is False
    assert failsafe.evaluate_position(2, 2, now=2.00) is False

    # Move out and return -> re-armed cleanly
    assert failsafe.evaluate_position(200, 200, now=2.10) is False
    assert failsafe.evaluate_position(0, 0, now=3.00) is False
    assert failsafe.evaluate_position(0, 0, now=3.26) is True

    # Disabled failsafe never triggers
    failsafe.enabled = False
    assert failsafe.evaluate_position(0, 0, now=4.00) is False
    assert failsafe.evaluate_position(0, 0, now=5.00) is False


def test_terminate_kills_only_windows_mcp_and_protects_host_apps() -> None:
    fake_procs = [
        FakeProcess(pid=101, name="Antigravity.exe", cmdline=["Antigravity.exe", "--mcp", "windows-mcp"]),
        FakeProcess(pid=102, name="Code.exe", cmdline=["Code.exe", "windows-mcp"]),
        FakeProcess(pid=103, name="WindowsTerminal.exe", cmdline=["WindowsTerminal.exe"]),
        FakeProcess(pid=104, name="pwsh.exe", cmdline=["pwsh.exe", "-File", "toggle_mcp.ps1"]),
        FakeProcess(pid=105, name="python.exe", cmdline=["python.exe", "-m", "pytest", "tests/"]),
        FakeProcess(pid=106, name="python.exe", cmdline=["python.exe", "-m", "agy_voice_pilot"]),
        FakeProcess(pid=201, name="windows-mcp.exe", cmdline=["windows-mcp.exe", "serve"]),
        FakeProcess(pid=202, name="uvx.exe", cmdline=["uvx", "windows-mcp", "serve"]),
        FakeProcess(
            pid=203,
            name="python.exe",
            cmdline=["python.exe", "C:\\venv\\Scripts\\windows-mcp.exe", "serve"],
            fail_terminate_wait=True,
        ),
        FakeProcess(pid=301, name="notepad.exe", cmdline=["notepad.exe"]),
    ]

    # Direct classifier assertions
    assert is_windows_mcp_process(101, "Antigravity.exe", ["Antigravity.exe", "windows-mcp"]) is False
    assert is_windows_mcp_process(102, "Code.exe", ["Code.exe", "windows-mcp"]) is False
    assert is_windows_mcp_process(105, "python.exe", ["python.exe", "-m", "pytest"]) is False
    assert is_windows_mcp_process(201, "windows-mcp.exe", ["windows-mcp.exe", "serve"]) is True
    assert is_windows_mcp_process(202, "uvx.exe", ["uvx", "windows-mcp", "serve"]) is True

    killed_pids = terminate_windows_mcp_processes(
        process_iter_fn=lambda _attrs: fake_procs,
        timeout_sec=0.02,
        current_pid=99999,
    )

    assert sorted(killed_pids) == [201, 202, 203]

    by_pid = {p.pid: p for p in fake_procs}
    # Protected & unrelated processes MUST be untouched
    for safe_pid in (101, 102, 103, 104, 105, 106, 301):
        assert by_pid[safe_pid].terminated is False, f"Protected process {safe_pid} was terminated!"
        assert by_pid[safe_pid].killed is False, f"Protected process {safe_pid} was killed!"

    # windows-mcp processes terminated, and stubborn PID 203 escalated to kill()
    assert by_pid[201].terminated is True
    assert by_pid[202].terminated is True
    assert by_pid[203].terminated is True
    assert by_pid[203].killed is True


def test_emergency_stop_controller_latency_and_ctrl_c_guard() -> None:
    cfg = EmergencyStopConfig(send_ctrl_c_on_stop=True, beep_on_stop=False)
    ctrl_c_calls = 0

    def _send_ctrl_c() -> bool:
        nonlocal ctrl_c_calls
        ctrl_c_calls += 1
        return True

    mcp_proc = FakeProcess(pid=401, name="uvx.exe", cmdline=["uvx", "windows-mcp", "serve"])
    controller = EmergencyStopController(
        config=cfg,
        is_ctrl_c_target_fn=lambda: True,
        send_ctrl_c_fn=_send_ctrl_c,
        process_iter_fn=lambda _attrs: [mcp_proc],
    )

    result = controller.trigger(source="hotkey:F12")
    assert result.killed_pids == [401]
    assert result.ctrl_c_sent is True
    assert ctrl_c_calls == 1
    assert result.elapsed_ms < 100.0
