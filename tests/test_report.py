import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from temping.report import build_report, format_report


class ReportTests(unittest.TestCase):
    def test_report_summarizes_logfmt_and_rotated_logs(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_file = Path(tmp) / "temping.log"
            backup = Path(tmp) / "temping.log.1"
            backup.write_text(
                "2026-12-24 22:00:00 [PING] readings=\"CPU · Package id 0=70.0C\" peaks=\"CPU · Package id 0=75.0C\"\n"
                "2026-12-24 22:01:00 [SPIKE] sensor=\"CPU · Package id 0\" temp=91.5 threshold=90.0 procs=\"llama-server(62.0%),python3(8.0%)\"\n"
                "2026-12-24 22:01:25 [RECOVER] sensor=\"CPU · Package id 0\" temp=86.0 below=88.0 duration_s=25 peak=93.0\n",
                encoding="utf-8",
            )
            log_file.write_text(
                "2026-12-24 23:00:00 [SPIKE] sensor=\"CPU · Package id 0\" temp=92.0 threshold=90.0 procs=\"llama-server(70.0%)\"\n"
                "2026-12-24 23:00:10 [RECOVER] sensor=\"CPU · Package id 0\" temp=87.0 below=88.0 duration_s=10 peak=92.0\n"
                "2026-12-20 10:00:00 [SPIKE] sensor=\"Old Sensor\" temp=99.0 threshold=90.0\n",
                encoding="utf-8",
            )
            rep = build_report(log_file, hours=24.0, now=datetime(2026, 12, 25, 1, 0, 0))
            self.assertEqual(rep["events"], 5)
            cpu = rep["sensors"][0]
            self.assertEqual(cpu["sensor"], "CPU · Package id 0")
            self.assertEqual(cpu["peak_c"], 93.0)
            self.assertEqual(cpu["spikes"], 2)
            self.assertEqual(cpu["time_above_threshold_s"], 35.0)
            self.assertEqual(rep["top_spike_processes"][0], {"process": "llama-server", "count": 2})
            text = format_report(rep)
            self.assertIn("93.0°C", text)
            self.assertIn("llama-server (2x)", text)

    def test_empty_log_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            rep = build_report(Path(tmp) / "missing.log", hours=24.0)
            self.assertEqual(rep["events"], 0)
            self.assertIn("No TemPing events found", format_report(rep))

    def test_legacy_v01_log_lines_still_parse(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_file = Path(tmp) / "temping.log"
            log_file.write_text(
                "2026-12-24 22:51:54 [SCAN] sensors=38 enabled=8 | CPU · Package id 0: 84.0°C | GPU · RTX: 56.0°C\n"
                "2026-12-24 22:52:14 [SPIKE] CPU · Package id 0: 88.0°C (threshold >= 85.0°C)\n"
                "2026-12-24 22:52:24 [RECOVER] CPU · Package id 0: 78.0°C (below 83.0°C)\n",
                encoding="utf-8",
            )
            rep = build_report(log_file, hours=24.0, now=datetime(2026, 12, 24, 23, 0, 0))
            by_name = {s["sensor"]: s for s in rep["sensors"]}
            self.assertEqual(by_name["CPU · Package id 0"]["peak_c"], 88.0)
            self.assertEqual(by_name["CPU · Package id 0"]["spikes"], 1)
            self.assertEqual(by_name["CPU · Package id 0"]["time_above_threshold_s"], 10.0)
            self.assertEqual(by_name["GPU · RTX"]["peak_c"], 56.0)

    def test_interrupted_spike_closed_on_restart_and_repeated_spikes_count_as_one_episode(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_file = Path(tmp) / "temping.log"
            # Spike starts at 20:00:00, repeats at 20:01:00 and 20:02:00 (same episode!),
            # then machine shuts down abruptly and restarts at 06:00:00 next morning ([SCAN]).
            log_file.write_text(
                "2026-12-24 20:00:00 [SPIKE] sensor=\"CPU · Package id 0\" temp=91.0 threshold=90.0 procs=\"llama-server(80.0%)\"\n"
                "2026-12-24 20:01:00 [SPIKE] sensor=\"CPU · Package id 0\" temp=93.0 threshold=90.0 procs=\"llama-server(82.0%)\"\n"
                "2026-12-24 20:02:00 [SPIKE] sensor=\"CPU · Package id 0\" temp=92.0 threshold=90.0 procs=\"llama-server(79.0%)\"\n"
                "2026-12-25 06:00:00 [SCAN] sensors=38 enabled=7 interval=5.0m poll=5.0s readings=\"CPU · Package id 0=45.0C\"\n",
                encoding="utf-8",
            )
            rep = build_report(log_file, hours=24.0, now=datetime(2026, 12, 25, 6, 30, 0))
            cpu = rep["sensors"][0]
            # Must count 1 episode (not 3) and close at last log entry 20:02:00 (120s), not 06:30:00 (10.5 hours)
            self.assertEqual(cpu["spikes"], 1)
            self.assertEqual(cpu["interrupted"], 1)
            self.assertEqual(cpu["time_above_threshold_s"], 120.0)
            self.assertEqual(cpu["peak_c"], 93.0)
            text = format_report(rep)
            self.assertIn("2m 0s*", text)
            self.assertIn("interrupted by daemon restart/shutdown", text)

    def test_weekly_dated_rotated_logs_are_collected_in_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_file = Path(tmp) / "temping.log"
            week1 = Path(tmp) / "temping.log.2026-12-18"
            week2 = Path(tmp) / "temping.log.2026-12-25"
            week1.write_text(
                "2026-12-24 12:00:00 [SPIKE] sensor=\"CPU\" temp=91.0 threshold=90.0\n"
                "2026-12-24 12:00:15 [RECOVER] sensor=\"CPU\" temp=87.0 below=88.0 duration_s=15 peak=91.0\n",
                encoding="utf-8",
            )
            week2.write_text(
                "2026-12-24 18:00:00 [SPIKE] sensor=\"CPU\" temp=94.0 threshold=90.0\n"
                "2026-12-24 18:00:20 [RECOVER] sensor=\"CPU\" temp=86.0 below=88.0 duration_s=20 peak=94.0\n",
                encoding="utf-8",
            )
            log_file.write_text(
                "2026-12-24 22:00:00 [PING] readings=\"CPU=70.0C\" peaks=\"CPU=75.0C\"\n",
                encoding="utf-8",
            )
            rep = build_report(log_file, hours=24.0, now=datetime(2026, 12, 25, 1, 0, 0))
            cpu = rep["sensors"][0]
            self.assertEqual(cpu["spikes"], 2)
            self.assertEqual(cpu["time_above_threshold_s"], 35.0)
            self.assertEqual(cpu["peak_c"], 94.0)
