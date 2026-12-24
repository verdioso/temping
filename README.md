<p align="center">
  <img src="assets/temping-logo.jpg" width="140" alt="TemPing logo" />
</p>

# TemPing

**TemPing** (*temperature ping*) is an ultra-lightweight Linux background temperature logger and spike monitor with a minimal PyQt6 GUI.

Designed for laptops and workstations running local LLMs, builds, or gaming sessions where you want persistent `.log` history without bloated daemons—and without waking a runtime-suspended NVIDIA GPU.

## Features

- **First-run sensor scan:** Automatically discovers Linux `hwmon` sensors (`coretemp`, `k10temp`/`zenpower`, `nvme`, `spd5118` DDR5 RAM, `amdgpu`, `iwlwifi`, `acpitz`) plus NVIDIA GPUs via `nvidia-smi`.
- **Stable across reboots:** Tracks sensors by hardware device identity rather than ephemeral `hwmonN` indices.
- **Optimus / hybrid GPU friendly:** Checks PCI `runtime_status` before calling `nvidia-smi`, so a sleeping dGPU stays asleep.
- **Two-mode logging (`~/.local/state/temping/temping.log`):**
  - `[PING]` periodic heartbeat every `X` minutes (default: `5.0 min`).
  - `[SPIKE]` / `[RECOVER]` immediate logging when any enabled sensor crosses its threshold (with hysteresis & cooldown to avoid log spam).
  - Automatic size-based log rotation (`5 MiB × 5` backups by default).
- **Hot config reload:** Edit thresholds or intervals in the GUI or `~/.config/temping/config.json` and the background daemon picks them up automatically.
- **Minimal PyQt6 GUI + system tray:** Live sensor table, session peaks, threshold editor, live log tail, and `systemd --user` service control.

## Requirements

- Linux with Python 3.10+
- `python3-pyqt6` (optional if you only run the headless `daemon` / CLI)
- `nvidia-smi` (optional, for NVIDIA GPU monitoring)

On Fedora:
```sh
sudo dnf install python3-pyqt6
```

On Debian / Ubuntu:
```sh
sudo apt install python3-pyqt6
```

## Quick Install (User-Space, No `sudo`)

```sh
git clone https://github.com/verdioso/temping.git
cd temping
python3 install.py
```

`install.py` copies TemPing into `~/.local/share/temping`, adds `~/.local/bin/temping`, installs the desktop entry + icon, installs the user `systemd` unit, and performs the initial `temping scan`.

Enable automatic background logging on login:
```sh
systemctl --user daemon-reload
systemctl --user enable --now temping.service
```

## CLI Usage

```sh
temping scan           # Discover sensors and update ~/.config/temping/config.json
temping status         # Print current readings for enabled sensors
temping daemon         # Run the background logger in the foreground
temping logs -n 50     # Print the last 50 log lines
temping gui            # Open the live PyQt6 monitor & log viewer
temping gui --minimized
```

## File Locations (XDG)

| Purpose | Path |
| --- | --- |
| Configuration & thresholds | `~/.config/temping/config.json` |
| Rotating temperature logs | `~/.local/state/temping/temping.log` |
| User systemd unit | `~/.config/systemd/user/temping.service` |

## Example Log Output

```text
2026-12-24 22:05:00 [SCAN] sensors=32 enabled=6 interval=5.0m poll=5.0s | CPU · Package id 0: 71.0°C | GPU · NVIDIA GeForce RTX 5070 Ti Laptop GPU: 52.0°C | NVMe (Samsung): 39.9°C
2026-12-24 22:07:15 [SPIKE] CPU · Package id 0: 86.0°C (threshold >= 85.0°C)
2026-12-24 22:08:05 [RECOVER] CPU · Package id 0: 81.0°C (below 83.0°C)
2026-12-24 22:10:00 [PING] CPU · Package id 0: 74.0°C | GPU · NVIDIA GeForce RTX 5070 Ti Laptop GPU: 54.0°C | NVMe (Samsung): 41.2°C
```

## Running Tests

```sh
python3 -m unittest discover -s tests -v
```

## License

[MIT](LICENSE)
