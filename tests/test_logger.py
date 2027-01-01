import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from temping.config import DEFAULT_CONFIG
from temping.logger import (
    SyncingRotatingFileHandler,
    SyncingTimedRotatingFileHandler,
    TempMonitorEngine,
    build_file_logger,
    format_logfmt,
    parse_log_line,
)
from temping.notify import SustainedHeatNotifier
from temping.sensors import Reading


class LoggerTests(unittest.TestCase):
    def _engine(self, tmp: Path, proc_root: Path | None = None, sys_root: Path | None = None):
        cfg = {
            **DEFAULT_CONFIG,
            "interval_minutes": 5.0,
            "poll_seconds": 5.0,
            "fast_poll_seconds": 1.0,
            "near_limit_margin_c": 5.0,
            "cooldown_seconds": 60.0,
            "hysteresis_c": 2.0,
            "recovery_hold_seconds": 10.0,
            "notify_enabled": False,
            "sensors": [
                {
                    "id": "cpu",
                    "name": "CPU",
                    "driver": "coretemp",
                    "kind": "hwmon",
                    "enabled": True,
                    "threshold_c": 80.0,
                },
                {
                    "id": "nvidia:GPU-1",
                    "name": "GPU · RTX",
                    "driver": "nvidia-smi",
                    "kind": "nvidia",
                    "enabled": True,
                    "threshold_c": 77.0,
                },
            ],
        }
        log_file = tmp / "temping.log"
        logger = build_file_logger(log_file, max_bytes=65536, backup_count=2)
        engine = TempMonitorEngine(
            cfg,
            logger,
            sys_root=sys_root or (tmp / "empty_sys"),
            proc_root=proc_root or (tmp / "empty_proc"),
            notifier=SustainedHeatNotifier(sender=lambda *_: (True, None)),
            nvidia_detail_fn=lambda _: {
                "nvidia:GPU-1": {
                    "util": 99.0,
                    "power_w": 110.5,
                    "throttles": ["sw_power_cap"],
                    "procs": ["llama-server"],
                }
            },
        )
        return engine, log_file

    def test_periodic_ping_peaks_recovery_duration_fast_poll_and_fsync(self):
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            engine, log_file = self._engine(tpath)
            with patch("temping.logger.os.fsync") as mock_fsync, patch("temping.logger.time.sleep") as mock_sleep:
                # t=0: normal reading -> initial ping
                ev0 = engine.step([Reading("cpu", "CPU", "coretemp", 65.0)], now=0.0)
                self.assertEqual(len(ev0), 1)
                self.assertFalse(engine.last_near_limit)
                self.assertEqual(engine.recommended_poll_seconds(), 5.0)

                # t=5: near limit (76 >= 80 - 5) -> switches to 1s fast polling
                engine.step([Reading("cpu", "CPU", "coretemp", 76.0)], now=5.0)
                self.assertTrue(engine.last_near_limit)
                self.assertEqual(engine.recommended_poll_seconds(), 1.0)

                # t=10: spike >= 80 -> SPIKE event + fsync
                ev1 = engine.step([Reading("cpu", "CPU", "coretemp", 82.0)], now=10.0)
                self.assertEqual(len(ev1), 1)
                self.assertIn("[SPIKE]", ev1[0])
                self.assertGreaterEqual(mock_fsync.call_count, 1)

                # t=20: peak climbs to 84.5 within cooldown -> no duplicate SPIKE
                ev2 = engine.step([Reading("cpu", "CPU", "coretemp", 84.5)], now=20.0)
                self.assertEqual(ev2, [])

                # t=25: 79°C is within 2°C hysteresis band (> 78) -> no RECOVER yet
                ev3 = engine.step([Reading("cpu", "CPU", "coretemp", 79.0)], now=25.0)
                self.assertEqual(ev3, [])

                # t=30: <= 78°C starts recovery hold timer (must hold 10s before [RECOVER])
                ev4a = engine.step([Reading("cpu", "CPU", "coretemp", 77.5)], now=30.0)
                self.assertEqual(ev4a, [])

                # t=35: still below 78°C, only 5s elapsed -> still waiting
                ev4b = engine.step([Reading("cpu", "CPU", "coretemp", 77.0)], now=35.0)
                self.assertEqual(ev4b, [])

                # t=40: held 10s continuously <= 78°C -> RECOVER with duration_s=20 (up to t=30 recover_since) and peak=84.5
                ev4 = engine.step([Reading("cpu", "CPU", "coretemp", 76.5)], now=40.0)
                self.assertEqual(len(ev4), 1)
                self.assertIn("[RECOVER]", ev4[0])

                # t=300: 5-minute periodic PING includes peaks since last PING (84.5C)
                ev5 = engine.step([Reading("cpu", "CPU", "coretemp", 70.0)], now=300.0)
                self.assertEqual(len(ev5), 1)
                self.assertIn("[PING]", ev5[0])

            for h in list(engine.log.handlers):
                h.close()
                engine.log.removeHandler(h)

            parsed = [parse_log_line(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
            self.assertEqual([p["tag"] for p in parsed], ["PING", "SPIKE", "RECOVER", "PING"])
            self.assertEqual(parsed[2]["fields"]["duration_s"], "20")
            self.assertEqual(parsed[2]["fields"]["peak"], "84.5")
            self.assertEqual(parsed[3]["fields"]["readings"], "CPU=70.0C")
            self.assertEqual(parsed[3]["fields"]["peaks"], "CPU=84.5C")

    def test_nvidia_spike_logs_gpu_details(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine, log_file = self._engine(Path(tmp))
            engine.next_ping_at = 999.0
            with patch("temping.logger.time.sleep"):
                ev = engine.step([Reading("nvidia:GPU-1", "GPU · RTX", "nvidia-smi", 78.0, "ok", 99.0, 110.5)], now=1.0)
            self.assertEqual(len(ev), 1)
            parsed = parse_log_line("2026-12-25 01:00:00 " + ev[0])
            self.assertEqual(parsed["fields"]["gpu_util"], "99%")
            self.assertEqual(parsed["fields"]["gpu_w"], "110.5")
            self.assertEqual(parsed["fields"]["gpu_throttle"], "sw_power_cap")
            self.assertEqual(parsed["fields"]["gpu_procs"], "llama-server")
            for h in list(engine.log.handlers):
                h.close()
                engine.log.removeHandler(h)

    def test_logfmt_quoting_and_parse_roundtrip(self):
        line = "2026-12-25 01:00:00 [SPIKE] " + format_logfmt(
            sensor="CPU · Package id 0",
            temp="88.0",
            procs='Web Content (1),my "app"',
            optional=None,
        )
        parsed = parse_log_line(line)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["timestamp"], "2026-12-25 01:00:00")
        self.assertEqual(parsed["tag"], "SPIKE")
        self.assertEqual(parsed["fields"]["sensor"], "CPU · Package id 0")
        self.assertEqual(parsed["fields"]["procs"], 'Web Content (1),my "app"')
        self.assertNotIn("optional", parsed["fields"])
        self.assertIsNone(parse_log_line("not a valid line"))

    def test_fans_on_ping_recover_and_separate_spikes_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            engine, log_file = self._engine(tpath)
            spike_file = tpath / "spikes.log"
            spike_logger = build_file_logger(spike_file, max_bytes=65536, backup_count=2, rotation_days=7)
            engine.spike_log = spike_logger
            self.assertIsInstance(spike_logger.handlers[0], SyncingTimedRotatingFileHandler)
            self.assertEqual(spike_logger.handlers[0].rotation_days, 7)
            self.assertEqual(spike_logger.handlers[0].max_bytes, 65536)

            with patch("temping.logger.read_fans", return_value=["tccd/cpu:65%", "tccd/gpu1:65%"]), \
                 patch("temping.logger.time.sleep"):
                engine.step([Reading("cpu", "CPU", "coretemp", 60.0)], now=0.0)
                engine.step([Reading("cpu", "CPU", "coretemp", 85.0)], now=10.0)
                engine.step([Reading("cpu", "CPU", "coretemp", 75.0)], now=20.0)
                engine.step([Reading("cpu", "CPU", "coretemp", 74.0)], now=30.0)

            for lg in (engine.log, spike_logger):
                for h in list(lg.handlers):
                    h.close()
                    lg.removeHandler(h)

            main_parsed = [parse_log_line(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
            spike_parsed = [parse_log_line(line) for line in spike_file.read_text(encoding="utf-8").splitlines()]

            self.assertEqual([p["tag"] for p in main_parsed], ["PING", "SPIKE", "RECOVER"])
            for entry in main_parsed:
                self.assertEqual(entry["fields"]["fans"], "tccd/cpu:65%,tccd/gpu1:65%")

            self.assertEqual([p["tag"] for p in spike_parsed], ["SPIKE", "RECOVER"])
            self.assertEqual(spike_parsed[0]["fields"]["fans"], "tccd/cpu:65%,tccd/gpu1:65%")
            self.assertEqual(spike_parsed[1]["fields"]["duration_s"], "10")

    def test_calendar_rotation_across_restarts_and_size_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            now_dt = datetime(2027, 1, 1, 15, 0, 0)
            for name in ("temping.log", "spikes.log"):
                fpath = tpath / name
                # First entry is 8 days old; last entry is from yesterday (simulating recent reboot/write)
                fpath.write_text(
                    "2026-12-24 10:00:00 [SCAN] sensors=1 enabled=1\n"
                    "2026-12-31 23:55:00 [PING] readings=\"CPU=50.0C\"\n",
                    encoding="utf-8",
                )
                lg = build_file_logger(
                    fpath,
                    max_bytes=65536,
                    backup_count=5,
                    rotation_days=7,
                    now_fn=lambda: now_dt,
                )
                backup = tpath / f"{name}.2026-12-24"
                self.assertTrue(backup.exists(), f"{backup} should have rotated on restart")
                self.assertEqual(fpath.read_text(encoding="utf-8"), "")
                lg.info("[PING] readings=\"CPU=45.0C\"")
                for h in list(lg.handlers):
                    h.close()
                    lg.removeHandler(h)

            # Verify size limit triggers rollover even within 7 days and keeps same-day backups distinct
            size_log = tpath / "size.log"
            size_log.write_text("2027-01-01 12:00:00 [PING] readings=\"CPU=50.0C\"\n", encoding="utf-8")
            lg = build_file_logger(
                size_log,
                max_bytes=64,
                backup_count=5,
                rotation_days=7,
                now_fn=lambda: now_dt,
            )
            lg.info("[PING] readings=\"CPU=51.0C\"")
            lg.info("[PING] readings=\"CPU=52.0C\"")
            for h in list(lg.handlers):
                h.close()
                lg.removeHandler(h)
            self.assertTrue((tpath / "size.log.2027-01-01").exists())
