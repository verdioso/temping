"""Configuration and XDG path management for TemPing."""
from __future__ import annotations

import copy
import json
import os
import tempfile
from pathlib import Path

DEFAULT_CONFIG: dict = {
    "version": 1,
    "interval_minutes": 5.0,
    "poll_seconds": 5.0,
    "fast_poll_seconds": 1.0,
    "near_limit_margin_c": 5.0,
    "cooldown_seconds": 60.0,
    "hysteresis_c": 2.0,
    "recovery_hold_seconds": 10.0,
    "nvidia_idle_backoff_seconds": 30.0,
    "warning_offset_c": 5.0,
    "warning_duration_seconds": 20.0,
    "notify_enabled": True,
    "log_rotation_days": 7,
    "max_log_bytes": 5 * 1024 * 1024,
    "backup_count": 5,
    "sensors": [],
}


def config_dir() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "temping"


def state_dir() -> Path:
    base = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    return base / "temping"


def config_path() -> Path:
    return config_dir() / "config.json"


def log_path() -> Path:
    return state_dir() / "temping.log"


def spikes_log_path() -> Path:
    return state_dir() / "spikes.log"


def validate_config(data: dict) -> dict:
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ValueError("Unsupported config format (expected version=1)")
    interval = float(data.get("interval_minutes", 5.0))
    poll = float(data.get("poll_seconds", 5.0))
    fast_poll = float(data.get("fast_poll_seconds", 1.0))
    near_margin = float(data.get("near_limit_margin_c", 5.0))
    cooldown = float(data.get("cooldown_seconds", 60.0))
    hysteresis = float(data.get("hysteresis_c", 2.0))
    recovery_hold = float(data.get("recovery_hold_seconds", 10.0))
    nv_backoff = float(data.get("nvidia_idle_backoff_seconds", 30.0))
    warn_offset = float(data.get("warning_offset_c", 5.0))
    warn_duration = float(data.get("warning_duration_seconds", 20.0))
    notify_enabled = bool(data.get("notify_enabled", True))
    rotation_days = int(data.get("log_rotation_days", 7))
    max_bytes = int(data.get("max_log_bytes", 5 * 1024 * 1024))
    backups = int(data.get("backup_count", 5))
    if interval <= 0 or poll <= 0 or fast_poll <= 0:
        raise ValueError("interval_minutes, poll_seconds, and fast_poll_seconds must be > 0")
    if cooldown < 0 or hysteresis < 0 or recovery_hold < 0 or nv_backoff < 0 or near_margin < 0:
        raise ValueError("cooldown, hysteresis, recovery_hold, backoff, and margin values must be >= 0")
    if warn_offset < 0 or warn_duration < 0:
        raise ValueError("warning_offset_c and warning_duration_seconds must be >= 0")
    if rotation_days < 0:
        raise ValueError("log_rotation_days must be >= 0")
    if max_bytes < 4096 or backups < 0:
        raise ValueError("Invalid log rotation limits")
    sensors = data.get("sensors", [])
    if not isinstance(sensors, list):
        raise ValueError("sensors must be a list")
    cleaned = []
    seen = set()
    for s in sensors:
        if not isinstance(s, dict) or not s.get("id"):
            continue
        sid = str(s["id"])
        if sid in seen:
            continue
        seen.add(sid)
        threshold = s.get("threshold_c")
        entry = {
            "id": sid,
            "name": str(s.get("name", sid)),
            "driver": str(s.get("driver", "")),
            "kind": str(s.get("kind", "hwmon")),
            "enabled": bool(s.get("enabled", True)),
            "threshold_c": None if threshold is None else float(threshold),
        }
        if s.get("pci_slot"):
            entry["pci_slot"] = str(s["pci_slot"])
        cleaned.append(entry)
    return {
        "version": 1,
        "interval_minutes": interval,
        "poll_seconds": poll,
        "fast_poll_seconds": fast_poll,
        "near_limit_margin_c": near_margin,
        "cooldown_seconds": cooldown,
        "hysteresis_c": hysteresis,
        "recovery_hold_seconds": recovery_hold,
        "nvidia_idle_backoff_seconds": nv_backoff,
        "warning_offset_c": warn_offset,
        "warning_duration_seconds": warn_duration,
        "notify_enabled": notify_enabled,
        "log_rotation_days": rotation_days,
        "max_log_bytes": max_bytes,
        "backup_count": backups,
        "sensors": cleaned,
    }


def load_config(path: Path | None = None) -> dict:
    target = path or config_path()
    if not target.exists():
        return copy.deepcopy(DEFAULT_CONFIG)
    return validate_config(json.loads(target.read_text(encoding="utf-8")))


def save_config(data: dict, path: Path | None = None) -> Path:
    validated = validate_config(data)
    target = path or config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".config-", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(validated, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return target
