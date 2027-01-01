"""Minimal PyQt6 GUI for TemPing: live sensors, thresholds, and log viewer."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from . import __version__
from .config import config_path, log_path, save_config
from .logger import ensure_initialized
from .sensors import SensorReader, scan_sensors


def _service_active() -> bool:
    try:
        res = subprocess.run(
            ["systemctl", "--user", "is-active", "--quiet", "temping.service"],
            timeout=2.0,
        )
        return res.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _service_enabled() -> bool:
    try:
        res = subprocess.run(
            ["systemctl", "--user", "is-enabled", "--quiet", "temping.service"],
            timeout=2.0,
        )
        return res.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def autostart_path() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "autostart/io.github.verdioso.TemPing.desktop"


def is_tray_autostart() -> bool:
    return autostart_path().exists()


def set_tray_autostart(enabled: bool, launcher: Path | None = None) -> None:
    target = autostart_path()
    if enabled:
        exe = launcher or (Path(__file__).resolve().parent.parent / "temping-bin")
        escaped = str(exe).replace("\\", "\\\\").replace('"', '\\"').replace("`", "\\`").replace("$", "\\$").replace("%", "%%")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=TemPing\n"
            "Comment=Lightweight background temperature monitor and spike logger\n"
            f'Exec="{escaped}" gui --minimized\n'
            "Icon=temping\n"
            "Terminal=false\n",
            encoding="utf-8",
        )
    else:
        target.unlink(missing_ok=True)


def _display_path(path: Path) -> str:
    try:
        return "~/" + str(path.relative_to(Path.home()))
    except ValueError:
        return str(path)


def _tail_log(path: Path, lines: int = 80) -> str:
    if not path.exists():
        return "(No log entries yet. Start the background service or run `temping daemon`.)"
    try:
        content = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(content[-lines:]) if content else "(Log file is empty.)"
    except OSError as exc:
        return f"(Could not read log: {exc})"


def run_gui(minimized: bool = False) -> int:
    from PyQt6 import QtCore, QtGui, QtWidgets

    app = QtWidgets.QApplication([sys.argv[0]])
    app.setApplicationName("TemPing")
    app.setDesktopFileName("io.github.verdioso.TemPing")
    app.setQuitOnLastWindowClosed(False)

    icon_path = Path(__file__).resolve().parent.parent / "assets" / "temping.svg"
    icon = QtGui.QIcon(str(icon_path)) if icon_path.exists() else QtGui.QIcon.fromTheme("utilities-system-monitor")
    app.setWindowIcon(icon)

    cfg = ensure_initialized()
    reader = SensorReader()
    peaks: dict[str, float] = {}

    win = QtWidgets.QMainWindow()
    win.setWindowTitle(f"TemPing v{__version__} · Temperature Monitor & Logger")
    win.resize(860, 620)

    central = QtWidgets.QWidget()
    win.setCentralWidget(central)
    root = QtWidgets.QVBoxLayout(central)
    root.setSpacing(10)

    # Top bar: intervals + service control
    top = QtWidgets.QHBoxLayout()
    root.addLayout(top)

    top.addWidget(QtWidgets.QLabel("Log every (min):"))
    interval_spin = QtWidgets.QDoubleSpinBox()
    interval_spin.setRange(0.5, 1440.0)
    interval_spin.setSingleStep(1.0)
    interval_spin.setDecimals(1)
    interval_spin.setValue(float(cfg["interval_minutes"]))
    top.addWidget(interval_spin)

    top.addWidget(QtWidgets.QLabel("Spike poll (s):"))
    poll_spin = QtWidgets.QDoubleSpinBox()
    poll_spin.setRange(1.0, 300.0)
    poll_spin.setSingleStep(1.0)
    poll_spin.setDecimals(1)
    poll_spin.setValue(float(cfg["poll_seconds"]))
    top.addWidget(poll_spin)

    top.addStretch()
    svc_label = QtWidgets.QLabel()
    top.addWidget(svc_label)
    svc_btn = QtWidgets.QPushButton()
    top.addWidget(svc_btn)

    # Sensor table
    table = QtWidgets.QTableWidget(0, 6)
    table.setHorizontalHeaderLabels(["Log", "Sensor", "Source", "Temp (°C)", "Peak (°C)", "Spike ≥ (°C)"])
    table.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeMode.Stretch)
    table.verticalHeader().setVisible(False)
    table.setAlternatingRowColors(True)
    root.addWidget(table, stretch=3)

    # Action row
    actions = QtWidgets.QHBoxLayout()
    root.addLayout(actions)
    rescan_btn = QtWidgets.QPushButton("Re-scan Sensors")
    save_btn = QtWidgets.QPushButton("Save Config")
    open_log_btn = QtWidgets.QPushButton("Open Log Folder")
    status_lbl = QtWidgets.QLabel(f"Log: {_display_path(log_path())}")
    actions.addWidget(rescan_btn)
    actions.addWidget(save_btn)
    actions.addWidget(open_log_btn)
    actions.addStretch()
    actions.addWidget(status_lbl)

    # Autostart row
    autostart_row = QtWidgets.QHBoxLayout()
    root.addLayout(autostart_row)
    daemon_auto_chk = QtWidgets.QCheckBox("Start background logger at login")
    daemon_auto_chk.setChecked(_service_enabled())
    tray_auto_chk = QtWidgets.QCheckBox("Start tray viewer at login")
    tray_auto_chk.setChecked(is_tray_autostart())
    autostart_row.addWidget(daemon_auto_chk)
    autostart_row.addWidget(tray_auto_chk)
    autostart_row.addStretch()
    ver_lbl = QtWidgets.QLabel(f"v{__version__}")
    ver_lbl.setStyleSheet("color: gray;")
    autostart_row.addWidget(ver_lbl)

    # Log tail box
    log_box = QtWidgets.QPlainTextEdit()
    log_box.setReadOnly(True)
    log_box.setFont(QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.SystemFont.FixedFont))
    root.addWidget(log_box, stretch=2)

    row_widgets: list[tuple[str, QtWidgets.QCheckBox, QtWidgets.QDoubleSpinBox]] = []

    def populate_table():
        nonlocal row_widgets
        row_widgets = []
        table.setRowCount(len(cfg["sensors"]))
        for idx, s in enumerate(cfg["sensors"]):
            chk = QtWidgets.QCheckBox()
            chk.setChecked(bool(s.get("enabled", True)))
            chk_wrap = QtWidgets.QWidget()
            chk_lay = QtWidgets.QHBoxLayout(chk_wrap)
            chk_lay.addWidget(chk)
            chk_lay.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            chk_lay.setContentsMargins(0, 0, 0, 0)
            table.setCellWidget(idx, 0, chk_wrap)

            for col, text in ((1, s["name"]), (2, s.get("driver", ""))):
                item = QtWidgets.QTableWidgetItem(text)
                item.setFlags(item.flags() & ~QtCore.Qt.ItemFlag.ItemIsEditable)
                table.setItem(idx, col, item)

            for col in (3, 4):
                item = QtWidgets.QTableWidgetItem("—")
                item.setFlags(item.flags() & ~QtCore.Qt.ItemFlag.ItemIsEditable)
                item.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
                table.setItem(idx, col, item)

            thresh = QtWidgets.QDoubleSpinBox()
            thresh.setRange(0.0, 150.0)
            thresh.setSingleStep(1.0)
            thresh.setDecimals(1)
            thresh.setSpecialValueText("Off")
            thresh.setValue(0.0 if s.get("threshold_c") is None else float(s["threshold_c"]))
            table.setCellWidget(idx, 5, thresh)
            row_widgets.append((s["id"], chk, thresh))

    def collect_and_save():
        by_id = {sid: (chk.isChecked(), None if spin.value() == 0.0 else float(spin.value())) for sid, chk, spin in row_widgets}
        for s in cfg["sensors"]:
            if s["id"] in by_id:
                s["enabled"], s["threshold_c"] = by_id[s["id"]]
        cfg["interval_minutes"] = float(interval_spin.value())
        cfg["poll_seconds"] = float(poll_spin.value())
        save_config(cfg)
        status_lbl.setText(f"Saved {_display_path(config_path())}")

    def do_rescan():
        cfg["sensors"] = scan_sensors(cfg)
        save_config(cfg)
        populate_table()
        refresh_live()
        status_lbl.setText(f"Scanned {len(cfg['sensors'])} sensors")

    def refresh_service_ui():
        active = _service_active()
        svc_label.setText("Daemon: Running" if active else "Daemon: Stopped")
        svc_btn.setText("Stop Service" if active else "Start Service")

    def toggle_service():
        action = "stop" if _service_active() else "start"
        subprocess.run(["systemctl", "--user", action, "temping.service"], check=False)
        refresh_service_ui()

    def toggle_daemon_autostart(checked: bool):
        cmd = ["systemctl", "--user", "enable", "--now", "temping.service"] if checked else ["systemctl", "--user", "disable", "temping.service"]
        subprocess.run(cmd, check=False)
        daemon_auto_chk.blockSignals(True)
        daemon_auto_chk.setChecked(_service_enabled())
        daemon_auto_chk.blockSignals(False)
        refresh_service_ui()
        status_lbl.setText("Background logger autostart enabled" if daemon_auto_chk.isChecked() else "Background logger autostart disabled")

    def toggle_tray_autostart(checked: bool):
        try:
            set_tray_autostart(checked)
            status_lbl.setText("Tray viewer autostart enabled" if checked else "Tray viewer autostart disabled")
        except OSError as exc:
            status_lbl.setText(f"Autostart error: {exc}")

    last_log_text = [""]

    def refresh_live():
        readings = reader.read(
            cfg["sensors"],
            only_enabled=False,
            idle_backoff_seconds=float(cfg.get("nvidia_idle_backoff_seconds", 30.0)),
        )
        if reader.config_dirty:
            save_config(cfg)
            reader.config_dirty = False
            populate_table()
        by_id = {r.sensor_id: r for r in readings}
        hot_summary = []
        for idx, (sid, chk, spin) in enumerate(row_widgets):
            r = by_id.get(sid)
            temp_item = table.item(idx, 3)
            peak_item = table.item(idx, 4)
            if not r or temp_item is None or peak_item is None:
                continue
            if r.temp_c is not None:
                prev = peaks.get(sid)
                if prev is None or r.temp_c > prev:
                    peaks[sid] = r.temp_c
                temp_item.setText(f"{r.temp_c:.1f} (idle)" if r.status == "idle" else f"{r.temp_c:.1f}")
                peak_item.setText(f"{peaks[sid]:.1f}")
                limit = spin.value()
                if limit > 0 and r.temp_c >= limit:
                    temp_item.setForeground(QtGui.QBrush(QtGui.QColor("#ff4d6d")))
                else:
                    temp_item.setForeground(QtGui.QBrush())
                if chk.isChecked() and len(hot_summary) < 3:
                    hot_summary.append(f"{r.name}: {r.temp_c:.0f}°C")
            elif r.status == "sleeping":
                temp_item.setText("asleep")
            elif r.status == "idle":
                temp_item.setText("idle")
            else:
                temp_item.setText("—")
        log_text = _tail_log(log_path())
        if log_text != last_log_text[0]:
            log_box.setPlainText(log_text)
            log_box.verticalScrollBar().setValue(log_box.verticalScrollBar().maximum())
            last_log_text[0] = log_text
        refresh_service_ui()
        if tray_available:
            tray.setToolTip("TemPing · " + (" | ".join(hot_summary) if hot_summary else "Monitoring"))

    rescan_btn.clicked.connect(do_rescan)
    save_btn.clicked.connect(collect_and_save)
    svc_btn.clicked.connect(toggle_service)
    daemon_auto_chk.toggled.connect(toggle_daemon_autostart)
    tray_auto_chk.toggled.connect(toggle_tray_autostart)
    open_log_btn.clicked.connect(
        lambda: QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(log_path().parent)))
    )

    populate_table()

    # Tray integration
    tray_available = QtWidgets.QSystemTrayIcon.isSystemTrayAvailable()
    tray = QtWidgets.QSystemTrayIcon(icon, app)
    if tray_available:
        menu = QtWidgets.QMenu()
        menu.addAction("Open TemPing", lambda: (win.show(), win.raise_(), win.activateWindow()))
        menu.addSeparator()
        menu.addAction("Quit Viewer", app.quit)
        tray.setContextMenu(menu)
        tray.activated.connect(
            lambda reason: (win.show(), win.raise_(), win.activateWindow())
            if reason == QtWidgets.QSystemTrayIcon.ActivationReason.Trigger
            else None
        )
        tray.show()

    def on_close(event):
        if tray_available:
            event.ignore()
            win.hide()
        else:
            app.quit()

    win.closeEvent = on_close

    timer = QtCore.QTimer(win)
    timer.timeout.connect(refresh_live)
    timer.start(2000)
    refresh_live()

    if not minimized or not tray_available:
        win.show()

    return app.exec()
