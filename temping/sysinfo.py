"""Lightweight system context helpers: CPU load/freq, hwmon fans, and warning-gated top processes."""
from __future__ import annotations

from pathlib import Path


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def read_cpu_times(proc_root: Path = Path("/proc")) -> tuple[int, int] | None:
    text = _read_text(proc_root / "stat")
    for line in text.splitlines():
        if line.startswith("cpu "):
            parts = line.split()[1:]
            if len(parts) < 4:
                return None
            vals = [int(x) for x in parts[:8]]
            idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
            return sum(vals), idle
    return None


def cpu_load_percent(prev: tuple[int, int] | None, curr: tuple[int, int] | None) -> float | None:
    if prev is None or curr is None:
        return None
    total_d = curr[0] - prev[0]
    idle_d = curr[1] - prev[1]
    if total_d <= 0 or idle_d < 0:
        return None
    return round(max(0.0, min(100.0, 100.0 * (total_d - idle_d) / total_d)), 1)


def read_cpu_freq_mhz(
    sys_root: Path = Path("/sys"),
    proc_root: Path = Path("/proc"),
) -> int | None:
    policies = sorted((sys_root / "devices/system/cpu/cpufreq").glob("policy*/scaling_cur_freq"))
    freqs: list[float] = []
    for p in policies:
        raw = _read_text(p)
        if raw:
            try:
                freqs.append(float(raw) / 1000.0)
            except ValueError:
                pass
    if freqs:
        return round(sum(freqs) / len(freqs))
    info = _read_text(proc_root / "cpuinfo")
    for line in info.splitlines():
        if line.startswith("cpu MHz"):
            try:
                freqs.append(float(line.split(":", 1)[1].strip()))
            except ValueError:
                pass
    return round(sum(freqs) / len(freqs)) if freqs else None


def _read_tccd_fans() -> list[str]:
    import json
    import re
    import shutil
    import subprocess

    busctl = shutil.which("busctl")
    if not busctl:
        return []
    try:
        proc = subprocess.run(
            [
                busctl,
                "call",
                "com.tuxedocomputers.tccd",
                "/com/tuxedocomputers/tccd",
                "com.tuxedocomputers.tccd",
                "GetFanDataJSON",
            ],
            capture_output=True,
            text=True,
            timeout=1.5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if proc.returncode != 0:
        return []
    match = re.match(r'^s\s+"(.*)"\s*$', proc.stdout.strip(), re.DOTALL)
    if not match:
        return []
    try:
        payload = json.loads(match.group(1).replace('\\"', '"').replace("\\\\", "\\"))
    except ValueError:
        return []
    fans: list[str] = []
    for name, info in payload.items():
        if not isinstance(info, dict):
            continue
        rpm = info.get("speedRPM", {}).get("data") if isinstance(info.get("speedRPM"), dict) else None
        pct = info.get("speed", {}).get("data") if isinstance(info.get("speed"), dict) else None
        if isinstance(rpm, (int, float)) and rpm >= 0:
            fans.append(f"tccd/{name}:{int(rpm)}rpm")
        elif isinstance(pct, (int, float)) and pct >= 0:
            fans.append(f"tccd/{name}:{int(pct)}%")
    return fans


def read_fans(sys_root: Path = Path("/sys"), include_tccd: bool = True) -> list[str]:
    base = sys_root / "class/hwmon"
    fans: list[str] = []
    if base.exists():
        for hw in sorted(base.glob("hwmon*")):
            driver = _read_text(hw / "name") or hw.name
            for fan_file in sorted(hw.glob("fan*_input")):
                raw = _read_text(fan_file)
                if not raw:
                    continue
                try:
                    rpm = int(float(raw))
                except ValueError:
                    continue
                if rpm < 0:
                    continue
                label = _read_text(fan_file.with_name(fan_file.name.replace("_input", "_label")))
                tag = label or fan_file.stem
                fans.append(f"{driver}/{tag}:{rpm}rpm")
        if not fans:
            for hw in sorted(base.glob("hwmon*")):
                driver = _read_text(hw / "name") or hw.name
                for pwm_file in sorted(hw.glob("pwm[0-9]*")):
                    if not pwm_file.name[3:].isdigit():
                        continue
                    raw = _read_text(pwm_file)
                    if not raw:
                        continue
                    try:
                        duty = int(float(raw))
                    except ValueError:
                        continue
                    if 0 <= duty <= 255:
                        fans.append(f"{driver}/{pwm_file.name}:{round(duty * 100 / 255)}%")
    if not fans and include_tccd:
        fans = _read_tccd_fans()
    return fans


def _read_proc_ticks(pid_dir: Path) -> tuple[str, int] | None:
    stat_text = _read_text(pid_dir / "stat")
    if not stat_text:
        return None
    rparen = stat_text.rfind(")")
    if rparen == -1:
        return None
    rest = stat_text[rparen + 2:].split()
    if len(rest) < 13:
        return None
    try:
        utime = int(rest[11])
        stime = int(rest[12])
    except ValueError:
        return None
    comm = _read_text(pid_dir / "comm")
    if not comm:
        lparen = stat_text.find("(")
        comm = stat_text[lparen + 1:rparen] if lparen != -1 else pid_dir.name
    return comm, utime + stime


class ProcessSampler:
    """Samples per-PID CPU usage only while armed (near/above warning threshold)."""

    def __init__(self, proc_root: Path = Path("/proc")) -> None:
        self.proc_root = proc_root
        self._prev_total: int | None = None
        self._prev_procs: dict[int, tuple[str, int]] = {}

    def disarm(self) -> None:
        self._prev_total = None
        self._prev_procs.clear()

    def sample(self, total_ticks: int | None, armed: bool = True, limit: int = 3) -> list[str]:
        if not armed or total_ticks is None:
            self.disarm()
            return []
        curr_procs: dict[int, tuple[str, int]] = {}
        for entry in self.proc_root.iterdir():
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            parsed = _read_proc_ticks(entry)
            if parsed is not None:
                curr_procs[pid] = parsed

        top: list[str] = []
        if self._prev_total is not None and total_ticks > self._prev_total:
            total_delta = total_ticks - self._prev_total
            by_name: dict[str, int] = {}
            for pid, (name, ticks) in curr_procs.items():
                prev = self._prev_procs.get(pid)
                if prev is None or ticks < prev[1]:
                    continue
                delta = ticks - prev[1]
                if delta > 0:
                    by_name[name] = by_name.get(name, 0) + delta
            ranked = sorted(by_name.items(), key=lambda kv: kv[1], reverse=True)[:limit]
            top = [f"{name}({round(100.0 * delta / total_delta, 1)}%)" for name, delta in ranked if delta > 0]

        self._prev_total = total_ticks
        self._prev_procs = curr_procs
        return top
