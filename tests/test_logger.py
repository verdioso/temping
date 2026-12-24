import tempfile
import unittest
from pathlib import Path
from temping.config import DEFAULT_CONFIG
from temping.logger import TempMonitorEngine, build_file_logger
from temping.sensors import Reading


class LoggerTests(unittest.TestCase):
    def _engine(self, tmp: Path):
        cfg = {
            **DEFAULT_CONFIG,
            "interval_minutes": 5.0,
            "poll_seconds": 5.0,
            "cooldown_seconds": 60.0,
            "hysteresis_c": 2.0,
            "sensors": [
                {
                    "id": "cpu",
                    "name": "CPU",
                    "driver": "coretemp",
                    "kind": "hwmon",
                    "enabled": True,
                    "threshold_c": 80.0,
                }
            ],
        }
        log_file = tmp / "temping.log"
        logger = build_file_logger(log_file, max_bytes=65536, backup_count=2)
        return TempMonitorEngine(cfg, logger), log_file

    def test_periodic_ping_and_spike_hysteresis_cooldown(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine, log_file = self._engine(Path(tmp))
            # t=0: normal reading -> initial ping only
            ev0 = engine.step([Reading("cpu", "CPU", "coretemp", 65.0)], now=0.0)
            self.assertEqual(len(ev0), 1)
            self.assertTrue(ev0[0].startswith("[PING]"))

            # t=10: spike >= 80 -> SPIKE event immediately
            ev1 = engine.step([Reading("cpu", "CPU", "coretemp", 82.0)], now=10.0)
            self.assertEqual(len(ev1), 1)
            self.assertIn("[SPIKE]", ev1[0])

            # t=20: still >= 80 within 60s cooldown -> no duplicate SPIKE
            ev2 = engine.step([Reading("cpu", "CPU", "coretemp", 83.0)], now=20.0)
            self.assertEqual(ev2, [])

            # t=25: 79°C is within 2°C hysteresis band (> 78) -> no RECOVER yet
            ev3 = engine.step([Reading("cpu", "CPU", "coretemp", 79.0)], now=25.0)
            self.assertEqual(ev3, [])

            # t=30: <= 78°C -> RECOVER event
            ev4 = engine.step([Reading("cpu", "CPU", "coretemp", 77.5)], now=30.0)
            self.assertEqual(len(ev4), 1)
            self.assertIn("[RECOVER]", ev4[0])

            # t=300: 5-minute periodic PING
            ev5 = engine.step([Reading("cpu", "CPU", "coretemp", 70.0)], now=300.0)
            self.assertEqual(len(ev5), 1)
            self.assertIn("[PING]", ev5[0])

            for h in list(engine.log.handlers):
                h.close()
                engine.log.removeHandler(h)
            text = log_file.read_text(encoding="utf-8")
            self.assertIn("[SPIKE] CPU: 82.0°C", text)
            self.assertIn("[RECOVER] CPU: 77.5°C", text)
