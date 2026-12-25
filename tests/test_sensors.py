import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from temping.sensors import SensorReader, discover_hwmon, query_nvidia_details, scan_sensors


def _make_fake_sys(root: Path, nvidia_suspended: bool = False) -> Path:
    hw10 = root / "class/hwmon/hwmon10"
    (hw10 / "device").mkdir(parents=True)
    (hw10 / "name").write_text("coretemp\n")
    (hw10 / "temp1_input").write_text("62500\n")
    (hw10 / "temp1_label").write_text("Package id 0\n")
    (hw10 / "temp1_crit").write_text("100000\n")
    (hw10 / "temp2_input").write_text("59000\n")
    (hw10 / "temp2_label").write_text("Core 0\n")
    (hw10 / "temp2_crit").write_text("100000\n")

    hw3 = root / "class/hwmon/hwmon3"
    (hw3 / "device").mkdir(parents=True)
    (hw3 / "name").write_text("nvme\n")
    (hw3 / "device/model").write_text("Samsung SSD 990 PRO\n")
    (hw3 / "temp1_input").write_text("41200\n")
    (hw3 / "temp1_label").write_text("Composite\n")
    (hw3 / "temp1_max").write_text("81850\n")

    hw8 = root / "class/hwmon/hwmon8"
    (hw8 / "device").mkdir(parents=True)
    (hw8 / "name").write_text("spd5118\n")
    (hw8 / "temp1_input").write_text("52000\n")
    (hw8 / "temp1_max").write_text("55000\n")
    (hw8 / "temp1_crit").write_text("85000\n")

    hw1 = root / "class/hwmon/hwmon1"
    (hw1 / "device").mkdir(parents=True)
    (hw1 / "name").write_text("acpitz\n")
    (hw1 / "temp1_input").write_text("60000\n")

    pci_nv = root / "bus/pci/devices/0000:01:00.0/power"
    pci_nv.mkdir(parents=True)
    (pci_nv.parent / "vendor").write_text("0x10de\n")
    (pci_nv.parent / "class").write_text("0x030000\n")
    status_file = pci_nv / "runtime_status"
    status_file.write_text("suspended\n" if nvidia_suspended else "active\n")
    return status_file


class SensorTests(unittest.TestCase):
    def test_hwmon_discovery_and_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_fake_sys(root, nvidia_suspended=True)
            configs, paths = discover_hwmon(root)
            by_id = {c["id"]: c for c in configs}
            self.assertEqual(len(paths), 5)
            pkg = [c for c in configs if "Package id 0" in c["name"]][0]
            core = [c for c in configs if "Core 0" in c["name"]][0]
            nvme = [c for c in configs if "Composite" in c["name"]][0]
            ram = [c for c in configs if c["driver"] == "spd5118"][0]
            acpi = [c for c in configs if c["driver"] == "acpitz"][0]
            self.assertTrue(pkg["enabled"])
            self.assertEqual(pkg["threshold_c"], 90.0)
            self.assertFalse(core["enabled"])
            self.assertTrue(nvme["enabled"])
            self.assertEqual(nvme["threshold_c"], 67.0)
            self.assertTrue(ram["enabled"])
            self.assertEqual(ram["threshold_c"], 70.0)
            self.assertFalse(acpi["enabled"])
            self.assertIn(pkg["id"], by_id)

    def test_sleeping_nvidia_is_not_woken_and_late_wake_upgrades_placeholder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            status_file = _make_fake_sys(root, nvidia_suspended=True)
            with patch("temping.sensors.subprocess.run") as mock_run:
                sensors = scan_sensors(None, sys_root=root)
            mock_run.assert_not_called()
            nv_cfg = [s for s in sensors if s["kind"] == "nvidia"][0]
            self.assertEqual(nv_cfg["id"], "nvidia:pci:0000:01:00.0")

            reader = SensorReader(sys_root=root)
            with patch("temping.sensors.subprocess.run") as mock_run:
                r1 = reader.read(sensors, only_enabled=True, now=0.0)
            mock_run.assert_not_called()
            nv1 = [r for r in r1 if r.sensor_id.startswith("nvidia:")][0]
            self.assertEqual(nv1.status, "sleeping")

            # GPU wakes up later -> placeholder upgrades to real UUID and reads temperature
            status_file.write_text("active\n")
            fake_query = SimpleNamespace(
                returncode=0,
                stdout="GPU-ABC, NVIDIA GeForce RTX 5070 Ti, 42.0, 0, 10.5\n",
            )
            fake_limits = SimpleNamespace(
                returncode=0,
                stdout="GPU Target Temperature Specification : 87 C\n",
            )
            with (
                patch("temping.sensors.shutil.which", return_value="/usr/bin/nvidia-smi"),
                patch("temping.sensors.subprocess.run", side_effect=[fake_query, fake_limits]),
            ):
                r2 = reader.read(sensors, only_enabled=True, now=5.0, idle_backoff_seconds=30.0)
            self.assertTrue(reader.config_dirty)
            upgraded = [s for s in sensors if s["kind"] == "nvidia"][0]
            self.assertEqual(upgraded["id"], "nvidia:GPU-ABC")
            self.assertEqual(upgraded["threshold_c"], 77.0)
            nv2 = [r for r in r2 if r.sensor_id == "nvidia:GPU-ABC"][0]
            self.assertEqual(nv2.temp_c, 42.0)

            # Because util was 0% and temp < threshold - 10, next poll at now=10 backs off without calling nvidia-smi
            with patch("temping.sensors.subprocess.run") as mock_run:
                r3 = reader.read(sensors, only_enabled=True, now=10.0, idle_backoff_seconds=30.0)
            mock_run.assert_not_called()
            nv3 = [r for r in r3 if r.sensor_id == "nvidia:GPU-ABC"][0]
            self.assertEqual(nv3.status, "idle")
            self.assertEqual(nv3.temp_c, 42.0)

    def test_nvidia_details_and_missing_nvidia_smi(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_fake_sys(root, nvidia_suspended=False)
            with patch("temping.sensors.shutil.which", return_value=None):
                self.assertEqual(query_nvidia_details(root), {})
            q = SimpleNamespace(
                returncode=0,
                stdout="0, GPU-ABC, 98, 115.2, Not Active, Not Active, Active, Not Active, Not Active\n",
            )
            pmon = SimpleNamespace(
                returncode=0,
                stdout="# gpu pid type sm mem enc dec jpg ofa command\n0 1234 C 95 40 - - - - /usr/bin/llama-server\n",
            )
            with (
                patch("temping.sensors.shutil.which", return_value="/usr/bin/nvidia-smi"),
                patch("temping.sensors.subprocess.run", side_effect=[q, pmon]),
            ):
                details = query_nvidia_details(root)
            self.assertEqual(details["nvidia:GPU-ABC"]["throttles"], ["hw_thermal"])
            self.assertEqual(details["nvidia:GPU-ABC"]["procs"], ["llama-server"])
