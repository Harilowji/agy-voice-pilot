"""Config-driven hotkey parsing, Win32 anti-stuck modifier verification, and per-action debounce."""

from __future__ import annotations

import ctypes
import sys
import time
from collections.abc import Callable, Mapping
from typing import Any

_MODIFIER_ALIASES: dict[str, str] = {
    "ctrl": "ctrl",
    "control": "ctrl",
    "ctrl_l": "ctrl",
    "ctrl_r": "ctrl",
    "alt": "alt",
    "alt_l": "alt",
    "alt_r": "alt",
    "alt_gr": "alt",
    "option": "alt",
    "shift": "shift",
    "shift_l": "shift",
    "shift_r": "shift",
    "win": "win",
    "cmd": "win",
    "cmd_l": "win",
    "cmd_r": "win",
    "super": "win",
    "meta": "win",
}

_MODIFIER_VKS: dict[str, tuple[int, ...]] = {
    "ctrl": (0x11, 0xA2, 0xA3),
    "alt": (0x12, 0xA4, 0xA5),
    "shift": (0x10, 0xA0, 0xA1),
    "win": (0x5B, 0x5C),
}

DEFAULT_DEBOUNCE_ACTIONS: dict[str, float] = {
    "emergency_stop": 0.35,
    "read_clipboard": 0.35,
}


def _win32_is_vk_down(vk: int) -> bool:
    if sys.platform != "win32":
        return True
    try:
        return bool(ctypes.windll.user32.GetAsyncKeyState(int(vk)) & 0x8000)
    except Exception:
        return True


def parse_hotkey_spec(spec: str) -> tuple[frozenset[str], str]:
    """Parse specs like 'ctrl+alt+r', 'ctrl+shift+v', 'f9', 'f12' into (modifiers, main_key)."""
    raw = spec.strip().lower()
    if not raw:
        raise ValueError("Hotkey specification cannot be empty")

    parts = [part.strip() for part in raw.split("+")]
    if any(not part for part in parts):
        raise ValueError(f"Malformed hotkey specification: {spec!r}")

    modifiers: set[str] = set()
    non_modifiers: list[str] = []

    for part in parts:
        mod = _MODIFIER_ALIASES.get(part)
        if mod is not None:
            modifiers.add(mod)
        else:
            non_modifiers.append(part)

    if len(non_modifiers) != 1:
        raise ValueError(f"Hotkey specification {spec!r} must have exactly one non-modifier key")

    return frozenset(modifiers), non_modifiers[0]


def extract_key_name(key: Any) -> str:
    """Extract normalized lowercase key name from pynput Key/KeyCode or string."""
    if isinstance(key, str):
        return key.strip().lower()
    name = getattr(key, "name", None)
    if name:
        return str(name).strip().lower()
    char = getattr(key, "char", None)
    if char and len(str(char)) == 1 and ord(str(char)) >= 32:
        return str(char).lower()
    vk = getattr(key, "vk", None)
    if isinstance(vk, int) and (0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A):
        return chr(vk).lower()
    return ""


def _matches_main_key(key: Any, main_key: str) -> bool:
    name = extract_key_name(key)
    if name == main_key:
        return True
    if len(main_key) == 1 and main_key.isalnum():
        vk = getattr(key, "vk", None)
        if isinstance(vk, int) and vk == ord(main_key.upper()):
            return True
    return False


class HotkeyMatcher:
    """Matches configured hotkeys with Win32 anti-stuck modifier checks and per-action debounce."""

    def __init__(
        self,
        bindings: Mapping[str, str],
        debounce_actions: Mapping[str, float] | None = None,
        default_debounce_sec: float = 0.35,
        is_vk_down_fn: Callable[[int], bool] | None = None,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        parsed: list[tuple[str, frozenset[str], str]] = []
        for action, spec in bindings.items():
            if not spec or not spec.strip():
                continue
            mods, main_key = parse_hotkey_spec(spec)
            parsed.append((action, mods, main_key))

        # Evaluate emergency_stop first, then more specific combos (more modifiers first)
        parsed.sort(key=lambda item: (0 if item[0] == "emergency_stop" else 1, -len(item[1])))
        self._bindings = parsed

        if debounce_actions is not None:
            self._debounce_sec = {k: max(0.0, float(v)) for k, v in debounce_actions.items()}
        else:
            self._debounce_sec = {
                action: max(0.0, float(default_debounce_sec))
                for action in DEFAULT_DEBOUNCE_ACTIONS
                if action in bindings
            }

        self._use_os_modifier_check = is_vk_down_fn is not None or sys.platform == "win32"
        self._is_vk_down_fn = is_vk_down_fn or _win32_is_vk_down
        self._clock_fn = clock_fn

        self._pressed_modifiers: set[str] = set()
        self._last_fired: dict[str, float] = {}

    @property
    def pressed_modifiers(self) -> frozenset[str]:
        return frozenset(self._pressed_modifiers)

    def _is_modifier_physically_down(self, modifier: str) -> bool:
        vks = _MODIFIER_VKS.get(modifier, ())
        return any(self._is_vk_down_fn(vk) for vk in vks)

    def _sync_stale_modifiers(self) -> None:
        """Drop modifiers stuck in software state when OS reports them released."""
        if not self._use_os_modifier_check:
            return
        stale = [
            mod for mod in self._pressed_modifiers if not self._is_modifier_physically_down(mod)
        ]
        for mod in stale:
            self._pressed_modifiers.discard(mod)

    def _modifiers_satisfied(self, required: frozenset[str]) -> bool:
        if not required:
            return True
        self._sync_stale_modifiers()
        if not required.issubset(self._pressed_modifiers):
            return False
        if self._use_os_modifier_check:
            return all(self._is_modifier_physically_down(mod) for mod in required)
        return True

    def _check_debounce(self, action: str) -> bool:
        cooldown = self._debounce_sec.get(action, 0.0)
        if cooldown <= 0.0:
            return True
        now = self._clock_fn()
        last = self._last_fired.get(action)
        if last is not None and (now - last) < cooldown:
            return False
        self._last_fired[action] = now
        return True

    def on_press(self, key: Any) -> str | None:
        """Process a key-press event; return matched action name or None."""
        name = extract_key_name(key)
        mod = _MODIFIER_ALIASES.get(name)
        if mod is not None:
            self._pressed_modifiers.add(mod)
            return None

        for action, req_mods, main_key in self._bindings:
            if not _matches_main_key(key, main_key):
                continue
            if not self._modifiers_satisfied(req_mods):
                continue
            if not self._check_debounce(action):
                return None
            return action
        return None

    def on_release(self, key: Any) -> str | None:
        """Process a key-release event; update modifiers and return released action if matched."""
        name = extract_key_name(key)
        mod = _MODIFIER_ALIASES.get(name)
        if mod is not None:
            self._pressed_modifiers.discard(mod)
            return None

        for action, _req_mods, main_key in self._bindings:
            if _matches_main_key(key, main_key):
                return action
        return None
