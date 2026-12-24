import tempfile
import unittest
from pathlib import Path
from temping.config import load_config, save_config


class ConfigTests(unittest.TestCase):
    def test_defaults_and_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "config.json"
            cfg = load_config(cfg_file)
            self.assertEqual(cfg["version"], 1)
            self.assertEqual(cfg["interval_minutes"], 5.0)
            cfg["sensors"] = [
                {
                    "id": "hwmon:coretemp:coretemp.0:temp1_input",
                    "name": "CPU · Package id 0",
                    "driver": "coretemp",
                    "kind": "hwmon",
                    "enabled": True,
                    "threshold_c": 85.0,
                }
            ]
            save_config(cfg, cfg_file)
            reloaded = load_config(cfg_file)
            self.assertEqual(reloaded["sensors"][0]["threshold_c"], 85.0)

    def test_rejects_invalid_interval(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "config.json"
            with self.assertRaises(ValueError):
                save_config({"version": 1, "interval_minutes": 0, "sensors": []}, cfg_file)
