"""Offline unit tests for zero-dependency LocalLLMPostProcessor and Whisper glossary."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import numpy as np

from agy_voice_pilot.config import PostProcessConfig, load_config
from agy_voice_pilot.main import VoicePilotApp
from agy_voice_pilot.post_processor import LocalLLMPostProcessor, build_whisper_initial_prompt
from agy_voice_pilot.stt_engine import WhisperSTTEngine


class _FakeHTTPResponse:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, *args: Any) -> None:
        del args


def test_build_whisper_initial_prompt_deduplicates_and_formats() -> None:
    assert build_whisper_initial_prompt("", []) == ""
    assert build_whisper_initial_prompt("Custom prompt", []) == "Custom prompt"
    assert (
        build_whisper_initial_prompt("", ["Antigravity", "pytest", "PYTEST", "ruff", "  "])
        == "Antigravity, pytest, ruff"
    )
    merged = build_whisper_initial_prompt(
        "Antigravity, GitHub, pytest.",
        ["antigravity", "ruff", "uv", "RUFF", "pyproject.toml"],
    )
    assert merged == "Antigravity, GitHub, pytest, ruff, uv, pyproject.toml"


def test_post_processor_success_clean_and_polish_modes() -> None:
    captured_requests: list[tuple[str, dict[str, Any], float]] = []

    def _fake_opener(req: urllib.request.Request, timeout: float) -> _FakeHTTPResponse:
        assert req.data is not None
        payload = json.loads(req.data.decode("utf-8"))
        captured_requests.append((req.full_url, payload, timeout))
        reply = {
            "choices": [
                {
                    "message": {
                        "content": "Chạy pytest và ruff trên pyproject.toml.",
                    }
                }
            ]
        }
        return _FakeHTTPResponse(json.dumps(reply).encode("utf-8"))

    cfg = PostProcessConfig(
        enabled=True,
        base_url="http://localhost:1234/v1/",
        model="qwen/qwen3-14b",
        mode="polish",
        timeout_sec=0.8,
        temperature=0.15,
        max_tokens=256,
        reasoning_effort="none",
        glossary=["pytest", "ruff", "pyproject.toml"],
    )
    processor = LocalLLMPostProcessor(cfg, opener_fn=_fake_opener)
    res = processor.process(
        "ờm kiểu như chạy pai tét với rắp trên file pai pro ject chấm tom đi", "vi"
    )

    assert res.changed is True
    assert res.fallback_reason is None
    assert res.text == "Chạy pytest và ruff trên pyproject.toml."
    assert res.elapsed_ms >= 0.0

    assert len(captured_requests) == 1
    url, payload, timeout = captured_requests[0]
    assert url == "http://localhost:1234/v1/chat/completions"
    assert timeout == 0.8
    assert payload["model"] == "qwen/qwen3-14b"
    assert payload["stream"] is False
    assert payload["reasoning_effort"] == "none"
    assert "pyproject.toml" in payload["messages"][0]["content"]


def test_post_processor_short_circuits_when_disabled_or_short() -> None:
    called = False

    def _never_called(req: urllib.request.Request, timeout: float) -> _FakeHTTPResponse:
        nonlocal called
        del req, timeout
        called = True
        return _FakeHTTPResponse(b"{}")

    disabled = LocalLLMPostProcessor(PostProcessConfig(enabled=False), opener_fn=_never_called)
    r1 = disabled.process("chạy pytest nhanh giúp mình")
    assert r1.text == "chạy pytest nhanh giúp mình"
    assert r1.changed is False
    assert r1.fallback_reason == "disabled"
    assert called is False

    enabled = LocalLLMPostProcessor(PostProcessConfig(enabled=True), opener_fn=_never_called)
    r2 = enabled.process("ok")
    assert r2.text == "ok"
    assert r2.changed is False
    assert r2.fallback_reason == "too_short"
    assert called is False


def test_post_processor_fail_open_guards() -> None:
    raw = "kiểm tra giúp lỗi pytest ở module dispatcher"
    cfg = PostProcessConfig(enabled=True, timeout_sec=0.2)

    # 1. TimeoutError
    def _timeout(req: urllib.request.Request, timeout: float) -> Any:
        del req, timeout
        raise TimeoutError("timed out")

    r_timeout = LocalLLMPostProcessor(cfg, opener_fn=_timeout).process(raw)
    assert r_timeout.text == raw
    assert r_timeout.changed is False
    assert r_timeout.fallback_reason == "request_error:TimeoutError"

    # 2. URLError (connection refused)
    def _refused(req: urllib.request.Request, timeout: float) -> Any:
        del req, timeout
        raise urllib.error.URLError("Connection refused")

    r_refused = LocalLLMPostProcessor(cfg, opener_fn=_refused).process(raw)
    assert r_refused.text == raw
    assert r_refused.changed is False
    assert r_refused.fallback_reason == "request_error:URLError"

    # 3. Malformed JSON
    r_bad_json = LocalLLMPostProcessor(
        cfg, opener_fn=lambda _r, _t: _FakeHTTPResponse(b"{not-valid-json")
    ).process(raw)
    assert r_bad_json.text == raw
    assert r_bad_json.changed is False
    assert r_bad_json.fallback_reason is not None
    assert r_bad_json.fallback_reason.startswith("invalid_json:")

    # 4. Empty output
    empty_payload = json.dumps({"choices": [{"message": {"content": "   "}}]}).encode("utf-8")
    r_empty = LocalLLMPostProcessor(
        cfg, opener_fn=lambda _r, _t: _FakeHTTPResponse(empty_payload)
    ).process(raw)
    assert r_empty.text == raw
    assert r_empty.changed is False
    assert r_empty.fallback_reason == "empty_output"

    # 5. Runaway output (> max(len * 2.5, 400))
    runaway_text = "Sure! Here is a long explanation. " * 20
    runaway_payload = json.dumps({"choices": [{"message": {"content": runaway_text}}]}).encode(
        "utf-8"
    )
    r_runaway = LocalLLMPostProcessor(
        cfg, opener_fn=lambda _r, _t: _FakeHTTPResponse(runaway_payload)
    ).process(raw)
    assert r_runaway.text == raw
    assert r_runaway.changed is False
    assert r_runaway.fallback_reason == "runaway_output"


def test_config_backward_compatibility_when_post_process_omitted(
    repo_root: Path,
    tmp_path: Path,
) -> None:
    legacy_example = tmp_path / "config.legacy.json"
    legacy_example.write_text(
        json.dumps(
            {
                "language": "vi",
                "paths": {
                    "whisper_model_dir": "./.runtime/models",
                    "temp_dir": "./.runtime/temp",
                },
            }
        ),
        encoding="utf-8",
    )
    cfg = load_config(
        project_root=repo_root,
        example_path=legacy_example,
        local_path=tmp_path / "missing_local.json",
        env={},
        create_dirs=False,
    )
    assert cfg.post_process.enabled is False
    assert cfg.post_process.mode == "clean"
    assert cfg.post_process.timeout_sec == 0.8
    assert isinstance(cfg.post_process.glossary, list)


def test_stt_passes_glossary_merged_initial_prompt_and_estop_precedes_post_processor(
    repo_root: Path,
) -> None:
    cfg = load_config(
        project_root=repo_root,
        local_path=repo_root / "nonexistent_local.json",
        env={},
        create_dirs=False,
    )
    cfg.stt.initial_prompt = "CustomBase"
    cfg.post_process.glossary = ["pytest", "LM Studio"]
    cfg.post_process.enabled = True

    # Verify WhisperSTTEngine merges initial_prompt + glossary
    recorded_prompts: list[str | None] = []

    class _FakeModel:
        def transcribe(self, audio: Any, **kwargs: Any) -> tuple[list[Any], None]:
            del audio
            recorded_prompts.append(kwargs.get("initial_prompt"))
            return [], None

    stt = WhisperSTTEngine(cfg)
    stt._model = _FakeModel()
    stt.active_device = "cpu"
    stt.active_compute_type = "int8"
    stt.transcribe(np.zeros(1600, dtype=np.float32))
    assert recorded_prompts == ["CustomBase, pytest, LM Studio"]

    # Verify Layer-3 voice E-Stop intercepts BEFORE LocalLLMPostProcessor is ever called
    app = VoicePilotApp(cfg, use_hud=False)
    llm_called = False
    estop_called = False

    def _fake_transcribe(_audio: Any) -> str:
        return "dừng lại"

    def _fake_process(_text: str, language: str = "vi") -> Any:
        nonlocal llm_called
        del language
        llm_called = True
        raise AssertionError("Post-processor must NEVER run before voice E-Stop check")

    def _fake_estop(text: str) -> Any:
        nonlocal estop_called
        if text == "dừng lại":
            estop_called = True
            return object()
        return None

    app.stt.transcribe = _fake_transcribe  # type: ignore[method-assign]
    app.post_processor.process = _fake_process  # type: ignore[method-assign]
    app.emergency_stop.check_voice_transcript = _fake_estop  # type: ignore[method-assign]

    app._process_recorded_audio(np.zeros(1600, dtype=np.float32))
    assert estop_called is True
    assert llm_called is False
