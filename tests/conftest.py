"""Shared pytest configuration and UTF-8 console setup."""

from __future__ import annotations

from pathlib import Path

import pytest

from agy_voice_pilot.config import ensure_utf8_stdio

ensure_utf8_stdio()


@pytest.fixture(scope="session")
def repo_root() -> Path:
    return Path(__file__).resolve().parents[1]
