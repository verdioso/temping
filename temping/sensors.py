"""Hardware temperature sensor discovery and safe reading (hwmon + NVIDIA)."""
from __future__ import annotations

import csv
import math
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Reading:
    sensor_id: str
    name: str
    driver: str
    temp_c: float | None
    status: str = "ok"  # ok | sleeping | unavailable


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


def _nvidia_sleeping(sys_root: Path = Path("/sys")) -> bool:
    pci = sys_root / "bus/pci/devices"
    if not pci.exists():
        return False
    nvidia_devs = [
        p
        for p in pci.glob("*")
        if _read_text(p / "vendor").lower() == "0x10de"
        and _read_text(p / "class").lower().startswith("0x03")
    ]
    if not nvidia_devs:
        return False
    return all(
        _read_text(p / "power/runtime_status") in ("suspended", "suspending")
        for p in nvidia_devs
    )


def _query_nvidia_target_temp(nvidia_smi: str) -> float | None:
    import re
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


def query_nvidia(sys_root: Path = Path("/sys"), include_limits: bool = False) -> tuple[list[dict], dict[str, float]]:
    """Query NVIDIA GPU temperatures unless all NVIDIA GPUs are runtime-suspended."""
    nvidia_smi = shutil.which("nvidia-smi")
    if not nvidia_smi or _nvidia_sleeping(sys_root):
        return [], {}
    try:
        proc = subprocess.run(
            [nvidia_smi, "--query-gpu=uuid,name,temperature.gpu", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=2.0,
        )
    except (OSError, subprocess.TimeoutExpired):
        return [], {}
    if proc.returncode != 0:
        return [], {}
    target_temp = _query_nvidia_target_temp(nvidia_smi) if include_limits else None
    default_threshold = _clamp_threshold(target_temp - 10.0, 65.0, 85.0) if target_temp else 75.0
    configs: list[dict] = []
    temps: dict[str, float] = {}
    for row in csv.reader(proc.stdout.splitlines(), skipinitialspace=True):
        if len(row) != 3:
            continue
        uuid, name, raw_temp = (part.strip() for part in row)
        try:
            temp = float(raw_temp)
        except ValueError:
            continue
        if not math.isfinite(temp):
            continue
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
        temps[sid] = round(temp, 1)
    return configs, temps


def scan_sensors(existing_config: dict | None = None, sys_root: Path = Path("/sys")) -> list[dict]:
    """Discover all sensors, preserving enabled/threshold/name overrides from existing_config."""
    existing = {s["id"]: s for s in (existing_config or {}).get("sensors", []) if s.get("id")}
    hw_configs, _ = discover_hwmon(sys_root)
    nv_configs, _ = query_nvidia(sys_root, include_limits=True)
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
    # Retain previously configured sensors (e.g. an asleep NVIDIA GPU) across rescans.
    for sid, prev in existing.items():
        if sid not in seen:
            merged.append(dict(prev))
    return merged


class SensorReader:
    """Resolves stable sensor IDs to live sysfs paths and reads temperatures safely."""

    def __init__(self, sys_root: Path = Path("/sys")) -> None:
        self.sys_root = sys_root
        self._hwmon_paths: dict[str, Path] = {}

    def refresh_paths(self) -> None:
        _, self._hwmon_paths = discover_hwmon(self.sys_root)

    def read(self, sensors: list[dict], only_enabled: bool = True) -> list[Reading]:
        targets = [s for s in sensors if (s.get("enabled", True) if only_enabled else True)]
        if not self._hwmon_paths:
            self.refresh_paths()

        has_nvidia = any(s.get("kind") == "nvidia" for s in targets)
        nv_sleeping = _nvidia_sleeping(self.sys_root) if has_nvidia else False
        nv_temps: dict[str, float] = {}
        if has_nvidia and not nv_sleeping:
            _, nv_temps = query_nvidia(self.sys_root)

        results: list[Reading] = []
        refreshed = False
        for sensor in targets:
            sid = sensor["id"]
            name = sensor.get("name", sid)
            driver = sensor.get("driver", "")
            kind = sensor.get("kind", "hwmon")
            if kind == "nvidia":
                if nv_sleeping:
                    results.append(Reading(sid, name, driver, None, "sleeping"))
                elif sid in nv_temps:
                    results.append(Reading(sid, name, driver, nv_temps[sid], "ok"))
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
