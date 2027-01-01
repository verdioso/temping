<p align="center">
  <img src="assets/temping-logo.jpg" width="140" alt="TemPing logo" />
</p>

# TemPing

**TemPing** (*temperature ping*) is an ultra-lightweight Linux background temperature logger and spike monitor with a minimal PyQt6 GUI.

Designed for laptops and workstations running local LLMs, builds, or gaming sessions where you want persistent `.log` history without bloated daemons—and without waking a runtime-suspended NVIDIA GPU.

## Features

- **First-run sensor scan:** Automatically discovers Linux `hwmon` sensors (`coretemp`, `k10temp`/`zenpower`, `nvme`, `spd5118` DDR5 RAM, `amdgpu`, `iwlwifi`, `acpitz`) plus NVIDIA GPUs via `nvidia-smi`.
- **Stable across reboots:** Tracks sensors by hardware device identity rather than ephemeral `hwmonN` indices.
- **Optimus / hybrid GPU friendly:** Checks PCI `runtime_status` before calling `nvidia-smi`, backs off idle polling so an idle dGPU can suspend (`D3cold`), and upgrades sleeping PCI placeholders automatically if a GPU wakes later.
- **Two-mode structured `logfmt` logging (`~/.local/state/temping/temping.log`):**
  - `[PING]` periodic heartbeat every `X` minutes (default: `5.0 min`) with current readings and interval peaks.
  - `[SPIKE]` / `[RECOVER]` immediate `fsync`-backed logging with CPU load, frequency, fans (if exposed), warning-gated top 3 CPU process names (no CLI args/secrets), NVIDIA util/power/throttle/processes when awake, plus spike duration and peak on recovery.
  - Automatically speeds up polling to `1.0s` whenever any sensor is near its spike limit, and rotates logs (`5 MiB × 5` backups by default).
- **24-hour summary report (`temping report`):** Summarizes peaks, spike counts, time above threshold, and top processes during spikes.
- **Sustained-heat desktop popups:** Optional freedesktop notifications (`notify-send`) when a sensor stays `>= threshold - 5°C` for 20s, including top CPU processes as context. *(Minimal window managers such as Hyprland, Sway, or i3 require a notification daemon like `dunst` or `mako`.)*
- **Hot config reload:** Edit thresholds or intervals in the GUI or `~/.config/temping/config.json` and the background daemon picks them up automatically.
- **Minimal PyQt6 GUI + system tray:** Live sensor table, session peaks, threshold editor, live log tail, login autostart toggles, and `systemd --user` service control.

## Screenshots

| Live GUI & Log Tail | Sustained-Heat Popup & KDE Tray |
| --- | --- |
| ![TemPing GUI](assets/temping-gui.png) | ![TemPing Notification & Tray](assets/temping-notification.png) |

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
temping scan --reset   # Recompute hardware-aware thresholds from hwmon/NVIDIA limits
temping status         # Print current readings for enabled sensors
temping daemon         # Run the background logger in the foreground
temping logs -n 50     # Print the last 50 log lines
temping report         # Summarize last 24h peaks, spikes, durations, and top processes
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
2027-01-01 04:49:49 [SPIKE] sensor="CPU · Package id 0" id=hwmon:coretemp:coretemp.0:temp1_input temp=90.0 threshold=90.0 cpu_load=7.5% cpu_mhz=2126 procs=basalt(6.0%),kwin_wayland(0.5%),tuxedo-control-(0.3%)
2027-01-01 04:50:09 [RECOVER] sensor="CPU · Package id 0" id=hwmon:coretemp:coretemp.0:temp1_input temp=88.0 below=88.0 duration_s=20 peak=97.0
2027-01-01 04:50:10 [SPIKE] sensor="CPU · Package id 0" id=hwmon:coretemp:coretemp.0:temp1_input temp=94.0 threshold=90.0 cpu_load=14.0% cpu_mhz=2034 procs=basalt(12.1%),kwin_wayland(0.4%),kswapd0(0.2%)
2027-01-01 04:50:21 [RECOVER] sensor="CPU · Package id 0" id=hwmon:coretemp:coretemp.0:temp1_input temp=83.0 below=88.0 duration_s=10 peak=96.0
2027-01-01 04:50:46 [NOTIFY] sensor="CPU · Package id 0" temp=93.0 duration_s=20
2027-01-01 04:51:20 [RECOVER] sensor="CPU · Package id 0" id=hwmon:coretemp:coretemp.0:temp1_input temp=66.0 below=88.0 duration_s=13 peak=94.0
```

## Example `temping report` Output

```text
TemPing Report (last 24h, 61 log entries):
  Sensor                                          Peak  Spikes  Above Limit
  --------------------------------------------------------------------------
  CPU · Package id 0                            94.0°C      15       1m 25s
  GPU · NVIDIA GeForce RTX 5070 Ti Laptop GPU   58.0°C       0           0s
  NVMe (Samsung SSD 990 PRO 1TB) · Composite    46.9°C       0           0s
  RAM (13-0050)                                 56.2°C       0           0s

  Most frequent processes during spikes: llama-server (12x), python3 (3x)
```

## Running Tests

```sh
python3 -m unittest discover -s tests -v
```

## License

[MIT](LICENSE)
