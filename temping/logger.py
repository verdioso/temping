"""Periodic and threshold-triggered temperature logger for TemPing."""
from __future__ import annotations

import logging
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Callable

from .config import load_config, log_path, save_config
from .sensors import Reading, SensorReader, scan_sensors


def build_file_logger(target_log: Path, max_bytes: int, backup_count: int) -> logging.Logger:
    target_log.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(f"temping.file.{target_log}")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for h in list(logger.handlers):
        logger.removeHandler(h)
        h.close()
    handler = RotatingFileHandler(
        target_log,
        maxBytes=max_bytes,
        backupCount=backup_count,
        encoding="utf-8",
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S"))
    logger.addHandler(handler)
    return logger


def format_readings(readings: list[Reading]) -> str:
    parts = []
    for r in readings:
        if r.temp_c is not None:
            parts.append(f"{r.name}: {r.temp_c:.1f}°C")
        elif r.status == "sleeping":
            parts.append(f"{r.name}: asleep")
        else:
            parts.append(f"{r.name}: n/a")
    return " | ".join(parts) if parts else "no enabled sensors"


class TempMonitorEngine:
    """Evaluates periodic heartbeat and threshold spike/recovery events."""

    def __init__(self, config: dict, file_logger: logging.Logger) -> None:
        self.config = config
        self.log = file_logger
        self.next_ping_at: float = 0.0
        self.in_spike: dict[str, bool] = {}
        self.last_spike_log: dict[str, float] = {}
        self.peaks: dict[str, float] = {}

    def log_scan(self, readings: list[Reading]) -> None:
        enabled = [s for s in self.config.get("sensors", []) if s.get("enabled")]
        self.log.info(
            "[SCAN] sensors=%d enabled=%d interval=%.1fm poll=%.1fs | %s",
            len(self.config.get("sensors", [])),
            len(enabled),
            self.config["interval_minutes"],
            self.config["poll_seconds"],
            format_readings(readings),
        )

    def step(self, readings: list[Reading], now: float | None = None) -> list[str]:
        now = time.monotonic() if now is None else now
        events: list[str] = []
        thresholds = {s["id"]: s.get("threshold_c") for s in self.config.get("sensors", [])}
        hysteresis = float(self.config.get("hysteresis_c", 2.0))
        cooldown = float(self.config.get("cooldown_seconds", 60.0))
        interval_s = float(self.config.get("interval_minutes", 5.0)) * 60.0

        for r in readings:
            if r.temp_c is None:
                continue
            prev_peak = self.peaks.get(r.sensor_id)
            if prev_peak is None or r.temp_c > prev_peak:
                self.peaks[r.sensor_id] = r.temp_c

            limit = thresholds.get(r.sensor_id)
            if limit is None:
                continue

            spiking = self.in_spike.get(r.sensor_id, False)
            if r.temp_c >= limit:
                last_at = self.last_spike_log.get(r.sensor_id, float("-inf"))
                if not spiking or (now - last_at) >= cooldown:
                    msg = f"[SPIKE] {r.name}: {r.temp_c:.1f}°C (threshold >= {limit:.1f}°C)"
                    self.log.info(msg)
                    events.append(msg)
                    self.in_spike[r.sensor_id] = True
                    self.last_spike_log[r.sensor_id] = now
            elif spiking and r.temp_c <= (limit - hysteresis):
                msg = f"[RECOVER] {r.name}: {r.temp_c:.1f}°C (below {limit - hysteresis:.1f}°C)"
                self.log.info(msg)
                events.append(msg)
                self.in_spike[r.sensor_id] = False

        if now >= self.next_ping_at:
            msg = f"[PING] {format_readings(readings)}"
            self.log.info(msg)
            events.append(msg)
            self.next_ping_at = now + interval_s

        return events


def ensure_initialized(cfg_path: Path | None = None, sys_root: Path = Path("/sys")) -> dict:
    """Load config or perform first-run sensor discovery and save it."""
    target = cfg_path
    cfg = load_config(target)
    if not cfg["sensors"]:
        cfg["sensors"] = scan_sensors(cfg, sys_root=sys_root)
        save_config(cfg, target)
    return cfg


def run_daemon(
    cfg_path: Path | None = None,
    target_log: Path | None = None,
    sys_root: Path = Path("/sys"),
    stop_check: Callable[[], bool] | None = None,
) -> int:
    import signal
    from .config import config_path as default_config_path

    resolved_cfg = cfg_path or default_config_path()
    cfg = ensure_initialized(resolved_cfg, sys_root=sys_root)
    last_mtime = resolved_cfg.stat().st_mtime_ns if resolved_cfg.exists() else 0
    reader = SensorReader(sys_root=sys_root)
    file_logger = build_file_logger(
        target_log or log_path(),
        max_bytes=cfg["max_log_bytes"],
        backup_count=cfg["backup_count"],
    )
    engine = TempMonitorEngine(cfg, file_logger)
    initial = reader.read(cfg["sensors"], only_enabled=True)
    engine.log_scan(initial)
    engine.next_ping_at = time.monotonic() + cfg["interval_minutes"] * 60.0

    stopped = False

    def _handle_stop(*_):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)

    while not stopped:
        if stop_check and stop_check():
            break
        try:
            mtime = resolved_cfg.stat().st_mtime_ns if resolved_cfg.exists() else 0
            if mtime != last_mtime:
                new_cfg = load_config(resolved_cfg)
                engine.config = new_cfg
                cfg = new_cfg
                last_mtime = mtime
                file_logger.info("[CONFIG] Reloaded configuration")
        except (OSError, ValueError):
            pass
        readings = reader.read(cfg["sensors"], only_enabled=True)
        engine.step(readings)
        time.sleep(float(cfg["poll_seconds"]))
    return 0
