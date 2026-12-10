#!/usr/bin/env python3
"""
Waybar custom module status & action helper for Hyprland, Sway, Niri, and River.

Usage in Waybar `custom/lg-rgb`:
- `exec`:            `waybar_module.py`          -> prints Waybar JSON status line
- `on-click`:        `rgb_control_ui.py --toggle` -> opens/closes floating control popover
- `on-click-middle`: `waybar_module.py --toggle-power`
- `on-click-right`:  `waybar_module.py --toggle-fade`
- `on-scroll-up`:    `waybar_module.py --bri-up`
- `on-scroll-down`:  `waybar_module.py --bri-down`
"""

from __future__ import annotations

import argparse
import json
import sys

import dbus

BUS_NAME = "com.local.LGUltraGearRGB"
OBJ_PATH = "/com/local/LGUltraGearRGB"
IFACE_NAME = "com.local.LGUltraGearRGB"


def get_iface() -> dbus.Interface:
    bus = dbus.SessionBus()
    obj = bus.get_object(BUS_NAME, OBJ_PATH)
    return dbus.Interface(obj, IFACE_NAME)


def print_status() -> int:
    try:
        iface = get_iface()
        st = json.loads(str(iface.GetStateJson()))
        monitors = json.loads(str(iface.GetAllMonitorsJson(False)))
    except Exception:
        print(json.dumps({"text": "RGB --", "class": "disconnected", "tooltip": "luxpane.service not running"}))
        return 0

    power = bool(st.get("power", False))
    fading = bool(st.get("fading", False))
    hex_col = (st.get("hex") or "00d9ff").upper()
    bri_pct = int(round(float(st.get("brightness", 1.0)) * 100))

    if not power:
        text = "RGB OFF"
        css_class = "off"
    elif fading:
        text = f"RGB FADE {bri_pct}%"
        css_class = "fading"
    else:
        text = f"RGB #{hex_col}"
        css_class = "on"

    lines = [f"Hexagon RGB: {'#' + hex_col if power else 'Off'} ({bri_pct}%)"]
    if st.get("kbd_present"):
        kbd_state = "Synced" if st.get("sync_keyboard") else "Standalone"
        kbd_bri = int(round(float(st.get("kbd_brightness", 0.7)) * 100))
        lines.append(f"{st.get('kbd_name', 'QMK Keyboard')}: {kbd_state} ({kbd_bri}%)")
    for m in monitors:
        if m.get("brightness", -1) >= 0:
            lines.append(f"{m.get('name', 'Display')}: {m['brightness']}%")

    print(
        json.dumps(
            {
                "text": text,
                "alt": css_class,
                "class": css_class,
                "percentage": bri_pct if power else 0,
                "tooltip": "\n".join(lines),
            }
        )
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="LuxPane Waybar status and action helper.")
    parser.add_argument("--toggle-power", action="store_true")
    parser.add_argument("--toggle-fade", action="store_true")
    parser.add_argument("--bri-up", action="store_true", help="Increase all active display brightnesses +4% with OSD")
    parser.add_argument("--bri-down", action="store_true", help="Decrease all active display brightnesses -4% with OSD")
    parser.add_argument("--rgb-bri-up", action="store_true", help="Increase RGB brightness +5%")
    parser.add_argument("--rgb-bri-down", action="store_true", help="Decrease RGB brightness -5%")
    args = parser.parse_args()

    if not (args.toggle_power or args.toggle_fade or args.bri_up or args.bri_down or args.rgb_bri_up or args.rgb_bri_down):
        return print_status()

    try:
        iface = get_iface()
        if args.bri_up or args.bri_down:
            iface.AdjustAllMonitorsBrightness(4 if args.bri_up else -4, True)
            return 0
        st = json.loads(str(iface.GetStateJson()))
        if args.toggle_power:
            iface.SetPower(not bool(st.get("power", True)))
        elif args.toggle_fade:
            iface.SetFade(not bool(st.get("fading", False)), float(st.get("period", 15.0)), float(st.get("brightness", 1.0)))
        elif args.rgb_bri_up or args.rgb_bri_down:
            step = 0.05 if args.rgb_bri_up else -0.05
            new_bri = max(0.02, min(1.0, float(st.get("brightness", 1.0)) + step))
            if st.get("fading"):
                iface.SetFade(True, float(st.get("period", 15.0)), new_bri)
            else:
                iface.SetHSV(float(st.get("hue", 190.0)), float(st.get("saturation", 1.0)), new_bri)
    except Exception as e:
        print(f"Waybar action failed: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
