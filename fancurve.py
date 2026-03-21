#!/usr/bin/env python3

import argparse
import json
import os
import subprocess
import sys
import math
import tkinter as tk
from tkinter import messagebox

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_LOCAL_ECTOOL = os.path.join(_SCRIPT_DIR, "ectool")
ECTOOL = _LOCAL_ECTOOL if os.path.exists(_LOCAL_ECTOOL) else "/opt/fancurve/ectool"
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

# Detect whether we need sudo for ectool
_USE_SUDO = os.geteuid() != 0


def load_config():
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
        result = {
            "sensor_id": int(cfg.get("sensor_id", 0)),
            "poll_interval": max(1, int(cfg.get("poll_interval", 3))),
            "curve": curve,
        }
        if "window_width" in cfg and "window_height" in cfg:
            result["window_width"] = int(cfg["window_width"])
            result["window_height"] = int(cfg["window_height"])
        return result
    except (FileNotFoundError, json.JSONDecodeError, KeyError, ValueError):
        return dict(DEFAULT_CONFIG)


def save_config(sensor_id=None, poll_interval=None, curve=None,
                 window_width=None, window_height=None):
    cfg = load_config()
    if sensor_id is not None:
        cfg["sensor_id"] = int(sensor_id)
    if poll_interval is not None:
        cfg["poll_interval"] = max(1, int(poll_interval))
    if curve is not None:
        cfg["curve"] = sorted(curve, key=lambda p: p["temp"])
    if window_width is not None and window_height is not None:
        cfg["window_width"] = int(window_width)
        cfg["window_height"] = int(window_height)
    os.makedirs(CONFIG_DIR, exist_ok=True)
    with open(CONFIG_FILE, "w") as f:
        json.dump(cfg, f, indent=2)


def run_ectool(*args):
    try:
        cmd = ["sudo", ECTOOL] + list(args) if _USE_SUDO else [ECTOOL] + list(args)
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=5,
        )
        return result.stdout.strip(), result.returncode
    except Exception as e:
        return str(e), 1


def check_ectool_access():
    """Verify ectool is accessible. Returns (ok, error_message)."""
    if not os.path.exists(ECTOOL):
        return False, f"ectool not found at {ECTOOL}"
    out, rc = run_ectool("version")
    if rc != 0:
        if _USE_SUDO:
            return False, (
                "Cannot run ectool. Either:\n"
                "  - Run this script as root (sudo fancurve)\n"
                "  - Run install.sh to set up passwordless sudo for ectool\n"
                f"\nectool path: {ECTOOL}"
            )
        return False, f"ectool failed: {out}"
    return True, ""


def get_temp(sensor_id):
    out, rc = run_ectool("temps", str(sensor_id))
    if rc != 0:
        return None
    for line in out.splitlines():
        parts = line.split()
        for part in parts:
            try:
                val = int(part)
                # EC reports in Kelvin, convert to Celsius
                if val > 200:
                    return val - 273
                elif 0 <= val <= 150:
                    return val
            except ValueError:
                continue
    return None


def get_fan_rpm(index=0):
    out, rc = run_ectool("pwmgetfanrpm")
    if rc != 0:
        return None
    # Output format: "Fan 0 RPM: 1124"
    for line in out.splitlines():
        if "RPM" in line.upper() and ":" in line:
            after_colon = line.split(":", 1)[1].strip()
            try:
                return int(after_colon)
            except ValueError:
                continue
    return None


def get_thermal_sensors():
    """Parse 'ectool thermalget' to get sensor names and thresholds.

    Returns a list of dicts, one per sensor:
      {
        "id": 0, "name": "DDR and SOC",
        "warn": 0, "high": 363, "halt": 373, "fan_off": 308, "fan_max": 343,
        "warn_c": None, "high_c": 90, "halt_c": 100, "fan_off_c": 35, "fan_max_c": 70,
      }
    """
    out, rc = run_ectool("thermalget")
    if rc != 0:
        return []
    sensors = []

    def k_to_c(k):
        return k - 273 if k > 0 else None

    for line in out.splitlines():
        line = line.strip()
        # Skip header and footer lines
        if not line or line.startswith("sensor") or line.startswith("("):
            continue
        # Format: "  0        0   363    373    308     343     DDR and SOC"
        parts = line.split()
        if len(parts) < 7:
            continue
        try:
            sid = int(parts[0])
            warn = int(parts[1])
            high = int(parts[2])
            halt = int(parts[3])
            fan_off = int(parts[4])
            fan_max = int(parts[5])
            name = " ".join(parts[6:])
        except (ValueError, IndexError):
            continue
        sensors.append({
            "id": sid, "name": name,
            "warn": warn, "high": high, "halt": halt,
            "fan_off": fan_off, "fan_max": fan_max,
            "warn_c": k_to_c(warn), "high_c": k_to_c(high), "halt_c": k_to_c(halt),
            "fan_off_c": k_to_c(fan_off), "fan_max_c": k_to_c(fan_max),
        })
    return sensors


def c_to_f(c):
    return round(c * 9 / 5 + 32)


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


def set_thermal_thresholds(sensor_id, warn_c=None, high_c=None, halt_c=None,
                           fan_off_c=None, fan_max_c=None):
    """Set EC thermal thresholds via 'ectool thermalset'.

    Usage: thermalset <sensor> <warn> [<high> [<shutdown> [<fan_off> [<fan_max>]]]]
    All values in Kelvin. Pass 0 to disable a threshold.
    """
    # Read current values first so we only change what's requested
    sensors = get_thermal_sensors()
    current = None
    for s in sensors:
        if s["id"] == sensor_id:
            current = s
            break
    if current is None:
        return "Sensor not found", 1

    def c_to_k(c):
        return c + 273 if c is not None and c > 0 else 0

    warn_k = c_to_k(warn_c) if warn_c is not None else current["warn"]
    high_k = c_to_k(high_c) if high_c is not None else current["high"]
    halt_k = c_to_k(halt_c) if halt_c is not None else current["halt"]
    fan_off_k = c_to_k(fan_off_c) if fan_off_c is not None else current["fan_off"]
    fan_max_k = c_to_k(fan_max_c) if fan_max_c is not None else current["fan_max"]

    return run_ectool("thermalset", str(sensor_id),
                      str(warn_k), str(high_k), str(halt_k),
                      str(fan_off_k), str(fan_max_k))


def set_fan_auto():
    run_ectool("autofanctrl", "on")


def apply_fan_curve():
    """Read current temp, interpolate curve, apply fan duty."""
    cfg = load_config()
    temp = get_temp(cfg["sensor_id"])
    if temp is None:
        return None, None
    duty = interpolate_duty(cfg["curve"], temp)
    set_fan_duty(duty)
    return temp, duty


def restore():
    apply_fan_curve()


# --- CLI ---

def run_cli(args):
    if args.auto:
        set_fan_auto()
        print("Fan set to automatic control.")
        return

    if args.duty is not None:
        set_fan_duty(args.duty)
        print(f"Fan duty set to {args.duty}%.")
        return

    if args.sensor is not None:
        save_config(sensor_id=args.sensor)
        print(f"Sensor set to {args.sensor}.")

    if args.interval is not None:
        save_config(poll_interval=args.interval)
        print(f"Poll interval set to {args.interval}s.")

    if args.curve is not None:
        # Parse curve: "35:0,50:25,60:50,70:75,80:100"
        try:
            points = []
            for pair in args.curve.split(","):
                t, d = pair.strip().split(":")
                points.append({"temp": int(t), "duty": max(0, min(100, int(d)))})
            if len(points) < 2:
                print("Error: curve needs at least 2 points.", file=sys.stderr)
                sys.exit(1)
            save_config(curve=points)
            print(f"Fan curve set with {len(points)} points.")
        except (ValueError, IndexError):
            print("Error: curve format is 'TEMP:DUTY,TEMP:DUTY,...'", file=sys.stderr)
            sys.exit(1)

    if args.status:
        cfg = load_config()
        sensors = get_thermal_sensors()
        sensor_by_id = {s["id"]: s for s in sensors}
        s = sensor_by_id.get(cfg["sensor_id"])
        sensor_name = s["name"] if s else f"Sensor {cfg['sensor_id']}"
        temp = get_temp(cfg["sensor_id"])
        rpm = get_fan_rpm()
        print(f"Sensor:  {cfg['sensor_id']} ({sensor_name})")
        if temp is not None:
            print(f"Temp:    {temp}°C / {c_to_f(temp)}°F")
        else:
            print("Temp:    N/A")
        print(f"Fan RPM: {rpm}" if rpm is not None else "Fan RPM: N/A")
        if s:
            thresholds = []
            for label, key in [("fan_off", "fan_off_c"), ("fan_max", "fan_max_c"),
                               ("warn", "warn_c"), ("high", "high_c"), ("halt", "halt_c")]:
                tc = s.get(key)
                if tc is not None:
                    thresholds.append(f"{label}={tc}°C/{c_to_f(tc)}°F")
            if thresholds:
                print(f"EC thresholds: {', '.join(thresholds)}")
        print("Curve:   " + ", ".join(f"{p['temp']}°C->{p['duty']}%" for p in cfg["curve"]))
        print("\nAll sensors:")
        for si in sensors:
            t = get_temp(si["id"])
            if t is not None:
                print(f"  {si['id']}: {si['name']:20s}  {t}°C / {c_to_f(t)}°F")
            else:
                print(f"  {si['id']}: {si['name']:20s}  N/A")

    if args.restore:
        temp, duty = apply_fan_curve()
        if temp is not None:
            print(f"Applied: {temp}°C → {duty}% duty")
        else:
            print("Could not read temperature.", file=sys.stderr)

    if args.preset:
        presets = {
            "silent":      [{"temp": 40, "duty": 0}, {"temp": 55, "duty": 15}, {"temp": 70, "duty": 40}, {"temp": 85, "duty": 70}, {"temp": 95, "duty": 100}],
            "balanced":    [{"temp": 35, "duty": 0}, {"temp": 50, "duty": 25}, {"temp": 60, "duty": 50}, {"temp": 70, "duty": 75}, {"temp": 80, "duty": 100}],
            "performance": [{"temp": 30, "duty": 25}, {"temp": 40, "duty": 50}, {"temp": 50, "duty": 75}, {"temp": 60, "duty": 100}],
        }
        name = args.preset.lower()
        if name not in presets:
            print(f"Unknown preset. Available: {', '.join(presets.keys())}", file=sys.stderr)
            sys.exit(1)
        save_config(curve=presets[name])
        print(f"Applied '{name}' preset.")

    if args.thresholds:
        # Parse: "warn=0,high=90,halt=100,fan_off=35,fan_max=70" (values in °C)
        cfg = load_config()
        sid = args.sensor if args.sensor is not None else cfg["sensor_id"]
        try:
            vals = {}
            for pair in args.thresholds.split(","):
                k, v = pair.strip().split("=")
                k = k.strip().lower()
                if k not in ("warn", "high", "halt", "fan_off", "fan_max"):
                    print(f"Unknown threshold '{k}'. Use: warn, high, halt, fan_off, fan_max",
                          file=sys.stderr)
                    sys.exit(1)
                vals[k] = int(v.strip())
            out, rc = set_thermal_thresholds(
                sid,
                warn_c=vals.get("warn"),
                high_c=vals.get("high"),
                halt_c=vals.get("halt"),
                fan_off_c=vals.get("fan_off"),
                fan_max_c=vals.get("fan_max"),
            )
            if rc != 0:
                print(f"Error setting thresholds: {out}", file=sys.stderr)
                sys.exit(1)
            print(f"Thresholds updated for sensor {sid}.")
        except (ValueError, IndexError):
            print("Error: format is 'key=value,key=value,...' (e.g. fan_off=35,fan_max=70)",
                  file=sys.stderr)
            sys.exit(1)


# --- GUI ---

TEMP_MIN = 20
TEMP_MAX = 100
DUTY_MIN = 0
DUTY_MAX = 100
BG_COLOR = "#2b2b2b"
GRID_COLOR = "#404040"
LINE_COLOR = "#00aaff"
POINT_COLOR = "#ff6600"
POINT_RADIUS = 8
TEXT_COLOR = "#cccccc"
MIN_CANVAS_W = 500
MIN_CANVAS_H = 400
MARGIN_L = 50
MARGIN_R = 20
MARGIN_T = 30
MARGIN_B = 40


def run_gui():
    cfg = load_config()
    curve = list(cfg["curve"])

    # Check ectool access before building GUI
    ok, err = check_ectool_access()
    if not ok:
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror("Fan Curve - ectool error", err)
        root.destroy()
        sys.exit(1)

    root = tk.Tk(className="fancurve")
    root.title("Fan Curve")
    root.configure(bg=BG_COLOR)
    root.minsize(620, 580)
    if "window_width" in cfg and "window_height" in cfg:
        root.geometry(f"{cfg['window_width']}x{cfg['window_height']}")

    try:
        icon_path = os.path.join(_SCRIPT_DIR, "fancurve_icon.png")
        if os.path.exists(icon_path):
            icon = tk.PhotoImage(file=icon_path)
            root.iconphoto(True, icon)
    except Exception:
        pass

    dragging_idx = [None]
    status_var = tk.StringVar(value="")
    update_job = [None]
    canvas_size = [MIN_CANVAS_W, MIN_CANVAS_H]
    # Fixed aspect ratio: temp range (80) / duty range (100)
    PLOT_ASPECT = (TEMP_MAX - TEMP_MIN) / (DUTY_MAX - DUTY_MIN)

    def _plot_dims():
        """Return (w, h, offset_x, offset_y) for aspect-ratio-constrained plot area."""
        max_w = canvas_size[0] - MARGIN_L - MARGIN_R
        max_h = canvas_size[1] - MARGIN_T - MARGIN_B
        if max_w / max_h > PLOT_ASPECT:
            h = max_h
            w = h * PLOT_ASPECT
        else:
            w = max_w
            h = w / PLOT_ASPECT
        ox = (max_w - w) / 2
        oy = (max_h - h) / 2
        return w, h, ox, oy

    def plot_w():
        return _plot_dims()[0]

    def plot_h():
        return _plot_dims()[1]

    def _plot_left():
        return MARGIN_L + _plot_dims()[2]

    def _plot_top():
        return MARGIN_T + _plot_dims()[3]

    def temp_to_x(temp):
        return _plot_left() + (temp - TEMP_MIN) / (TEMP_MAX - TEMP_MIN) * plot_w()

    def x_to_temp(x):
        return TEMP_MIN + (x - _plot_left()) / plot_w() * (TEMP_MAX - TEMP_MIN)

    def duty_to_y(duty):
        return _plot_top() + plot_h() - (duty - DUTY_MIN) / (DUTY_MAX - DUTY_MIN) * plot_h()

    def y_to_duty(y):
        return DUTY_MIN + (_plot_top() + plot_h() - y) / plot_h() * (DUTY_MAX - DUTY_MIN)

    # --- Canvas (resizable) ---
    canvas_frame = tk.Frame(root, bg=BG_COLOR)
    canvas_frame.pack(padx=10, pady=(10, 0), fill="both", expand=True)

    canvas = tk.Canvas(canvas_frame, bg=BG_COLOR, highlightthickness=0)
    canvas.pack(fill="both", expand=True)

    def draw_grid():
        canvas.delete("grid")
        pw, ph = plot_w(), plot_h()
        pl, pt = _plot_left(), _plot_top()
        # Border
        canvas.create_rectangle(pl, pt,
                                pl + pw, pt + ph,
                                outline=GRID_COLOR, tags="grid")
        # Vertical grid + temp labels
        for temp in range(TEMP_MIN, TEMP_MAX + 1, 10):
            x = temp_to_x(temp)
            canvas.create_line(x, pt, x, pt + ph,
                               fill=GRID_COLOR, tags="grid")
            canvas.create_text(x, pt + ph + 15,
                               text=f"{temp}°", fill=TEXT_COLOR,
                               font=("sans-serif", 9), tags="grid")
        # Horizontal grid + duty labels
        for duty in range(DUTY_MIN, DUTY_MAX + 1, 25):
            y = duty_to_y(duty)
            canvas.create_line(pl, y, pl + pw, y,
                               fill=GRID_COLOR, tags="grid")
            canvas.create_text(pl - 8, y,
                               text=f"{duty}%", fill=TEXT_COLOR, anchor="e",
                               font=("sans-serif", 9), tags="grid")
        # Axis labels
        canvas.create_text(pl + pw // 2, pt + ph + 35,
                           text="Temperature (°C)", fill=TEXT_COLOR,
                           font=("sans-serif", 10), tags="grid")
        canvas.create_text(12, pt + ph // 2,
                           text="Fan Duty %", fill=TEXT_COLOR, angle=90,
                           font=("sans-serif", 10), tags="grid")

    def draw_curve():
        canvas.delete("curve")
        canvas.delete("point")
        if len(curve) < 2:
            return
        # Filled area under curve
        coords = [(temp_to_x(curve[0]["temp"]), duty_to_y(0))]
        for p in curve:
            coords.append((temp_to_x(p["temp"]), duty_to_y(p["duty"])))
        coords.append((temp_to_x(curve[-1]["temp"]), duty_to_y(0)))
        flat = [c for xy in coords for c in xy]
        canvas.create_polygon(flat, fill="#003355", outline="", tags="curve")
        # Line segments
        for i in range(len(curve) - 1):
            x0, y0 = temp_to_x(curve[i]["temp"]), duty_to_y(curve[i]["duty"])
            x1, y1 = temp_to_x(curve[i+1]["temp"]), duty_to_y(curve[i+1]["duty"])
            canvas.create_line(x0, y0, x1, y1, fill=LINE_COLOR, width=2, tags="curve")
        # Points with labels
        r = POINT_RADIUS
        for i, p in enumerate(curve):
            x, y = temp_to_x(p["temp"]), duty_to_y(p["duty"])
            canvas.create_oval(x - r, y - r, x + r, y + r,
                               fill=POINT_COLOR, outline="#ffaa44",
                               width=2, tags=("point", f"pt_{i}"))
            canvas.create_text(x, y - r - 12,
                               text=f"{p['temp']}°C  {p['duty']}%",
                               fill=TEXT_COLOR, font=("sans-serif", 9),
                               tags="point")

    def draw_threshold_markers():
        canvas.delete("threshold")
        s = sensor_by_id.get(cfg["sensor_id"])
        if not s:
            return
        markers = [
            ("fan_off_c", "#44aa44", "fan_off"),
            ("fan_max_c", "#aaaa44", "fan_max"),
            ("warn_c",    "#aa8844", "warn"),
            ("high_c",    "#cc6644", "high"),
            ("halt_c",    "#cc4444", "halt"),
        ]
        label_y_offset = 0
        pt = _plot_top()
        for key, color, label in markers:
            temp_c = s.get(key)
            if temp_c is not None and TEMP_MIN <= temp_c <= TEMP_MAX:
                x = temp_to_x(temp_c)
                canvas.create_line(x, pt, x, pt + plot_h(),
                                   fill=color, width=1, dash=(2, 4),
                                   tags="threshold")
                canvas.create_text(x + 2, pt + 4 + label_y_offset,
                                   text=f"{label} {temp_c}°", anchor="nw",
                                   fill=color, font=("sans-serif", 7),
                                   tags="threshold")
                label_y_offset = (label_y_offset + 12) % 60

    def draw_current_temp():
        canvas.delete("current")
        temp = get_temp(cfg["sensor_id"])
        if temp is not None:
            x = temp_to_x(temp)
            pt = _plot_top()
            canvas.create_line(x, pt, x, pt + plot_h(),
                               fill="#ff4444", width=1, dash=(4, 4),
                               tags="current")
            duty = interpolate_duty(curve, temp)
            y = duty_to_y(duty)
            canvas.create_oval(x - 5, y - 5, x + 5, y + 5,
                               fill="#ff4444", outline="", tags="current")
            rpm = get_fan_rpm()
            rpm_str = f"  RPM: {rpm}" if rpm is not None else ""
            temp_f = c_to_f(temp)
            status_var.set(f"Temp: {temp}°C / {temp_f}°F  Duty: {duty}%{rpm_str}")

    def redraw_all():
        draw_grid()
        draw_curve()
        draw_threshold_markers()
        draw_current_temp()

    def on_canvas_resize(event):
        if event.width > 50 and event.height > 50:
            canvas_size[0] = event.width
            canvas_size[1] = event.height
            redraw_all()

    canvas.bind("<Configure>", on_canvas_resize)

    def find_point(x, y):
        for i, p in enumerate(curve):
            px, py = temp_to_x(p["temp"]), duty_to_y(p["duty"])
            if math.hypot(x - px, y - py) <= POINT_RADIUS + 6:
                return i
        return None

    def on_press(event):
        idx = find_point(event.x, event.y)
        if idx is not None:
            dragging_idx[0] = idx

    def on_drag(event):
        idx = dragging_idx[0]
        if idx is None:
            return
        temp = max(TEMP_MIN, min(TEMP_MAX, round(x_to_temp(event.x))))
        duty = max(DUTY_MIN, min(DUTY_MAX, round(y_to_duty(event.y))))
        curve[idx] = {"temp": temp, "duty": duty}
        curve.sort(key=lambda p: p["temp"])
        for i, p in enumerate(curve):
            if p["temp"] == temp and p["duty"] == duty:
                dragging_idx[0] = i
                break
        draw_curve()

    def on_release(event):
        if dragging_idx[0] is not None:
            dragging_idx[0] = None
            save_config(curve=curve)
            apply_fan_curve()
            draw_current_temp()

    def on_double_click(event):
        idx = find_point(event.x, event.y)
        if idx is not None:
            if len(curve) > 2:
                curve.pop(idx)
                save_config(curve=curve)
                apply_fan_curve()
                draw_curve()
                draw_current_temp()
        else:
            temp = max(TEMP_MIN, min(TEMP_MAX, round(x_to_temp(event.x))))
            duty = max(DUTY_MIN, min(DUTY_MAX, round(y_to_duty(event.y))))
            curve.append({"temp": temp, "duty": duty})
            curve.sort(key=lambda p: p["temp"])
            save_config(curve=curve)
            apply_fan_curve()
            draw_curve()
            draw_current_temp()

    canvas.bind("<ButtonPress-1>", on_press)
    canvas.bind("<B1-Motion>", on_drag)
    canvas.bind("<ButtonRelease-1>", on_release)
    canvas.bind("<Double-Button-1>", on_double_click)

    # --- Sensor discovery ---
    thermal_sensors = get_thermal_sensors()
    sensor_by_id = {s["id"]: s for s in thermal_sensors}

    # --- Sensor selector ---
    sensor_frame = tk.Frame(root, bg=BG_COLOR)
    sensor_frame.pack(padx=10, pady=(5, 0), fill="x")

    tk.Label(sensor_frame, text="Sensor:", bg=BG_COLOR, fg=TEXT_COLOR,
             font=("sans-serif", 10)).pack(side="left")

    if thermal_sensors:
        sensor_names = [f"{s['id']}: {s['name']}" for s in thermal_sensors]
    else:
        sensor_names = [f"Sensor {i}" for i in range(4)]

    sensor_var = tk.StringVar()
    initial_idx = 0
    for i, s in enumerate(thermal_sensors):
        if s["id"] == cfg["sensor_id"]:
            initial_idx = i
            break
    sensor_var.set(sensor_names[initial_idx] if sensor_names else "Sensor 0")

    sensor_menu = tk.OptionMenu(sensor_frame, sensor_var, *sensor_names)
    sensor_menu.configure(bg="#3b3b3b", fg=TEXT_COLOR, font=("sans-serif", 10),
                          activebackground="#555555", activeforeground="white",
                          highlightthickness=0)
    sensor_menu["menu"].configure(bg="#3b3b3b", fg=TEXT_COLOR,
                                  font=("sans-serif", 10),
                                  activebackground="#555555",
                                  activeforeground="white")
    sensor_menu.pack(side="left", padx=(5, 10))

    # --- EC Threshold editor ---
    thresh_outer = tk.LabelFrame(root, text="EC Thermal Thresholds (°C)",
                                 bg=BG_COLOR, fg=TEXT_COLOR,
                                 font=("sans-serif", 9), padx=8, pady=4)
    thresh_outer.pack(padx=10, pady=(3, 0), fill="x")

    # Threshold fields: label, key for sensor dict, spinbox var
    threshold_fields = ["fan_off", "fan_max", "warn", "high", "halt"]
    threshold_vars = {}
    threshold_f_labels = {}

    for col, field in enumerate(threshold_fields):
        tk.Label(thresh_outer, text=field, bg=BG_COLOR, fg="#aaaaaa",
                 font=("sans-serif", 8)).grid(row=0, column=col * 2, columnspan=2)

    for col, field in enumerate(threshold_fields):
        var = tk.StringVar(value="0")
        threshold_vars[field] = var
        spin = tk.Spinbox(thresh_outer, from_=0, to=200, width=4,
                          textvariable=var,
                          bg="#3b3b3b", fg=TEXT_COLOR, font=("sans-serif", 9),
                          buttonbackground="#555555")
        spin.grid(row=1, column=col * 2, padx=(4, 0), pady=2)
        f_label = tk.Label(thresh_outer, text="", bg=BG_COLOR, fg="#777777",
                           font=("sans-serif", 8))
        f_label.grid(row=1, column=col * 2 + 1, padx=(0, 4), sticky="w")
        threshold_f_labels[field] = f_label

    def update_f_labels():
        for field in threshold_fields:
            try:
                val = int(threshold_vars[field].get())
                if val > 0:
                    threshold_f_labels[field].config(text=f"{c_to_f(val)}°F")
                else:
                    threshold_f_labels[field].config(text="off")
            except ValueError:
                threshold_f_labels[field].config(text="")

    def load_thresholds_into_gui():
        s = sensor_by_id.get(cfg["sensor_id"])
        if not s:
            for field in threshold_fields:
                threshold_vars[field].set("0")
            update_f_labels()
            return
        for field in threshold_fields:
            c_val = s.get(f"{field}_c")
            threshold_vars[field].set(str(c_val) if c_val is not None else "0")
        update_f_labels()

    def on_apply_thresholds():
        vals = {}
        for field in threshold_fields:
            try:
                v = int(threshold_vars[field].get())
                vals[field] = v
            except ValueError:
                pass
        out, rc = set_thermal_thresholds(
            cfg["sensor_id"],
            warn_c=vals.get("warn"),
            high_c=vals.get("high"),
            halt_c=vals.get("halt"),
            fan_off_c=vals.get("fan_off"),
            fan_max_c=vals.get("fan_max"),
        )
        if rc != 0:
            status_var.set(f"Error setting thresholds: {out}")
            return
        # Re-read sensors to update local state
        nonlocal thermal_sensors, sensor_by_id
        thermal_sensors = get_thermal_sensors()
        sensor_by_id = {s["id"]: s for s in thermal_sensors}
        load_thresholds_into_gui()
        draw_threshold_markers()
        status_var.set("EC thresholds updated")

    # Track spinbox changes for live °F update
    for field in threshold_fields:
        threshold_vars[field].trace_add("write", lambda *_, f=field: update_f_labels())

    tk.Button(thresh_outer, text="Apply", width=6,
              bg="#3b5b3b", fg=TEXT_COLOR, font=("sans-serif", 9),
              activebackground="#558855", activeforeground="white",
              command=on_apply_thresholds).grid(row=1, column=len(threshold_fields) * 2,
                                                padx=(8, 0), pady=2)

    def update_threshold_display():
        load_thresholds_into_gui()
        draw_threshold_markers()

    def on_sensor_change(*_):
        selected = sensor_var.get()
        try:
            sid = int(selected.split(":")[0].strip())
        except (ValueError, IndexError):
            sid = 0
        cfg["sensor_id"] = sid
        save_config(sensor_id=sid)
        update_threshold_display()
        draw_current_temp()

    sensor_var.trace_add("write", on_sensor_change)

    # --- Controls row ---
    ctrl_frame = tk.Frame(root, bg=BG_COLOR)
    ctrl_frame.pack(padx=10, pady=(2, 5), fill="x")

    tk.Label(ctrl_frame, text="Poll (s):", bg=BG_COLOR, fg=TEXT_COLOR,
             font=("sans-serif", 10)).pack(side="left")
    interval_var = tk.IntVar(value=cfg["poll_interval"])

    def on_interval_change(*_):
        cfg["poll_interval"] = max(1, interval_var.get())
        save_config(poll_interval=cfg["poll_interval"])

    interval_spin = tk.Spinbox(ctrl_frame, from_=1, to=30, width=4,
                               textvariable=interval_var, command=on_interval_change,
                               bg="#3b3b3b", fg=TEXT_COLOR, font=("sans-serif", 10),
                               buttonbackground="#555555")
    interval_spin.pack(side="left", padx=(5, 0))

    # Preset buttons
    preset_frame = tk.Frame(root, bg=BG_COLOR)
    preset_frame.pack(padx=10, pady=5, fill="x")

    presets = {
        "Silent":      [{"temp": 40, "duty": 0}, {"temp": 55, "duty": 15}, {"temp": 70, "duty": 40}, {"temp": 85, "duty": 70}, {"temp": 95, "duty": 100}],
        "Balanced":    [{"temp": 35, "duty": 0}, {"temp": 50, "duty": 25}, {"temp": 60, "duty": 50}, {"temp": 70, "duty": 75}, {"temp": 80, "duty": 100}],
        "Performance": [{"temp": 30, "duty": 25}, {"temp": 40, "duty": 50}, {"temp": 50, "duty": 75}, {"temp": 60, "duty": 100}],
    }

    def apply_preset(name):
        curve.clear()
        curve.extend(presets[name])
        save_config(curve=curve)
        apply_fan_curve()
        draw_curve()
        draw_current_temp()

    for i, (name, _) in enumerate(presets.items()):
        tk.Button(preset_frame, text=name, width=12,
                  bg="#3b3b3b", fg=TEXT_COLOR, font=("sans-serif", 10),
                  activebackground="#555555", activeforeground="white",
                  command=lambda n=name: apply_preset(n)).grid(row=0, column=i, padx=3)

    def on_auto():
        set_fan_auto()
        status_var.set("Fan set to automatic (EC control)")

    tk.Button(preset_frame, text="Auto (EC)", width=12,
              bg="#3b5b3b", fg=TEXT_COLOR, font=("sans-serif", 10),
              activebackground="#558855", activeforeground="white",
              command=on_auto).grid(row=0, column=len(presets), padx=3)

    # Status bar
    status_label = tk.Label(root, textvariable=status_var, bg=BG_COLOR,
                            fg="#88ccff", font=("sans-serif", 11), anchor="w")
    status_label.pack(padx=10, pady=(0, 3), fill="x")

    # Hint label
    tk.Label(root, text="Drag points to adjust  |  Double-click to add/remove points",
             bg=BG_COLOR, fg="#666666", font=("sans-serif", 9)).pack(pady=(0, 8))

    # --- Periodic update ---
    def periodic_update():
        draw_current_temp()
        interval_ms = cfg["poll_interval"] * 1000
        update_job[0] = root.after(interval_ms, periodic_update)

    # Initial draw happens via <Configure> event on canvas
    update_threshold_display()
    update_job[0] = root.after(cfg["poll_interval"] * 1000, periodic_update)

    def on_close():
        save_config(window_width=root.winfo_width(), window_height=root.winfo_height())
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    root.mainloop()


# --- Main ---

def main():
    parser = argparse.ArgumentParser(
        description="Fan curve control via ectool",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Examples:\n"
               "  fancurve                                    Launch GUI\n"
               "  fancurve --status                            Show current status\n"
               "  fancurve --preset balanced                   Apply a preset curve\n"
               "  fancurve --curve 35:0,50:25,80:100           Set custom curve\n"
               "  fancurve --duty 50                           Force fan to 50%%\n"
               "  fancurve --auto                              Return to EC auto control\n"
               "  fancurve --restore                           Apply curve for current temp\n"
               "  fancurve --thresholds fan_off=35,fan_max=70  Set EC thresholds (°C)\n"
               "  fancurve --sensor 1 --thresholds high=90     Set thresholds on sensor 1\n",
    )
    parser.add_argument("--sensor", type=int, metavar="ID",
                        help="Set temperature sensor ID (0-15)")
    parser.add_argument("--interval", type=int, metavar="SEC",
                        help="Set poll interval in seconds")
    parser.add_argument("--curve", type=str, metavar="T:D,...",
                        help="Set fan curve as TEMP:DUTY pairs (e.g. 35:0,50:25,80:100)")
    parser.add_argument("--preset", type=str, metavar="NAME",
                        help="Apply a preset curve (silent, balanced, performance)")
    parser.add_argument("--duty", type=int, metavar="PCT",
                        help="Force fan to a fixed duty percent (0-100)")
    parser.add_argument("--auto", action="store_true",
                        help="Return fan to EC automatic control")
    parser.add_argument("--status", action="store_true",
                        help="Show current temperature, fan RPM, and curve")
    parser.add_argument("--restore", action="store_true",
                        help="Read current temp and apply fan curve (used by daemon)")
    parser.add_argument("--thresholds", type=str, metavar="K=V,...",
                        help="Set EC thermal thresholds in °C (e.g. fan_off=35,fan_max=70,high=90,halt=100,warn=0)")

    args = parser.parse_args()
    has_cli = any([args.sensor is not None, args.interval is not None,
                   args.curve, args.preset, args.duty is not None,
                   args.auto, args.status, args.restore, args.thresholds])
    if has_cli:
        run_cli(args)
    else:
        run_gui()


if __name__ == "__main__":
    main()
