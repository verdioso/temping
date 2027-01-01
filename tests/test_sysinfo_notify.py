import tempfile
import unittest
from pathlib import Path
from temping.config import DEFAULT_CONFIG
from temping.notify import SustainedHeatNotifier
from temping.sensors import Reading
from temping.sysinfo import ProcessSampler, cpu_load_percent, read_cpu_freq_mhz, read_cpu_times, read_fans


class SysinfoAndNotifyTests(unittest.TestCase):
    def test_cpu_freq_fans_missing_and_process_sampler_only_when_armed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proc = root / "proc"
            sysfs = root / "sys"
            (proc / "101").mkdir(parents=True)
            (proc / "102").mkdir(parents=True)
            (proc / "stat").write_text("cpu  100 0 50 850 0 0 0 0\n")
            (proc / "101/stat").write_text("101 (llama-server) R 1 1 1 0 -1 0 0 0 0 0 10 5 0 0 20 0 1\n")
            (proc / "101/comm").write_text("llama-server\n")
            (proc / "102/stat").write_text("102 (python3) S 1 1 1 0 -1 0 0 0 0 0 2 1 0 0 20 0 1\n")
            (proc / "102/comm").write_text("python3\n")
            (sysfs / "devices/system/cpu/cpufreq/policy0").mkdir(parents=True)
            (sysfs / "devices/system/cpu/cpufreq/policy0/scaling_cur_freq").write_text("3600000\n")

            self.assertEqual(read_cpu_freq_mhz(sysfs, proc), 3600)
            self.assertEqual(read_fans(sysfs, include_tccd=False), [])

            # PWM duty cycle fallback when fan*_input is missing
            pwm_dir = sysfs / "class/hwmon/hwmon0"
            pwm_dir.mkdir(parents=True)
            (pwm_dir / "name").write_text("asus\n")
            (pwm_dir / "pwm1").write_text("128\n")
            self.assertEqual(read_fans(sysfs, include_tccd=False), ["asus/pwm1:50%"])

            # TUXEDO Control Center read-only D-Bus fallback
            from types import SimpleNamespace
            from unittest.mock import patch
            from temping.sysinfo import _read_tccd_fans
            fake_out = 's "{\\"cpu\\":{\\"speed\\":{\\"data\\":65},\\"speedRPM\\":{\\"data\\":-1}},\\"gpu1\\":{\\"speed\\":{\\"data\\":-1},\\"speedRPM\\":{\\"data\\":3200}},\\"gpu2\\":{\\"speed\\":{\\"data\\":-1},\\"speedRPM\\":{\\"data\\":-1}}}"\n'
            with (
                patch("shutil.which", return_value="/usr/bin/busctl"),
                patch("subprocess.run", return_value=SimpleNamespace(returncode=0, stdout=fake_out)),
            ):
                self.assertEqual(_read_tccd_fans(), ["tccd/cpu:65%", "tccd/gpu1:3200rpm"])

            sampler = ProcessSampler(proc)
            t1 = read_cpu_times(proc)
            # Disarmed: never reads PIDs or builds delta
            self.assertEqual(sampler.sample(t1[0], armed=False), [])
            # Armed baseline
            self.assertEqual(sampler.sample(t1[0], armed=True), [])

            (proc / "stat").write_text("cpu  180 0 70 950 0 0 0 0\n")
            (proc / "101/stat").write_text("101 (llama-server) R 1 1 1 0 -1 0 0 0 0 0 70 15 0 0 20 0 1\n")
            (proc / "102/stat").write_text("102 (python3) S 1 1 1 0 -1 0 0 0 0 0 10 3 0 0 20 0 1\n")
            t2 = read_cpu_times(proc)
            self.assertEqual(cpu_load_percent(t1, t2), 50.0)
            top = sampler.sample(t2[0], armed=True)
            self.assertTrue(top[0].startswith("llama-server("))
            self.assertIn("python3(", top[1])

    def test_sustained_heat_notifier_duration_hysteresis_and_unavailable(self):
        cfg = {
            **DEFAULT_CONFIG,
            "warning_offset_c": 5.0,
            "warning_duration_seconds": 20.0,
            "hysteresis_c": 2.0,
            "cooldown_seconds": 60.0,
            "sensors": [{"id": "cpu", "name": "CPU", "threshold_c": 90.0}],
        }
        calls = []

        def fake_send(title, body, urgency):
            calls.append((title, body, urgency))
            return True, None

        notifier = SustainedHeatNotifier(sender=fake_send)
        r_hot = [Reading("cpu", "CPU", "coretemp", 86.0)]
        # t=0 -> starts timer, no popup yet
        self.assertEqual(notifier.evaluate(r_hot, cfg, now=0.0, top_processes=["llama-server(50%)"]), [])
        # t=19 -> not yet 20s
        self.assertEqual(notifier.evaluate(r_hot, cfg, now=19.0), [])
        # t=20 -> triggers popup with Top CPU processes context
        fired = notifier.evaluate(r_hot, cfg, now=20.0, top_processes=["llama-server(50%)"])
        self.assertEqual(len(fired), 1)
        self.assertIn("Top CPU processes: llama-server(50%)", calls[0][1])
        # t=30 -> still hot, no repeat in same episode
        self.assertEqual(notifier.evaluate(r_hot, cfg, now=30.0), [])
        # Cool below 85 - 2 = 83 -> resets
        self.assertEqual(notifier.evaluate([Reading("cpu", "CPU", "coretemp", 82.0)], cfg, now=40.0), [])
        # Unavailable notification daemon does not raise
        failing = SustainedHeatNotifier(sender=lambda *_: (False, "no daemon"))
        failing.evaluate(r_hot, cfg, now=0.0)
        self.assertEqual(failing.evaluate(r_hot, cfg, now=25.0), [])
