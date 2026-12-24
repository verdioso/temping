#!/usr/bin/python3
"""Install TemPing locally (~/.local/) and enable its systemd user logger."""
from pathlib import Path
import shlex
import shutil
import subprocess
import sys

source = Path(__file__).resolve().parent
home = Path.home()
dest = home / ".local/share/temping"
launcher = home / ".local/bin/temping"
desktop = home / ".local/share/applications/io.github.verdioso.TemPing.desktop"
icon_dest = home / ".local/share/icons/hicolor/scalable/apps/temping.svg"
unit_dest = home / ".config/systemd/user/temping.service"

try:
    from PyQt6 import QtWidgets  # noqa: F401
except ImportError:
    sys.exit("Missing PyQt6. On Fedora run: sudo dnf install python3-pyqt6")

dest.mkdir(parents=True, exist_ok=True)
for folder in ("temping", "assets", "packaging"):
    shutil.copytree(
        source / folder,
        dest / folder,
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
for filename in ("temping-bin", "README.md", "LICENSE"):
    if (source / filename).exists():
        shutil.copy2(source / filename, dest / filename)

exe = dest / "temping-bin"
exe.chmod(0o755)

launcher.parent.mkdir(parents=True, exist_ok=True)
launcher.write_text(f"#!/bin/sh\nexec {shlex.quote(str(exe))} \"$@\"\n", encoding="utf-8")
launcher.chmod(0o755)

icon_dest.parent.mkdir(parents=True, exist_ok=True)
shutil.copy2(source / "assets/temping.svg", icon_dest)

escaped = str(exe).replace("\\", "\\\\").replace('"', '\\"')
desktop.parent.mkdir(parents=True, exist_ok=True)
desktop.write_text(
    "[Desktop Entry]\n"
    "Type=Application\n"
    "Name=TemPing\n"
    "Comment=Lightweight background temperature monitor and spike logger\n"
    f'Exec="{escaped}" gui\n'
    "Icon=temping\n"
    "Terminal=false\n"
    "Categories=Utility;System;Monitor;\n"
    "StartupNotify=true\n",
    encoding="utf-8",
)

unit_dest.parent.mkdir(parents=True, exist_ok=True)
shutil.copy2(source / "packaging/temping.service", unit_dest)

subprocess.run([str(exe), "scan"], check=True)
enabled = False
try:
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "--user", "enable", "--now", "temping.service"], check=True)
    enabled = True
except (OSError, subprocess.CalledProcessError):
    pass

if enabled:
    print("Installed TemPing and enabled background logging (`temping.service`).")
else:
    print("Installed TemPing. To enable background logging on login:")
    print("  systemctl --user daemon-reload && systemctl --user enable --now temping.service")
