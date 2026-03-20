#!/usr/bin/env python3
"""
Fan curve daemon - monitors temperature and adjusts fan speed.

Runs as a systemd service, polling the EC temperature sensor at a
configurable interval and setting fan duty based on the saved curve.

Reloads config on SIGHUP.
"""

import json
import os
import signal
import subprocess
import sys
import time

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_LOCAL_ECTOOL = os.path.join(_SCRIPT_DIR, "ectool")
ECTOOL = _LOCAL_ECTOOL if os.path.exists(_LOCAL_ECTOOL) else "/opt/fancurve/ectool"
_USE_SUDO = os.geteuid() != 0
CONFIG_DIR = os.path.expanduser("~/.config/fancurve")
CONFIG_FILE = os.path.join(CONFIG_DIR, "fancurve.json")

DEFAULT_CURVE = [
    {"temp": 35, "duty": 0},
    {"temp": 50, "duty": 25},
    {"temp": 60, "duty": 50},
    {"temp": 70, "duty": 75},
    {"temp": 80, "duty": 100},
]

DEFAULT_CONFIG = {
    "sensor_id": 0,
    "poll_interval": 3,
    "curve": DEFAULT_CURVE,
}

config = dict(DEFAULT_CONFIG)


def load_config():
    global config
    try:
        with open(CONFIG_FILE, "r") as f:
            cfg = json.load(f)
        curve = cfg.get("curve", DEFAULT_CURVE)
        if not curve or not isinstance(curve, list):
            curve = DEFAULT_CURVE
        for point in curve:
            point["temp"] = int(point["temp"])
            point["duty"] = max(0, min(100, int(point["duty"])))
        curve.sort(key=lambda p: p["temp"])
        config = {
            "sensor_id": int(cfg.get("sensor_id", 0)),
            "poll_interval": max(1, int(cfg.get("poll_interval", 3))),
            "curve": curve,
        }
    except (FileNotFoundError, json.JSONDecodeError, KeyError, ValueError) as e:
        print(f"Config load error: {e}, using defaults", file=sys.stderr)
        config = dict(DEFAULT_CONFIG)


def run_ectool(*args):
    try:
        cmd = ["sudo", ECTOOL] + list(args) if _USE_SUDO else [ECTOOL] + list(args)
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=5,
        )
        return result.stdout.strip(), result.returncode
    except Exception as e:
        return str(e), 1


def get_temp(sensor_id):
    out, rc = run_ectool("temps", str(sensor_id))
    if rc != 0:
        return None
    for line in out.splitlines():
        parts = line.split()
        for part in parts:
            try:
                val = int(part)
                if val > 200:
                    return val - 273
                elif 0 <= val <= 150:
                    return val
            except ValueError:
                continue
    return None


def interpolate_duty(curve, temp):
    if not curve:
        return 0
    if temp <= curve[0]["temp"]:
        return curve[0]["duty"]
    if temp >= curve[-1]["temp"]:
        return curve[-1]["duty"]
    for i in range(len(curve) - 1):
        t0, d0 = curve[i]["temp"], curve[i]["duty"]
        t1, d1 = curve[i + 1]["temp"], curve[i + 1]["duty"]
        if t0 <= temp <= t1:
            if t1 == t0:
                return d1
            ratio = (temp - t0) / (t1 - t0)
            return int(d0 + ratio * (d1 - d0))
    return curve[-1]["duty"]


def set_fan_duty(percent):
    percent = max(0, min(100, int(percent)))
    run_ectool("fanduty", str(percent))


def on_sighup(signum, frame):
    print("SIGHUP received, reloading config...", file=sys.stderr)
    load_config()
    print(f"Config reloaded: sensor={config['sensor_id']}, "
          f"interval={config['poll_interval']}s, "
          f"curve={len(config['curve'])} points", file=sys.stderr)


def main():
    signal.signal(signal.SIGHUP, on_sighup)
    load_config()
    print(f"Fan curve daemon started: sensor={config['sensor_id']}, "
          f"interval={config['poll_interval']}s, "
          f"curve={len(config['curve'])} points", file=sys.stderr)

    last_duty = None
    while True:
        try:
            temp = get_temp(config["sensor_id"])
            if temp is not None:
                duty = interpolate_duty(config["curve"], temp)
                # Only update if duty changed to reduce ectool calls
                if duty != last_duty:
                    set_fan_duty(duty)
                    last_duty = duty
                    print(f"Temp: {temp}°C → Duty: {duty}%", file=sys.stderr)
            else:
                print("Could not read temperature", file=sys.stderr)
        except Exception as e:
            print(f"Error in poll loop: {e}", file=sys.stderr)

        time.sleep(config["poll_interval"])


if __name__ == "__main__":
    main()
