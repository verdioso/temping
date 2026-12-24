import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from temping.gui import is_tray_autostart, set_tray_autostart


class AutostartTests(unittest.TestCase):
    def test_tray_autostart_toggle(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp}):
                self.assertFalse(is_tray_autostart())
                set_tray_autostart(True, launcher=Path("/opt/temping/temping-bin"))
                self.assertTrue(is_tray_autostart())
                desktop = (Path(tmp) / "autostart/io.github.verdioso.TemPing.desktop").read_text(encoding="utf-8")
                self.assertIn('Exec="/opt/temping/temping-bin" gui --minimized', desktop)
                set_tray_autostart(False)
                self.assertFalse(is_tray_autostart())
