import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from temping.sensors import SensorReader, discover_hwmon, scan_sensors


def _make_fake_sys(root: Path, nvidia_suspended: bool = False) -> None:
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
    (pci_nv / "runtime_status").write_text("suspended\n" if nvidia_suspended else "active\n")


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

    def test_sleeping_nvidia_is_not_woken_and_preserved_in_scan(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_fake_sys(root, nvidia_suspended=True)
            existing = {
                "sensors": [
                    {
                        "id": "nvidia:GPU-1234",
                        "name": "GPU · RTX 5070 Ti",
                        "driver": "nvidia-smi",
                        "kind": "nvidia",
                        "enabled": True,
                        "threshold_c": 75.0,
                    }
                ]
            }
            with patch("temping.sensors.subprocess.run") as mock_run:
                merged = scan_sensors(existing, sys_root=root)
                readings = SensorReader(sys_root=root).read(merged, only_enabled=True)
            mock_run.assert_not_called()
            nv = [r for r in readings if r.sensor_id == "nvidia:GPU-1234"][0]
            self.assertEqual(nv.status, "sleeping")
            self.assertIsNone(nv.temp_c)
