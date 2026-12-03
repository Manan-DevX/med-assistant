"""Robot configuration persisted in backend/robot_config.json (contract section 4).

Thread-safe: the serial link thread, the vision worker and the event loop all read it.
`ROBOT_SERIAL_PORT` env var overrides `serial_port` at runtime without being persisted
(used by tests so they never grab the real robot port).
"""

from __future__ import annotations

import copy
import json
import os
import re
import threading
from pathlib import Path
from typing import Any

from app.config import BASE_DIR

CONFIG_PATH = Path(os.environ.get("ROBOT_CONFIG_PATH") or (BASE_DIR / "robot_config.json"))

DEFAULTS: dict[str, Any] = {
    "robot_name": "Sunny",
    "elder_name": "",
    "wake_word_enabled": True,
    "serial_port": "auto",
    "baud": 2000000,
    "volume": 0.6,
    "mic_gain": 32,  # measured: gain 8 left speech at -45 dBFS, too quiet for the wake word
    "noise_floor": 0.0,
    "vad_margin_db": 8,
    "camera_rotation": 270,  # this robot: head points right in raw frames
    "camera_mirror": False,
    "pir_swap": False,
    "pir_enabled": True,
    "presence_timeout_s": 8,
    "face_threshold": 0.36,
    "strict_identity": True,
    "identity_grace_s": 90,
    "greet_cooldown_s": 120,
    "followup_window_s": 6,
    "reminder_repeat_minutes": 2,
    "reminder_max_attempts": 3,
    "led_enabled": True,
    # Family messages (dashboard + WhatsApp) wait until someone is in front of the robot
    "messages_wait_for_presence": True,
    "setup_complete": False,
}

VOLUME_HARD_CAP = 0.75


class ConfigError(ValueError):
    pass


def _bool(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    raise ConfigError("must be true or false")


def _num(lo: float, hi: float, integer: bool = False):
    def check(v: Any):
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ConfigError("must be a number")
        if not (lo <= v <= hi):
            raise ConfigError(f"must be between {lo} and {hi}")
        if integer:
            if int(v) != v:
                raise ConfigError("must be a whole number")
            return int(v)
        return float(v)

    return check


def _name(max_len: int, allow_empty: bool):
    def check(v: Any) -> str:
        if not isinstance(v, str):
            raise ConfigError("must be text")
        v = " ".join(v.split())
        if not v and not allow_empty:
            raise ConfigError("must not be empty")
        if len(v) > max_len:
            raise ConfigError(f"must be at most {max_len} characters")
        if v and not re.fullmatch(r"[^\W\d_][\w .'-]*", v, flags=re.UNICODE):
            raise ConfigError("may only contain letters, spaces, dots, apostrophes and hyphens")
        return v

    return check


def _port(v: Any) -> str:
    if not isinstance(v, str) or not v.strip():
        raise ConfigError('must be "auto" or a port name like "COM12"')
    v = v.strip()
    if v.lower() == "auto":
        return "auto"
    if not re.fullmatch(r"(COM\d{1,3}|/dev/[\w./-]+)", v, flags=re.IGNORECASE):
        raise ConfigError('must be "auto" or a port name like "COM12"')
    return v.upper() if v.upper().startswith("COM") else v


def _rotation(v: Any) -> int:
    if isinstance(v, bool) or v not in (0, 90, 180, 270):
        raise ConfigError("must be one of 0, 90, 180, 270")
    return int(v)


VALIDATORS = {
    "robot_name": _name(20, allow_empty=False),
    "elder_name": _name(40, allow_empty=True),
    "wake_word_enabled": _bool,
    "serial_port": _port,
    "baud": _num(9600, 4000000, integer=True),
    "volume": _num(0.0, VOLUME_HARD_CAP),
    "mic_gain": _num(1, 64),
    "noise_floor": _num(0.0, 1.0),
    "vad_margin_db": _num(1, 40),
    "camera_rotation": _rotation,
    "camera_mirror": _bool,
    "pir_swap": _bool,
    "pir_enabled": _bool,
    "presence_timeout_s": _num(1, 600),
    "face_threshold": _num(0.05, 0.95),
    "strict_identity": _bool,
    "identity_grace_s": _num(0, 86400),
    "greet_cooldown_s": _num(0, 86400),
    "followup_window_s": _num(0, 60),
    "reminder_repeat_minutes": _num(0.25, 120),
    "reminder_max_attempts": _num(1, 20, integer=True),
    "led_enabled": _bool,
    "messages_wait_for_presence": _bool,
    "setup_complete": _bool,
}


class ConfigStore:
    def __init__(self, path: Path = CONFIG_PATH) -> None:
        self.path = path
        self._lock = threading.RLock()
        self._data: dict[str, Any] = copy.deepcopy(DEFAULTS)
        self.load()

    def load(self) -> None:
        with self._lock:
            data = copy.deepcopy(DEFAULTS)
            if self.path.exists():
                try:
                    raw = json.loads(self.path.read_text(encoding="utf-8"))
                    for key, value in (raw or {}).items():
                        if key in VALIDATORS:
                            try:
                                data[key] = VALIDATORS[key](value)
                            except ConfigError:
                                pass  # keep default for a corrupt value
                except (OSError, json.JSONDecodeError):
                    pass
            self._data = data
            if not self.path.exists():
                self._save_locked()

    def _save_locked(self) -> None:
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._data, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def all(self) -> dict[str, Any]:
        """Effective config (env overrides applied)."""
        with self._lock:
            data = copy.deepcopy(self._data)
        env_port = os.environ.get("ROBOT_SERIAL_PORT")
        if env_port:
            data["serial_port"] = env_port
        return data

    def get(self, key: str) -> Any:
        if key == "serial_port" and os.environ.get("ROBOT_SERIAL_PORT"):
            return os.environ["ROBOT_SERIAL_PORT"]
        with self._lock:
            return self._data.get(key, DEFAULTS.get(key))

    def validate(self, patch: dict[str, Any]) -> dict[str, Any]:
        """Returns the cleaned patch; raises ConfigError("key: reason")."""
        if not isinstance(patch, dict):
            raise ConfigError("body must be a JSON object")
        clean: dict[str, Any] = {}
        for key, value in patch.items():
            if key not in VALIDATORS:
                raise ConfigError(f"{key}: unknown setting")
            try:
                clean[key] = VALIDATORS[key](value)
            except ConfigError as exc:
                raise ConfigError(f"{key}: {exc}") from None
        return clean

    def update(self, clean_patch: dict[str, Any]) -> dict[str, Any]:
        """Apply an already-validated patch. Returns the keys whose value changed."""
        changed: dict[str, Any] = {}
        with self._lock:
            for key, value in clean_patch.items():
                if self._data.get(key) != value:
                    changed[key] = value
                self._data[key] = value
            if changed:
                self._save_locked()
        return changed


config_store = ConfigStore()
