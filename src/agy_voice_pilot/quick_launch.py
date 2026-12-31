"""Zero-bloat (<60 lines) Start Menu / Desktop shortcut launcher (<50ms, 0 tokens)."""

from __future__ import annotations

import difflib
import os
import re
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

_TRIG = re.compile(
    r"^(?:bật|mở|chạy|khởi\s+động|open|launch|start|run)\s+(?:(?:app|game|ứng\s+dụng|phần\s+mềm)\s+)?(.+)$",
    re.I,
)
_TAIL = re.compile(r"\s+(?:cho\s+tôi|giúp\s+tôi|lên|đi|giùm)$", re.I)
_CODE = set("viết code tạo sửa debug script python html hướng cách write create fix".split())
_MULTI = re.compile(
    r"(?:[,;?？]|->|\b(?:và|rồi|sau\s+đó|là\s+gì|gõ|nhắn|tìm|bấm|click|and|then|type|search|how\s+to)\b)",
    re.I,
)
_SPEC = "notepad|Notepad|notepad.exe,calc|Calculator|calc.exe,calculator|Calculator|calc.exe,cmd|Command Prompt|cmd.exe,powershell|PowerShell|powershell.exe,explorer|File Explorer|explorer.exe,mspaint|Paint|mspaint.exe,paint|Paint|mspaint.exe,taskmgr|Task Manager|taskmgr.exe,settings|Settings|ms-settings:"
_BUILTINS = {k: (n, t) for k, n, t in (p.split("|") for p in _SPEC.split(","))}
_CLEAN = re.compile(r"[^\w\s]")


def _norm(s: str) -> str:
    return " ".join(_CLEAN.sub(" ", s.lower()).split())


class FastAppLauncher:
    def __init__(
        self,
        search_dirs: Sequence[Path] | None = None,
        launch_fn: Callable[[str], Any] | None = None,
    ) -> None:
        self._launch = launch_fn or getattr(os, "startfile", lambda _t: None)
        self._index: dict[str, tuple[str, str]] = dict(_BUILTINS)
        sm = "Microsoft/Windows/Start Menu/Programs"
        dirs = (
            search_dirs
            if search_dirs is not None
            else [
                Path(os.environ.get("PROGRAMDATA", "")) / sm,
                Path(os.environ.get("APPDATA", "")) / sm,
                Path.home() / "Desktop",
                Path.home() / "OneDrive/Desktop",
            ]
        )
        for root in dirs:
            if str(root) and root.is_dir():
                for item in root.rglob("*"):
                    if item.suffix.lower() in {".lnk", ".url"}:
                        self._index.setdefault(_norm(item.stem), (item.stem, str(item)))

    @staticmethod
    def extract_app_query(prompt: str) -> str | None:
        raw = (prompt or "").strip()
        if (
            not raw
            or raw.startswith("/")
            or _MULTI.search(raw)
            or (set(_norm(raw).split()) & _CODE)
        ):
            return None
        m = _TRIG.match(raw)
        q = _norm(_TAIL.sub("", m.group(1)).strip()) if m else ""
        return q if q and len(q.split()) <= 4 else None

    def try_launch(self, prompt: str) -> tuple[str, float] | None:
        q = self.extract_app_query(prompt)
        if not q:
            return None
        hit = self._index.get(q) or next(
            (v for k, v in self._index.items() if q in k.split() or (len(q) >= 3 and q in k)), None
        )
        if not hit:
            close = difflib.get_close_matches(q, self._index.keys(), n=1, cutoff=0.72)
            hit = self._index[close[0]] if close else None
        if not hit:
            return None
        t0 = time.perf_counter()
        self._launch(hit[1])
        return hit[0], (time.perf_counter() - t0) * 1000.0
