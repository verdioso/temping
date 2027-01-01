"""Periodic and threshold-triggered temperature logger for TemPing."""
from __future__ import annotations

import logging
import os
import re
import time
from datetime import datetime
from logging.handlers import BaseRotatingHandler, RotatingFileHandler
from pathlib import Path
from typing import Callable

from .config import load_config, log_path, save_config
from .notify import SustainedHeatNotifier
from .sensors import Reading, SensorReader, query_nvidia_details, scan_sensors
from .sysinfo import ProcessSampler, cpu_load_percent, read_cpu_freq_mhz, read_cpu_times, read_fans


def _fsync_dir(directory: Path) -> None:
    try:
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


class SyncingRotatingFileHandler(RotatingFileHandler):
    """RotatingFileHandler that fsyncs the directory on new files and flushes/fsyncs on demand."""

    def _open(self):
        existed = Path(self.baseFilename).exists()
        stream = super()._open()
        if not existed:
            _fsync_dir(Path(self.baseFilename).parent)
        return stream

    def sync_now(self) -> None:
        self.acquire()
        try:
            if self.stream:
                self.stream.flush()
                try:
                    os.fsync(self.stream.fileno())
                except OSError:
                    pass
        finally:
            self.release()


_DATE_BACKUP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:-\d+)?$")


def _read_first_entry_dt(path: Path) -> datetime | None:
    """Return the timestamp of the first parseable entry in a TemPing log file."""
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for _ in range(100):
                line = handle.readline()
                if not line:
                    break
                parsed = parse_log_line(line)
                if not parsed:
                    continue
                try:
                    return datetime.strptime(parsed["timestamp"], "%Y-%m-%d %H:%M:%S")
                except ValueError:
                    continue
    except OSError:
        return None
    return None


class SyncingTimedRotatingFileHandler(BaseRotatingHandler):
    """Calendar-age + size-capped rotating handler that survives restarts/reboots."""

    def __init__(
        self,
        filename: str | os.PathLike,
        rotation_days: int = 7,
        max_bytes: int = 5 * 1024 * 1024,
        backup_count: int = 5,
        encoding: str = "utf-8",
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.rotation_days = max(0, int(rotation_days))
        self.max_bytes = max(0, int(max_bytes))
        self.backup_count = max(0, int(backup_count))
        self._now_fn = now_fn or datetime.now
        target = Path(filename)
        self._start_dt: datetime | None = _read_first_entry_dt(target) if target.exists() else None
        super().__init__(filename, mode="a", encoding=encoding, delay=False)
        if self._needs_rollover(pending_bytes=0):
            self.doRollover()

    def _open(self):
        existed = Path(self.baseFilename).exists()
        stream = super()._open()
        if not existed:
            _fsync_dir(Path(self.baseFilename).parent)
        return stream

    def sync_now(self) -> None:
        self.acquire()
        try:
            if self.stream:
                self.stream.flush()
                try:
                    os.fsync(self.stream.fileno())
                except OSError:
                    pass
        finally:
            self.release()

    def _needs_rollover(self, pending_bytes: int = 0) -> bool:
        path = Path(self.baseFilename)
        try:
            size = path.stat().st_size
        except OSError:
            return False
        if size == 0:
            return False
        if self.rotation_days > 0:
            if self._start_dt is None:
                self._start_dt = _read_first_entry_dt(path)
            if self._start_dt is not None:
                age_s = (self._now_fn() - self._start_dt).total_seconds()
                if age_s >= self.rotation_days * 86400:
                    return True
        if self.max_bytes > 0 and (size + pending_bytes) >= self.max_bytes:
            return True
        return False

    def shouldRollover(self, record: logging.LogRecord) -> int:
        if self.stream is None:
            self.stream = self._open()
        msg = f"{self.format(record)}\n"
        pending = len(msg.encode(self.encoding or "utf-8", errors="replace"))
        return 1 if self._needs_rollover(pending_bytes=pending) else 0

    def _prune_backups(self) -> None:
        base = Path(self.baseFilename)
        dated: list[tuple[tuple[str, int], Path]] = []
        for p in base.parent.glob(f"{base.name}.*"):
            suffix = p.name[len(base.name) + 1:]
            if not _DATE_BACKUP_RE.match(suffix):
                continue
            if len(suffix) == 10:
                key = (suffix, 1)
            else:
                date_part, seq = suffix.rsplit("-", 1)
                key = (date_part, int(seq))
            dated.append((key, p))
        dated.sort(key=lambda item: item[0])
        while len(dated) > self.backup_count:
            _, oldest = dated.pop(0)
            try:
                oldest.unlink()
            except OSError:
                pass

    def doRollover(self) -> None:
        if self.stream:
            self.stream.close()
            self.stream = None
        base = Path(self.baseFilename)
        if base.exists():
            date_str = (self._start_dt or self._now_fn()).strftime("%Y-%m-%d")
            dest = Path(f"{self.baseFilename}.{date_str}")
            idx = 2
            while dest.exists():
                dest = Path(f"{self.baseFilename}.{date_str}-{idx}")
                idx += 1
            os.replace(base, dest)
            self._prune_backups()
        self._start_dt = None
        if not self.delay:
            self.stream = self._open()
        _fsync_dir(base.parent)

    def emit(self, record: logging.LogRecord) -> None:
        super().emit(record)
        if self._start_dt is None:
            self._start_dt = datetime.fromtimestamp(record.created)


def build_file_logger(
    target_log: Path,
    max_bytes: int,
    backup_count: int,
    rotation_days: int = 7,
    now_fn: Callable[[], datetime] | None = None,
) -> logging.Logger:
    target_log.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(f"temping.file.{target_log}")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for h in list(logger.handlers):
        logger.removeHandler(h)
        h.close()
    if rotation_days > 0:
        handler: logging.FileHandler = SyncingTimedRotatingFileHandler(
            target_log,
            rotation_days=rotation_days,
            max_bytes=max_bytes,
            backup_count=backup_count,
            encoding="utf-8",
            now_fn=now_fn,
        )
    else:
        handler = SyncingRotatingFileHandler(
            target_log,
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
        )
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S"))
    logger.addHandler(handler)
    return logger


def _sync_logger(logger: logging.Logger) -> None:
    for h in logger.handlers:
        if isinstance(h, (SyncingRotatingFileHandler, SyncingTimedRotatingFileHandler)):
            h.sync_now()


def _escape_logfmt(value: object) -> str:
    text = str(value)
    if text == "" or any(ch.isspace() or ch in '"=\\' for ch in text):
        escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
        return f'"{escaped}"'
    return text


def format_logfmt(**fields: object) -> str:
    """Serialize non-None key=value fields in logfmt order."""
    parts = []
    for key, value in fields.items():
        if value is None or value == "":
            continue
        parts.append(f"{key}={_escape_logfmt(value)}")
    return " ".join(parts)


def _parse_logfmt(body: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    i = 0
    n = len(body)
    while i < n:
        while i < n and body[i].isspace():
            i += 1
        if i >= n:
            break
        eq = body.find("=", i)
        if eq == -1:
            break
        key = body[i:eq].strip()
        i = eq + 1
        if i < n and body[i] == '"':
            i += 1
            buf = []
            while i < n:
                ch = body[i]
                if ch == "\\" and i + 1 < n:
                    nxt = body[i + 1]
                    buf.append("\n" if nxt == "n" else nxt)
                    i += 2
                elif ch == '"':
                    i += 1
                    break
                else:
                    buf.append(ch)
                    i += 1
            fields[key] = "".join(buf)
        else:
            start = i
            while i < n and not body[i].isspace():
                i += 1
            fields[key] = body[start:i]
    return fields


def parse_log_line(line: str) -> dict | None:
    """Parse a TemPing log line into {timestamp, tag, fields, raw}."""
    stripped = line.strip()
    if len(stripped) < 22 or stripped[19] != " " or stripped[20] != "[":
        return None
    timestamp = stripped[:19]
    close_idx = stripped.find("]", 21)
    if close_idx == -1:
        return None
    tag = stripped[21:close_idx]
    body = stripped[close_idx + 1:].strip()
    fields = _parse_logfmt(body) if "=" in body else {}
    return {"timestamp": timestamp, "tag": tag, "fields": fields, "raw": body}


def format_readings(readings: list[Reading]) -> str:
    parts = []
    for r in readings:
        if r.temp_c is not None and r.status == "idle":
            parts.append(f"{r.name}={r.temp_c:.1f}C(idle)")
        elif r.temp_c is not None:
            parts.append(f"{r.name}={r.temp_c:.1f}C")
        elif r.status == "sleeping":
            parts.append(f"{r.name}=asleep")
        elif r.status == "idle":
            parts.append(f"{r.name}=idle")
        else:
            parts.append(f"{r.name}=n/a")
    return "; ".join(parts) if parts else "none"


def format_peaks(readings: list[Reading], ping_peaks: dict[str, float]) -> str | None:
    parts = []
    for r in readings:
        peak = ping_peaks.get(r.sensor_id)
        if peak is not None:
            parts.append(f"{r.name}={peak:.1f}C")
    return "; ".join(parts) if parts else None


class TempMonitorEngine:
    """Evaluates periodic heartbeat, spike/recovery context, notifications, and fsync policy."""

    def __init__(
        self,
        config: dict,
        file_logger: logging.Logger,
        sys_root: Path = Path("/sys"),
        proc_root: Path = Path("/proc"),
        notifier: SustainedHeatNotifier | None = None,
        nvidia_detail_fn: Callable[[Path], dict[str, dict]] = query_nvidia_details,
        spike_logger: logging.Logger | None = None,
    ) -> None:
        self.config = config
        self.log = file_logger
        self.spike_log = spike_logger
        self.sys_root = sys_root
        self.proc_root = proc_root
        self.notifier = notifier or SustainedHeatNotifier(log=file_logger)
        self.nvidia_detail_fn = nvidia_detail_fn
        self.proc_sampler = ProcessSampler(proc_root)
        self.prev_cpu_times: tuple[int, int] | None = None
        self.next_ping_at: float = 0.0
        self.in_spike: dict[str, bool] = {}
        self.last_spike_log: dict[str, float] = {}
        self.spike_started_at: dict[str, float] = {}
        self.spike_peak: dict[str, float] = {}
        self.recover_since: dict[str, float] = {}
        self.peaks: dict[str, float] = {}
        self.ping_peaks: dict[str, float] = {}
        self.last_near_limit: bool = False

    def log_scan(self, readings: list[Reading]) -> None:
        enabled = [s for s in self.config.get("sensors", []) if s.get("enabled")]
        payload = format_logfmt(
            sensors=len(self.config.get("sensors", [])),
            enabled=len(enabled),
            interval=f"{self.config['interval_minutes']:.1f}m",
            poll=f"{self.config['poll_seconds']:.1f}s",
            readings=format_readings(readings),
        )
        self.log.info("[SCAN] %s", payload)
        _sync_logger(self.log)

    def recommended_poll_seconds(self) -> float:
        if self.last_near_limit:
            return float(self.config.get("fast_poll_seconds", 1.0))
        return float(self.config.get("poll_seconds", 5.0))

    def step(self, readings: list[Reading], now: float | None = None) -> list[str]:
        now = time.monotonic() if now is None else now
        events: list[str] = []
        thresholds = {s["id"]: s.get("threshold_c") for s in self.config.get("sensors", [])}
        hysteresis = float(self.config.get("hysteresis_c", 2.0))
        recovery_hold = float(self.config.get("recovery_hold_seconds", 10.0))
        cooldown = float(self.config.get("cooldown_seconds", 60.0))
        interval_s = float(self.config.get("interval_minutes", 5.0)) * 60.0
        warn_offset = float(self.config.get("warning_offset_c", 5.0))
        near_margin = float(self.config.get("near_limit_margin_c", 5.0))

        armed_for_procs = False
        near_limit = False
        for r in readings:
            if r.temp_c is None:
                continue
            prev_peak = self.peaks.get(r.sensor_id)
            if prev_peak is None or r.temp_c > prev_peak:
                self.peaks[r.sensor_id] = r.temp_c
            prev_ping_peak = self.ping_peaks.get(r.sensor_id)
            if prev_ping_peak is None or r.temp_c > prev_ping_peak:
                self.ping_peaks[r.sensor_id] = r.temp_c
            if self.in_spike.get(r.sensor_id):
                sp = self.spike_peak.get(r.sensor_id)
                if sp is None or r.temp_c > sp:
                    self.spike_peak[r.sensor_id] = r.temp_c

            limit = thresholds.get(r.sensor_id)
            if limit is not None:
                if r.temp_c >= (limit - warn_offset):
                    armed_for_procs = True
                if r.temp_c >= (limit - near_margin):
                    near_limit = True
        self.last_near_limit = near_limit

        cpu_times = read_cpu_times(self.proc_root)
        cpu_load = cpu_load_percent(self.prev_cpu_times, cpu_times)
        self.prev_cpu_times = cpu_times
        top_procs = self.proc_sampler.sample(cpu_times[0] if cpu_times else None, armed=armed_for_procs)

        cpu_mhz: int | None = None
        fans_fetched = False
        fans_text: str | None = None
        nv_details: dict[str, dict] | None = None
        need_fsync = False

        def _get_fans() -> str | None:
            nonlocal fans_fetched, fans_text
            if not fans_fetched:
                fans = read_fans(self.sys_root)
                fans_text = ",".join(fans) if fans else None
                fans_fetched = True
            return fans_text

        for r in readings:
            if r.temp_c is None:
                continue
            limit = thresholds.get(r.sensor_id)
            if limit is None:
                continue

            spiking = self.in_spike.get(r.sensor_id, False)
            if r.temp_c >= limit:
                self.recover_since.pop(r.sensor_id, None)
                if not spiking:
                    self.spike_started_at[r.sensor_id] = now
                    self.spike_peak[r.sensor_id] = r.temp_c
                last_at = self.last_spike_log.get(r.sensor_id, float("-inf"))
                if not spiking or (now - last_at) >= cooldown:
                    if not top_procs:
                        # Sudden jump straight into spike before warning baseline existed:
                        # take a short 0.25s delta sample so procs is always captured.
                        time.sleep(0.25)
                        cpu_times_2 = read_cpu_times(self.proc_root)
                        if cpu_times_2 is not None:
                            if cpu_load is None:
                                cpu_load = cpu_load_percent(cpu_times, cpu_times_2)
                            self.prev_cpu_times = cpu_times_2
                            top_procs = self.proc_sampler.sample(cpu_times_2[0], armed=True)
                    if cpu_mhz is None:
                        cpu_mhz = read_cpu_freq_mhz(self.sys_root, self.proc_root)
                    nv_fields: dict[str, object] = {}
                    if r.sensor_id.startswith("nvidia:") and r.status == "ok":
                        if nv_details is None:
                            nv_details = self.nvidia_detail_fn(self.sys_root)
                        det = nv_details.get(r.sensor_id, {})
                        util = det.get("util", r.gpu_util)
                        pw = det.get("power_w", r.gpu_power_w)
                        throttles = det.get("throttles") or []
                        gprocs = det.get("procs") or []
                        nv_fields = {
                            "gpu_util": f"{util:.0f}%" if util is not None else None,
                            "gpu_w": f"{pw:.1f}" if pw is not None else None,
                            "gpu_throttle": ",".join(throttles) if throttles else None,
                            "gpu_procs": ",".join(gprocs[:3]) if gprocs else None,
                        }
                    msg = "[SPIKE] " + format_logfmt(
                        sensor=r.name,
                        id=r.sensor_id,
                        temp=f"{r.temp_c:.1f}",
                        threshold=f"{limit:.1f}",
                        cpu_load=f"{cpu_load:.1f}%" if cpu_load is not None else None,
                        cpu_mhz=cpu_mhz,
                        fans=_get_fans(),
                        procs=",".join(top_procs) if top_procs else None,
                        **nv_fields,
                    )
                    self.log.info("%s", msg)
                    if self.spike_log is not None:
                        self.spike_log.info("%s", msg)
                    events.append(msg)
                    self.in_spike[r.sensor_id] = True
                    self.last_spike_log[r.sensor_id] = now
                    need_fsync = True
            elif spiking and r.temp_c <= (limit - hysteresis):
                rec_start = self.recover_since.setdefault(r.sensor_id, now)
                if (now - rec_start) >= recovery_hold:
                    started = self.spike_started_at.pop(r.sensor_id, rec_start)
                    peak = self.spike_peak.pop(r.sensor_id, r.temp_c)
                    self.recover_since.pop(r.sensor_id, None)
                    duration_s = max(0.0, rec_start - started)
                    msg = "[RECOVER] " + format_logfmt(
                        sensor=r.name,
                        id=r.sensor_id,
                        temp=f"{r.temp_c:.1f}",
                        below=f"{limit - hysteresis:.1f}",
                        duration_s=f"{duration_s:.0f}",
                        peak=f"{peak:.1f}",
                        fans=_get_fans(),
                    )
                    self.log.info("%s", msg)
                    if self.spike_log is not None:
                        self.spike_log.info("%s", msg)
                    events.append(msg)
                    self.in_spike[r.sensor_id] = False
                    need_fsync = True
            elif spiking:
                self.recover_since.pop(r.sensor_id, None)

        self.notifier.evaluate(readings, self.config, now=now, top_processes=top_procs)

        if now >= self.next_ping_at:
            msg = "[PING] " + format_logfmt(
                readings=format_readings(readings),
                peaks=format_peaks(readings, self.ping_peaks),
                fans=_get_fans(),
            )
            self.log.info("%s", msg)
            events.append(msg)
            self.ping_peaks.clear()
            self.next_ping_at = now + interval_s

        if need_fsync:
            _sync_logger(self.log)
            if self.spike_log is not None:
                _sync_logger(self.spike_log)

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
    proc_root: Path = Path("/proc"),
    stop_check: Callable[[], bool] | None = None,
) -> int:
    import signal
    from .config import config_path as default_config_path

    resolved_cfg = cfg_path or default_config_path()
    cfg = ensure_initialized(resolved_cfg, sys_root=sys_root)
    last_mtime = resolved_cfg.stat().st_mtime_ns if resolved_cfg.exists() else 0
    reader = SensorReader(sys_root=sys_root)
    main_log = target_log or log_path()
    rotation_days = int(cfg.get("log_rotation_days", 7))
    file_logger = build_file_logger(
        main_log,
        max_bytes=cfg["max_log_bytes"],
        backup_count=cfg["backup_count"],
        rotation_days=rotation_days,
    )
    spike_logger = build_file_logger(
        main_log.parent / "spikes.log",
        max_bytes=cfg["max_log_bytes"],
        backup_count=cfg["backup_count"],
        rotation_days=rotation_days,
    )
    engine = TempMonitorEngine(
        cfg,
        file_logger,
        sys_root=sys_root,
        proc_root=proc_root,
        spike_logger=spike_logger,
    )
    initial = reader.read(cfg["sensors"], only_enabled=True, force_nvidia=True)
    if reader.config_dirty:
        save_config(cfg, resolved_cfg)
        reader.config_dirty = False
        last_mtime = resolved_cfg.stat().st_mtime_ns if resolved_cfg.exists() else last_mtime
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
                file_logger.info("[CONFIG] reloaded=true")
        except (OSError, ValueError):
            pass
        readings = reader.read(
            cfg["sensors"],
            only_enabled=True,
            idle_backoff_seconds=float(cfg.get("nvidia_idle_backoff_seconds", 30.0)),
        )
        if reader.config_dirty:
            save_config(cfg, resolved_cfg)
            reader.config_dirty = False
            last_mtime = resolved_cfg.stat().st_mtime_ns if resolved_cfg.exists() else last_mtime
            file_logger.info("[GPU] detected=late_wake")
        engine.step(readings)
        time.sleep(engine.recommended_poll_seconds())
    return 0
