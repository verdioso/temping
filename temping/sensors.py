"""Hardware temperature sensor discovery and safe reading (hwmon + NVIDIA)."""
from __future__ import annotations

import csv
import math
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Reading:
    sensor_id: str
    name: str
    driver: str
    temp_c: float | None
    status: str = "ok"  # ok | sleeping | idle | unavailable
    gpu_util: float | None = None
    gpu_power_w: float | None = None


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return ""


def _read_temp(path: Path, scale: float = 1000.0) -> float | None:
    try:
        value = float(path.read_text(encoding="utf-8").strip()) / scale
        if math.isfinite(value) and -40.0 <= value <= 150.0:
            return round(value, 1)
    except (OSError, ValueError):
        pass
    return None


def _hwmon_device_key(hw: Path) -> str:
    device = hw / "device"
    if device.exists():
        try:
            return device.resolve().name
        except OSError:
            pass
    return hw.name


def _read_limit(temp_file: Path, suffix: str) -> float | None:
    path = temp_file.with_name(temp_file.name.replace("_input", suffix))
    val = _read_temp(path)
    if val is not None and 40.0 <= val <= 130.0:
        return val
    return None


def _clamp_threshold(value: float, low: float, high: float) -> float:
    return float(round(max(low, min(high, value))))


def _default_policy(
    driver: str,
    label: str,
    channel: str,
    temp_file: Path,
    has_dedicated_cpu: bool = False,
) -> tuple[bool, float | None]:
    d = driver.lower()
    lbl = label.lower()
    crit = _read_limit(temp_file, "_crit")
    tmax = _read_limit(temp_file, "_max")

    if d == "coretemp":
        ref = crit or tmax
        threshold = _clamp_threshold(ref - 10.0, 70.0, 95.0) if ref else 85.0
        if lbl == "package id 0":
            return True, threshold
        return False, min(95.0, threshold + 5.0)
    if d in ("k10temp", "zenpower"):
        ref = crit or tmax
        threshold = _clamp_threshold(ref - 10.0, 70.0, 95.0) if ref else 85.0
        if lbl in ("tctl", "tdie") or (not label and channel == "temp1_input"):
            return True, threshold
        return False, min(95.0, threshold + 5.0)
    if d == "amdgpu":
        ref = crit or tmax
        threshold = _clamp_threshold(ref - 15.0, 65.0, 95.0) if ref else 80.0
        return (channel == "temp1_input"), threshold
    if d == "nvme":
        ref = tmax or (crit - 5.0 if crit else None)
        threshold = _clamp_threshold(ref - 15.0, 55.0, 75.0) if ref else 65.0
        if lbl == "composite" or (not label and channel == "temp1_input"):
            return True, threshold
        return False, min(80.0, threshold + 5.0)
    if d == "spd5118":
        # JEDEC temp1_max (typically 55°C) is a refresh-rate boundary, not danger; use crit.
        threshold = _clamp_threshold(crit - 15.0, 55.0, 80.0) if crit else 65.0
        return True, threshold
    if d in ("iwlwifi_1", "iwlwifi"):
        ref = crit or tmax
        threshold = _clamp_threshold(ref - 15.0, 65.0, 95.0) if ref else 80.0
        return True, threshold
    if d == "acpitz":
        ref = crit or tmax
        threshold = _clamp_threshold(ref - 10.0, 70.0, 95.0) if ref else 85.0
        return (channel == "temp1_input" and not has_dedicated_cpu), threshold
    ref = crit or tmax
    threshold = _clamp_threshold(ref - 15.0, 55.0, 95.0) if ref else 75.0
    return False, threshold


def _friendly_name(driver: str, hw: Path, label: str, channel: str, dev_key: str) -> str:
    d = driver.lower()
    if d == "coretemp":
        return f"CPU · {label or channel}"
    if d in ("k10temp", "zenpower"):
        return f"CPU ({driver}) · {label or channel}"
    if d == "nvme":
        model = _read_text(hw / "device/model") or dev_key
        return f"NVMe ({model}) · {label or channel}"
    if d == "spd5118":
        return f"RAM ({dev_key})"
    if d == "amdgpu":
        return f"AMD GPU · {label or channel}"
    if d.startswith("iwlwifi"):
        return "Wi-Fi"
    if d == "acpitz":
        return f"ACPI · {label or channel}"
    return f"{driver} · {label or channel}"


def discover_hwmon(sys_root: Path = Path("/sys")) -> tuple[list[dict], dict[str, Path]]:
    """Return (sensor_configs, runtime_id_to_path_map)."""
    configs: list[dict] = []
    paths: dict[str, Path] = {}
    base = sys_root / "class/hwmon"
    if not base.exists():
        return configs, paths
    hw_dirs = sorted(base.glob("hwmon*"))
    drivers = {hw: (_read_text(hw / "name") or hw.name) for hw in hw_dirs}
    has_dedicated_cpu = any(d.lower() in ("coretemp", "k10temp", "zenpower") for d in drivers.values())
    for hw in hw_dirs:
        driver = drivers[hw]
        dev_key = _hwmon_device_key(hw)
        for temp_file in sorted(hw.glob("temp*_input")):
            if _read_temp(temp_file) is None:
                continue
            channel = temp_file.name
            label_file = temp_file.with_name(channel.replace("_input", "_label"))
            label = _read_text(label_file)
            sid = f"hwmon:{driver}:{dev_key}:{channel}"
            enabled, threshold = _default_policy(driver, label, channel, temp_file, has_dedicated_cpu)
            configs.append(
                {
                    "id": sid,
                    "name": _friendly_name(driver, hw, label, channel, dev_key),
                    "driver": driver,
                    "kind": "hwmon",
                    "enabled": enabled,
                    "threshold_c": threshold,
                }
            )
            paths[sid] = temp_file
    return configs, paths


def discover_pci_nvidia(sys_root: Path = Path("/sys")) -> list[tuple[str, str]]:
    """Return [(pci_slot, runtime_status)] for NVIDIA display controllers without waking them."""
    pci = sys_root / "bus/pci/devices"
    if not pci.exists():
        return []
    found: list[tuple[str, str]] = []
    for p in sorted(pci.glob("*")):
        if _read_text(p / "vendor").lower() == "0x10de" and _read_text(p / "class").lower().startswith("0x03"):
            status = _read_text(p / "power/runtime_status") or "unknown"
            found.append((p.name, status))
    return found


def _nvidia_sleeping(sys_root: Path = Path("/sys")) -> bool:
    devs = discover_pci_nvidia(sys_root)
    if not devs:
        return False
    return all(status in ("suspended", "suspending") for _, status in devs)


def _query_nvidia_target_temp(nvidia_smi: str) -> float | None:
    try:
        proc = subprocess.run(
            [nvidia_smi, "-q", "-d", "TEMPERATURE"],
            capture_output=True,
            text=True,
            timeout=2.0,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    match = re.search(r"GPU Target Temperature Specification\s*:\s*(\d+(?:\.\d+)?)\s*C", proc.stdout)
    if match:
        return float(match.group(1))
    return None


def _float_or_none(raw: str) -> float | None:
    try:
        val = float(raw.strip())
        return val if math.isfinite(val) else None
    except ValueError:
        return None


def query_nvidia(
    sys_root: Path = Path("/sys"),
    include_limits: bool = False,
) -> tuple[list[dict], dict[str, tuple[float, float | None, float | None]]]:
    """Query NVIDIA GPU temp, util%, power_w unless all NVIDIA GPUs are runtime-suspended."""
    nvidia_smi = shutil.which("nvidia-smi")
    if not nvidia_smi or _nvidia_sleeping(sys_root):
        return [], {}
    proc = None
    for query in (
        "uuid,name,temperature.gpu,utilization.gpu,power.draw",
        "uuid,name,temperature.gpu",
    ):
        try:
            candidate = subprocess.run(
                [nvidia_smi, f"--query-gpu={query}", "--format=csv,noheader,nounits"],
                capture_output=True,
                text=True,
                timeout=2.0,
            )
            if candidate.returncode == 0:
                proc = candidate
                break
        except (OSError, subprocess.TimeoutExpired):
            return [], {}
    if proc is None:
        return [], {}
    target_temp = _query_nvidia_target_temp(nvidia_smi) if include_limits else None
    default_threshold = _clamp_threshold(target_temp - 10.0, 65.0, 85.0) if target_temp else 75.0
    configs: list[dict] = []
    metrics: dict[str, tuple[float, float | None, float | None]] = {}
    for row in csv.reader(proc.stdout.splitlines(), skipinitialspace=True):
        if len(row) < 3:
            continue
        uuid, name, raw_temp = (part.strip() for part in row[:3])
        temp = _float_or_none(raw_temp)
        if temp is None:
            continue
        util = _float_or_none(row[3]) if len(row) > 3 else None
        power_w = _float_or_none(row[4]) if len(row) > 4 else None
        sid = f"nvidia:{uuid}"
        configs.append(
            {
                "id": sid,
                "name": f"GPU · {name}",
                "driver": "nvidia-smi",
                "kind": "nvidia",
                "enabled": True,
                "threshold_c": default_threshold,
            }
        )
        metrics[sid] = (round(temp, 1), util, power_w)
    return configs, metrics


def query_nvidia_details(sys_root: Path = Path("/sys")) -> dict[str, dict]:
    """Fetch throttle reasons and active GPU process names for awake NVIDIA GPUs."""
    nvidia_smi = shutil.which("nvidia-smi")
    if not nvidia_smi or _nvidia_sleeping(sys_root):
        return {}
    details: dict[str, dict] = {}
    reason_cols = [
        ("sw_power_cap", "clocks_event_reasons.sw_power_cap"),
        ("hw_slowdown", "clocks_event_reasons.hw_slowdown"),
        ("hw_thermal", "clocks_event_reasons.hw_thermal_slowdown"),
        ("sw_thermal", "clocks_event_reasons.sw_thermal_slowdown"),
        ("hw_power_brake", "clocks_event_reasons.hw_power_brake_slowdown"),
    ]
    query = "index,uuid,utilization.gpu,power.draw," + ",".join(col for _, col in reason_cols)
    idx_to_uuid: dict[str, str] = {}
    try:
        proc = subprocess.run(
            [nvidia_smi, f"--query-gpu={query}", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=2.0,
        )
        if proc.returncode == 0:
            for row in csv.reader(proc.stdout.splitlines(), skipinitialspace=True):
                if len(row) < 4:
                    continue
                idx, uuid = row[0].strip(), row[1].strip()
                sid = f"nvidia:{uuid}"
                idx_to_uuid[idx] = sid
                throttles = [
                    label
                    for (label, _), flag in zip(reason_cols, row[4:])
                    if flag.strip().lower() == "active"
                ]
                details[sid] = {
                    "util": _float_or_none(row[2]),
                    "power_w": _float_or_none(row[3]),
                    "throttles": throttles,
                    "procs": [],
                }
    except (OSError, subprocess.TimeoutExpired):
        return {}

    try:
        pmon = subprocess.run(
            [nvidia_smi, "pmon", "-c", "1"],
            capture_output=True,
            text=True,
            timeout=2.0,
        )
        if pmon.returncode == 0:
            for line in pmon.stdout.splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                parts = stripped.split()
                if len(parts) >= 10 and parts[1] != "-":
                    sid = idx_to_uuid.get(parts[0])
                    cmd = Path(parts[9]).name
                    if sid and cmd != "-" and cmd not in details[sid]["procs"]:
                        details[sid]["procs"].append(cmd)
    except (OSError, subprocess.TimeoutExpired):
        pass
    return details


def scan_sensors(existing_config: dict | None = None, sys_root: Path = Path("/sys")) -> list[dict]:
    """Discover all sensors, preserving enabled/threshold/name overrides from existing_config."""
    existing = {s["id"]: s for s in (existing_config or {}).get("sensors", []) if s.get("id")}
    hw_configs, _ = discover_hwmon(sys_root)
    nv_configs, _ = query_nvidia(sys_root, include_limits=True)
    if not nv_configs:
        has_existing_nv = any(sid.startswith("nvidia:") for sid in existing)
        if not has_existing_nv:
            for pci_slot, _ in discover_pci_nvidia(sys_root):
                nv_configs.append(
                    {
                        "id": f"nvidia:pci:{pci_slot}",
                        "name": f"GPU · NVIDIA ({pci_slot})",
                        "driver": "nvidia-smi",
                        "kind": "nvidia",
                        "pci_slot": pci_slot,
                        "enabled": True,
                        "threshold_c": 75.0,
                    }
                )

    merged: list[dict] = []
    seen = set()
    for item in hw_configs + nv_configs:
        sid = item["id"]
        seen.add(sid)
        if sid in existing:
            prev = existing[sid]
            item["enabled"] = bool(prev.get("enabled", item["enabled"]))
            item["threshold_c"] = prev.get("threshold_c", item["threshold_c"])
            if prev.get("name"):
                item["name"] = prev["name"]
        merged.append(item)
    for sid, prev in existing.items():
        if sid not in seen:
            merged.append(dict(prev))
    return merged


class SensorReader:
    """Resolves stable sensor IDs, skips sleeping GPUs, and backs off when NVIDIA is idle."""

    def __init__(self, sys_root: Path = Path("/sys")) -> None:
        self.sys_root = sys_root
        self._hwmon_paths: dict[str, Path] = {}
        self._nv_idle_until: float = 0.0
        self._nv_last: dict[str, Reading] = {}
        self.config_dirty: bool = False

    def refresh_paths(self) -> None:
        _, self._hwmon_paths = discover_hwmon(self.sys_root)

    def _reconcile_late_nvidia(self, sensors: list[dict], nv_configs: list[dict]) -> None:
        if not nv_configs:
            return
        known_ids = {s["id"] for s in sensors}
        placeholders = [s for s in sensors if s.get("id", "").startswith("nvidia:pci:")]
        for cfg in nv_configs:
            if cfg["id"] in known_ids:
                continue
            if placeholders:
                target = placeholders.pop(0)
                old_threshold = target.get("threshold_c")
                target["id"] = cfg["id"]
                target["name"] = cfg["name"]
                if old_threshold in (None, 75.0):
                    target["threshold_c"] = cfg["threshold_c"]
                target.pop("pci_slot", None)
            else:
                sensors.append(dict(cfg))
            self.config_dirty = True

    def read(
        self,
        sensors: list[dict],
        only_enabled: bool = True,
        now: float | None = None,
        force_nvidia: bool = False,
        idle_backoff_seconds: float = 30.0,
    ) -> list[Reading]:
        now = time.monotonic() if now is None else now
        targets = [s for s in sensors if (s.get("enabled", True) if only_enabled else True)]
        if not self._hwmon_paths:
            self.refresh_paths()

        pci_nvidia = discover_pci_nvidia(self.sys_root)
        nv_sleeping = bool(pci_nvidia) and all(st in ("suspended", "suspending") for _, st in pci_nvidia)
        has_nv_target = any(s.get("kind") == "nvidia" for s in targets)
        has_placeholder = any(s.get("id", "").startswith("nvidia:pci:") for s in sensors)
        need_late_scan = bool(pci_nvidia) and not nv_sleeping and (has_placeholder or not any(s.get("kind") == "nvidia" for s in sensors))

        nv_metrics: dict[str, tuple[float, float | None, float | None]] = {}
        nv_backed_off = False
        if (has_nv_target or need_late_scan) and not nv_sleeping:
            if not force_nvidia and not need_late_scan and now < self._nv_idle_until:
                nv_backed_off = True
            else:
                nv_configs, nv_metrics = query_nvidia(self.sys_root, include_limits=need_late_scan)
                if nv_configs:
                    self._reconcile_late_nvidia(sensors, nv_configs)
                # Back off polling if all awake GPUs are idle and cool so driver can enter D3cold.
                if idle_backoff_seconds > 0 and nv_metrics:
                    thresholds = {s["id"]: s.get("threshold_c") for s in sensors}
                    all_idle = all(
                        (util is not None and util <= 1.0)
                        and (thresholds.get(sid) is None or temp < float(thresholds[sid]) - 10.0)
                        for sid, (temp, util, _) in nv_metrics.items()
                    )
                    if all_idle:
                        self._nv_idle_until = now + idle_backoff_seconds
                    else:
                        self._nv_idle_until = 0.0
        elif nv_sleeping:
            self._nv_idle_until = 0.0

        results: list[Reading] = []
        refreshed = False
        for sensor in targets:
            sid = sensor["id"]
            name = sensor.get("name", sid)
            driver = sensor.get("driver", "")
            kind = sensor.get("kind", "hwmon")
            if kind == "nvidia":
                if nv_sleeping:
                    reading = Reading(sid, name, driver, None, "sleeping")
                    self._nv_last[sid] = reading
                    results.append(reading)
                elif nv_backed_off:
                    cached = self._nv_last.get(sid)
                    results.append(
                        Reading(sid, name, driver, cached.temp_c if cached else None, "idle")
                    )
                elif sid in nv_metrics:
                    temp, util, power_w = nv_metrics[sid]
                    reading = Reading(sid, name, driver, temp, "ok", util, power_w)
                    self._nv_last[sid] = reading
                    results.append(reading)
                else:
                    results.append(Reading(sid, name, driver, None, "unavailable"))
                continue

            path = self._hwmon_paths.get(sid)
            temp = _read_temp(path) if path else None
            if temp is None and not refreshed:
                self.refresh_paths()
                refreshed = True
                path = self._hwmon_paths.get(sid)
                temp = _read_temp(path) if path else None
            results.append(Reading(sid, name, driver, temp, "ok" if temp is not None else "unavailable"))
        return results
