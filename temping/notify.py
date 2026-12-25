"""Sustained-heat desktop notifications via freedesktop notify-send."""
from __future__ import annotations

import logging
import shutil
import subprocess
from pathlib import Path
from typing import Callable

from .sensors import Reading


def send_desktop_notification(
    title: str,
    body: str,
    urgency: str = "normal",
) -> tuple[bool, str | None]:
    """Send a notification via notify-send without crashing if unavailable."""
    exe = shutil.which("notify-send")
    if not exe:
        return False, "notify-send not installed"
    icon_file = Path(__file__).resolve().parent.parent / "assets/temping.svg"
    icon = str(icon_file) if icon_file.exists() else "utilities-system-monitor"
    try:
        proc = subprocess.run(
            [exe, "--app-name=TemPing", f"--urgency={urgency}", f"--icon={icon}", title, body],
            capture_output=True,
            text=True,
            timeout=2.0,
        )
        if proc.returncode != 0:
            err = proc.stderr.strip() or f"exit {proc.returncode}"
            return False, err
        return True, None
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)


class SustainedHeatNotifier:
    """Fires one desktop notification per sustained-warning episode."""

    def __init__(
        self,
        sender: Callable[[str, str, str], tuple[bool, str | None]] = send_desktop_notification,
        log: logging.Logger | None = None,
    ) -> None:
        self.sender = sender
        self.log = log
        self.warn_since: dict[str, float] = {}
        self.notified: dict[str, bool] = {}
        self.last_notified_at: dict[str, float] = {}
        self.warned_unavailable: bool = False

    def evaluate(
        self,
        readings: list[Reading],
        config: dict,
        now: float,
        top_processes: list[str] | None = None,
    ) -> list[str]:
        if not config.get("notify_enabled", True):
            return []
        offset = float(config.get("warning_offset_c", 5.0))
        duration_req = float(config.get("warning_duration_seconds", 20.0))
        hysteresis = float(config.get("hysteresis_c", 2.0))
        cooldown = float(config.get("cooldown_seconds", 60.0))
        thresholds = {s["id"]: s.get("threshold_c") for s in config.get("sensors", [])}
        sent: list[str] = []

        for r in readings:
            if r.temp_c is None:
                continue
            limit = thresholds.get(r.sensor_id)
            if limit is None:
                continue
            warn_at = limit - offset
            if r.temp_c >= warn_at:
                start = self.warn_since.setdefault(r.sensor_id, now)
                elapsed = now - start
                already = self.notified.get(r.sensor_id, False)
                last_at = self.last_notified_at.get(r.sensor_id, float("-inf"))
                if elapsed >= duration_req and not already and (now - last_at) >= cooldown:
                    title = f"TemPing: {r.name} at {r.temp_c:.1f}°C"
                    lines = [f"Sustained >= {warn_at:.1f}°C for {round(elapsed)}s (spike limit {limit:.1f}°C)."]
                    if top_processes:
                        lines.append(f"Top CPU processes: {', '.join(top_processes)}")
                    body = "\n".join(lines)
                    ok, err = self.sender(title, body, "critical" if r.temp_c >= limit else "normal")
                    self.notified[r.sensor_id] = True
                    self.last_notified_at[r.sensor_id] = now
                    if ok:
                        sent.append(title)
                        if self.log:
                            self.log.info('[NOTIFY] sensor="%s" temp=%.1f duration_s=%d', r.name, r.temp_c, round(elapsed))
                    elif not self.warned_unavailable:
                        self.warned_unavailable = True
                        if self.log:
                            self.log.info('[NOTIFY_SKIP] reason="%s"', err or "unavailable")
            elif r.temp_c <= (warn_at - hysteresis):
                self.warn_since.pop(r.sensor_id, None)
                self.notified[r.sensor_id] = False
        return sent
