# fancurve

GUI and CLI tool for custom fan curve control on ChromeOS EC-based laptops (Framework, Chromebooks, etc.) using `ectool`.

## Features

- **Interactive GUI** with draggable fan curve editor
- **Background daemon** that continuously monitors temperature and adjusts fan speed
- **Preset curves**: Silent, Balanced, Performance
- **CLI** for scripting and quick adjustments
- **Configurable**: sensor selection, poll interval, custom curve points
- **Sleep/wake aware**: reloads curve on system resume
- **Auto mode**: return to EC automatic fan control at any time

## Install

```bash
git clone <repo-url>
cd fancurve
sudo bash install.sh
```

This installs to `/opt/fancurve/`, creates a systemd daemon service, sleep hook, desktop entry, and sudoers rule for passwordless ectool access.

## Usage

### GUI
```bash
fancurve
```
- Drag curve points to adjust temperature→duty mappings
- Double-click the graph to add a new point
- Double-click an existing point to remove it
- Use preset buttons (Silent, Balanced, Performance) for quick profiles
- Click "Auto (EC)" to hand control back to the EC

### CLI
```bash
fancurve --status                       # Show current temp, RPM, curve
fancurve --preset balanced              # Apply a preset curve
fancurve --curve 35:0,50:25,70:50,80:100  # Set custom curve
fancurve --duty 60                      # Force fan to 60%
fancurve --auto                         # Return to EC auto control
fancurve --sensor 1                     # Use temp sensor 1
fancurve --interval 5                   # Set poll interval to 5 seconds
```

### Daemon
The daemon runs as a systemd service and applies the fan curve continuously:
```bash
sudo systemctl status fancurve-daemon    # Check status
sudo systemctl reload fancurve-daemon    # Reload config (SIGHUP)
sudo systemctl restart fancurve-daemon   # Restart
sudo systemctl stop fancurve-daemon      # Stop (fan returns to EC control)
```

## Config

Stored at `~/.config/fancurve/fancurve.json`:
```json
{
  "sensor_id": 0,
  "poll_interval": 3,
  "curve": [
    {"temp": 35, "duty": 0},
    {"temp": 50, "duty": 25},
    {"temp": 60, "duty": 50},
    {"temp": 70, "duty": 75},
    {"temp": 80, "duty": 100}
  ]
}
```

## Dependencies

- Python 3
- python3-tk (GUI)
- ectool (included)
