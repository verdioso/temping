"""CLI entrypoint for TemPing."""
from __future__ import annotations

import argparse
import json
import sys

from . import __version__
from .config import config_path, log_path, save_config
from .logger import ensure_initialized, format_readings, run_daemon
from .sensors import SensorReader, scan_sensors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="temping", description="TemPing: lightweight Linux temperature logger")
    parser.add_argument("-V", "--version", action="version", version=f"TemPing {__version__}")
    sub = parser.add_subparsers(dest="cmd")

    scan_p = sub.add_parser("scan", help="Discover hardware temperature sensors and update config")
    scan_p.add_argument("--json", action="store_true", help="Print discovered config as JSON")
    scan_p.add_argument("--reset", action="store_true", help="Recompute default sensor thresholds from hardware limits")

    sub.add_parser("daemon", help="Run background temperature logger")

    gui_p = sub.add_parser("gui", help="Open PyQt6 live temperature & log viewer")
    gui_p.add_argument("--minimized", action="store_true", help="Start minimized in system tray")

    sub.add_parser("status", help="Show current enabled sensor readings")
    logs_p = sub.add_parser("logs", help="Show recent temperature log entries")
    logs_p.add_argument("-n", "--lines", type=int, default=30, help="Number of lines to display")

    rep_p = sub.add_parser("report", help="Summarize recent temperature peaks, spikes, and processes")
    rep_p.add_argument("--hours", type=float, default=24.0, help="Lookback window in hours (default: 24)")
    rep_p.add_argument("--json", action="store_true", help="Print report as JSON")

    args = parser.parse_args(argv)

    if args.cmd == "scan":
        cfg = ensure_initialized()
        cfg["sensors"] = scan_sensors(None if args.reset else cfg)
        save_config(cfg)
        if args.json:
            print(json.dumps(cfg, indent=2, ensure_ascii=False))
        else:
            print(f"Config saved to {config_path()} ({len(cfg['sensors'])} sensors found):")
            for s in cfg["sensors"]:
                mark = "ON " if s["enabled"] else "off"
                thr = f">={s['threshold_c']}°C" if s["threshold_c"] is not None else "no alert"
                print(f"  [{mark}] {s['name']:<40} ({thr})")
        return 0

    if args.cmd == "daemon":
        return run_daemon()

    if args.cmd == "status":
        cfg = ensure_initialized()
        readings = SensorReader().read(cfg["sensors"], only_enabled=True)
        print(format_readings(readings))
        return 0

    if args.cmd == "logs":
        path = log_path()
        if not path.exists():
            print(f"No log file yet at {path}")
            return 0
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        print("\n".join(lines[-max(1, args.lines):]))
        return 0

    if args.cmd == "report":
        from .report import build_report, format_report

        rep = build_report(log_path(), hours=args.hours)
        print(json.dumps(rep, indent=2, ensure_ascii=False) if args.json else format_report(rep))
        return 0

    from .gui import run_gui
    return run_gui(minimized=getattr(args, "minimized", False))


if __name__ == "__main__":
    sys.exit(main())
