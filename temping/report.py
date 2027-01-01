"""24-hour (or custom window) report generator from TemPing log files."""
from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

from .config import log_path
from .logger import parse_log_line

_LEGACY_READING_RE = re.compile(r"([^:|]+):\s*(-?\d+(?:\.\d+)?)°C")
_LEGACY_SPIKE_RE = re.compile(r"^(.+?):\s*(-?\d+(?:\.\d+)?)°C\s*\(threshold")
_PROC_NAME_RE = re.compile(r"^([^(]+)")


_DATE_SUFFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:-\d+)?$")


def collect_log_files(base_log: Path) -> list[Path]:
    """Return rotated logs ordered oldest -> newest (supports numeric and YYYY-MM-DD[-N] backups)."""
    if not base_log.parent.exists():
        return []
    numeric_backups: list[tuple[int, Path]] = []
    dated_backups: list[tuple[tuple[str, int], Path]] = []
    for p in base_log.parent.glob(f"{base_log.name}.*"):
        suffix = p.name[len(base_log.name) + 1:]
        if suffix.isdigit():
            numeric_backups.append((int(suffix), p))
        elif _DATE_SUFFIX_RE.match(suffix):
            if len(suffix) == 10:
                key = (suffix, 1)
            else:
                date_part, seq = suffix.rsplit("-", 1)
                key = (date_part, int(seq))
            dated_backups.append((key, p))
    files = [p for _, p in sorted(numeric_backups, reverse=True)]
    files.extend(p for _, p in sorted(dated_backups, key=lambda item: item[0]))
    if base_log.exists():
        files.append(base_log)
    return files


def _parse_kv_readings(text: str, peaks: dict[str, float]) -> None:
    for part in text.split(";"):
        chunk = part.strip()
        if "=" not in chunk:
            continue
        name, val = chunk.rsplit("=", 1)
        name = name.strip()
        val = val.strip()
        if val.endswith("C(idle)"):
            val = val[:-7]
        elif val.endswith("C"):
            val = val[:-1]
        else:
            continue
        try:
            temp = float(val)
        except ValueError:
            continue
        prev = peaks.get(name)
        if prev is None or temp > prev:
            peaks[name] = temp


def build_report(
    base_log: Path | None = None,
    hours: float = 24.0,
    now: datetime | None = None,
) -> dict:
    target = base_log or log_path()
    now_dt = now or datetime.now()
    cutoff = now_dt - timedelta(hours=hours)

    peaks: dict[str, float] = {}
    spikes: Counter[str] = Counter()
    interrupted: Counter[str] = Counter()
    spike_seconds: dict[str, float] = {}
    open_spikes: dict[str, datetime] = {}
    proc_counts: Counter[str] = Counter()
    lines_in_window = 0
    last_ts: datetime | None = None

    def _close_interrupted(close_at: datetime) -> None:
        for sensor, started in list(open_spikes.items()):
            spike_seconds[sensor] = spike_seconds.get(sensor, 0.0) + max(0.0, (close_at - started).total_seconds())
            interrupted[sensor] += 1
        open_spikes.clear()

    for fpath in collect_log_files(target):
        try:
            raw_lines = fpath.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in raw_lines:
            parsed = parse_log_line(line)
            if not parsed:
                continue
            try:
                ts = datetime.strptime(parsed["timestamp"], "%Y-%m-%d %H:%M:%S")
            except ValueError:
                continue
            if ts < cutoff or ts > now_dt + timedelta(minutes=1):
                continue
            lines_in_window += 1
            tag = parsed["tag"]
            fields = parsed["fields"]

            if tag == "SCAN" and open_spikes:
                _close_interrupted(last_ts or ts)

            if tag in ("PING", "SCAN"):
                if fields.get("peaks"):
                    _parse_kv_readings(fields["peaks"], peaks)
                if fields.get("readings"):
                    _parse_kv_readings(fields["readings"], peaks)
                elif parsed["raw"]:
                    for name, temp_str in _LEGACY_READING_RE.findall(parsed["raw"]):
                        t = float(temp_str)
                        clean = name.split("|")[-1].strip()
                        if clean not in peaks or t > peaks[clean]:
                            peaks[clean] = t

            elif tag == "SPIKE":
                sensor = fields.get("sensor")
                temp_str = fields.get("temp")
                if not sensor and parsed["raw"]:
                    m = _LEGACY_SPIKE_RE.match(parsed["raw"])
                    if m:
                        sensor, temp_str = m.group(1).strip(), m.group(2)
                if sensor:
                    if sensor not in open_spikes:
                        spikes[sensor] += 1
                        open_spikes[sensor] = ts
                    if temp_str:
                        try:
                            t = float(temp_str)
                            if sensor not in peaks or t > peaks[sensor]:
                                peaks[sensor] = t
                        except ValueError:
                            pass
                for pfield in ("procs", "gpu_procs"):
                    raw_procs = fields.get(pfield, "")
                    for item in raw_procs.split(","):
                        item = item.strip()
                        if not item:
                            continue
                        m = _PROC_NAME_RE.match(item)
                        if m:
                            proc_counts[m.group(1).strip()] += 1

            elif tag == "RECOVER":
                sensor = fields.get("sensor")
                if not sensor and parsed["raw"]:
                    m = _LEGACY_SPIKE_RE.match(parsed["raw"].replace("(below", "(threshold"))
                    if m:
                        sensor = m.group(1).strip()
                if sensor:
                    dur_s = None
                    if fields.get("duration_s"):
                        try:
                            dur_s = float(fields["duration_s"])
                        except ValueError:
                            dur_s = None
                    started = open_spikes.pop(sensor, None)
                    if dur_s is None and started is not None:
                        dur_s = max(0.0, (ts - started).total_seconds())
                    if dur_s is not None:
                        spike_seconds[sensor] = spike_seconds.get(sensor, 0.0) + dur_s
                    if fields.get("peak"):
                        try:
                            pk = float(fields["peak"])
                            if sensor not in peaks or pk > peaks[sensor]:
                                peaks[sensor] = pk
                        except ValueError:
                            pass

            last_ts = ts

    for sensor, started in open_spikes.items():
        spike_seconds[sensor] = spike_seconds.get(sensor, 0.0) + max(0.0, (now_dt - started).total_seconds())

    sensors_out = []
    for name in sorted(set(peaks) | set(spikes) | set(spike_seconds)):
        sensors_out.append(
            {
                "sensor": name,
                "peak_c": peaks.get(name),
                "spikes": spikes.get(name, 0),
                "interrupted": interrupted.get(name, 0),
                "time_above_threshold_s": round(spike_seconds.get(name, 0.0), 1),
            }
        )

    return {
        "hours": hours,
        "log_path": str(target),
        "events": lines_in_window,
        "sensors": sensors_out,
        "top_spike_processes": [{"process": p, "count": c} for p, c in proc_counts.most_common(5)],
    }


def format_report(report: dict) -> str:
    if report["events"] == 0:
        return f"No TemPing events found in the last {report['hours']:.0f}h ({report['log_path']})."
    lines = [f"TemPing Report (last {report['hours']:.0f}h, {report['events']} log entries):"]
    lines.append(f"  {'Sensor':<44} {'Peak':>7} {'Spikes':>7} {'Above Limit':>14}")
    lines.append("  " + "-" * 76)
    any_interrupted = False
    for row in report["sensors"]:
        peak = f"{row['peak_c']:.1f}°C" if row["peak_c"] is not None else "—"
        secs = row["time_above_threshold_s"]
        dur = f"{int(secs // 60)}m {int(secs % 60)}s" if secs >= 60 else f"{secs:.0f}s"
        if row.get("interrupted", 0) > 0:
            dur += "*"
            any_interrupted = True
        lines.append(f"  {row['sensor']:<44} {peak:>7} {row['spikes']:>7} {dur:>14}")
    if any_interrupted:
        lines.append("  * Includes spike(s) interrupted by daemon restart/shutdown (closed at last log entry).")
    if report["top_spike_processes"]:
        procs = ", ".join(f"{p['process']} ({p['count']}x)" for p in report["top_spike_processes"])
        lines.append(f"\n  Most frequent processes during spikes: {procs}")
    return "\n".join(lines)
