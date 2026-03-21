#!/bin/bash
set -e

# --- Require root ---
if [ "$(id -u)" -ne 0 ]; then
    echo "Error: This script must be run with sudo."
    echo "Usage: sudo ./install.sh"
    exit 1
fi

# Resolve real user (even if run with sudo)
if [ -n "$SUDO_USER" ]; then
    REAL_USER="$SUDO_USER"
else
    REAL_USER="$(whoami)"
fi
REAL_HOME=$(eval echo "~$REAL_USER")

echo "Installing fancurve for user: $REAL_USER"

# --- Install dependencies ---
echo "Installing dependencies..."
sudo apt-get update -qq
sudo apt-get install -y -qq python3 python3-tk > /dev/null

# --- Install application files ---
echo "Installing application files to /opt/fancurve..."
sudo mkdir -p /opt/fancurve
sudo cp fancurve.py fancurve-daemon.py ectool /opt/fancurve/
if [ -f fancurve_icon.png ]; then
    sudo cp fancurve_icon.png /opt/fancurve/
fi
sudo chmod +x /opt/fancurve/fancurve.py /opt/fancurve/fancurve-daemon.py /opt/fancurve/ectool

# --- Create symlink ---
echo "Creating symlink /usr/local/bin/fancurve..."
sudo ln -sf /opt/fancurve/fancurve.py /usr/local/bin/fancurve

# --- Sudoers rule for passwordless ectool ---
echo "Setting up sudoers rule for ectool..."
SUDOERS_FILE="/etc/sudoers.d/fancurve"
echo "$REAL_USER ALL=(ALL) NOPASSWD: /opt/fancurve/ectool" | sudo tee "$SUDOERS_FILE" > /dev/null
sudo chmod 440 "$SUDOERS_FILE"

# --- Desktop entry ---
echo "Creating desktop entry..."
sudo tee /usr/share/applications/fancurve.desktop > /dev/null <<EOF
[Desktop Entry]
Name=Fan Curve
Comment=EC fan curve control
Exec=/opt/fancurve/fancurve.py
Icon=/opt/fancurve/fancurve_icon.png
Type=Application
Categories=System;Settings;
Terminal=false
EOF

# --- Default config ---
CONFIG_DIR="$REAL_HOME/.config/fancurve"
CONFIG_FILE="$CONFIG_DIR/fancurve.json"
if [ ! -f "$CONFIG_FILE" ]; then
    echo "Creating default config..."
    sudo -u "$REAL_USER" mkdir -p "$CONFIG_DIR"
    sudo -u "$REAL_USER" tee "$CONFIG_FILE" > /dev/null <<'EOF'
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
EOF
fi

# --- Systemd daemon service (system-level, runs as root for ectool access) ---
echo "Setting up fan curve daemon service..."
sudo tee /etc/systemd/system/fancurve-daemon.service > /dev/null <<EOF
[Unit]
Description=Fan Curve Daemon
After=multi-user.target

[Service]
Type=simple
Environment=HOME=$REAL_HOME
ExecStart=/opt/fancurve/fancurve-daemon.py
ExecReload=/bin/kill -HUP \$MAINPID
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable fancurve-daemon.service
sudo systemctl start fancurve-daemon.service

# --- Sleep/wake hook ---
echo "Installing sleep/wake hook..."
sudo tee /usr/lib/systemd/system-sleep/fancurve > /dev/null <<'SLEEPEOF'
#!/bin/bash
# Fan curve sleep/wake hook
# On wake, signal the daemon to re-read temp and apply curve

case "$1" in
    post)
        # After wake: signal daemon to reload and apply
        systemctl reload fancurve-daemon.service 2>/dev/null || true
        ;;
esac
SLEEPEOF
sudo chmod +x /usr/lib/systemd/system-sleep/fancurve

echo ""
echo "Installation complete!"
echo ""
echo "Usage:"
echo "  fancurve              Launch GUI"
echo "  fancurve --status     Show current temp, RPM, and curve"
echo "  fancurve --preset balanced   Apply a preset curve"
echo "  fancurve --auto       Return to EC automatic fan control"
echo ""
echo "The daemon is running and will adjust fan speed automatically."
echo "Edit the curve in the GUI or config at: $CONFIG_FILE"
echo "Reload daemon config: sudo systemctl reload fancurve-daemon"
