#!/usr/bin/env python3
"""
Command-line client for the LuxPane session D-Bus daemon.

Useful for desktop hotkeys (KDE Shortcuts, GNOME, Hyprland/Sway keybinds),
shell scripts, and Home Assistant automations.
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


def main() -> int:
    parser = argparse.ArgumentParser(description="LuxPane D-Bus CLI (scenes, ambient mode, lock auto-off, accessories).")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Print current daemon state JSON")

    p_scene = sub.add_parser("scene", help="Apply a scene preset (e.g., day, night, dark, focus)")
    p_scene.add_argument("name", help="Scene id")

    p_save = sub.add_parser("save-scene", help="Save current state as a named scene preset")
    p_save.add_argument("name", help="Scene id (e.g., movie)")
    p_save.add_argument("--label", default="", help="Display label for UI button")

    p_amb = sub.add_parser("ambient", help="Control Wayland PipeWire Ambient Mode")
    p_amb.add_argument("state", choices=["on", "off", "toggle"])

    p_lock = sub.add_parser("lock-auto-off", help="Enable/disable automatic LED off on screen lock")
    p_lock.add_argument("state", choices=["on", "off"])

    p_bri = sub.add_parser("brightness", help="Adjust or set all active displays brightness (e.g. +5, -5, 60)")
    p_bri.add_argument("value", help="Relative delta (+5, -5) or absolute percentage (0..100)")
    p_bri.add_argument("--no-osd", action="store_true", help="Suppress desktop brightness OSD")

    p_wtv = sub.add_parser("wake-tv", help="Wake a configured Smart TV via Wake-on-LAN (resolves MAC from IP/ARP)")
    p_wtv.add_argument("ip", help="TV LAN IP address (e.g. 192.168.68.70)")
    p_wtv.add_argument("--mac", default="", help="Optional MAC address override (AA:BB:CC:DD:EE:FF)")

    sub.add_parser("accessories", help="List configured WLED / Home Assistant accessories")
    sub.add_parser("reload-accessories", help="Reload ~/.config/luxpane/accessories.json")

    args = parser.parse_args()
    iface = get_iface()

    if args.cmd == "status":
        print(json.dumps(json.loads(str(iface.GetStateJson())), indent=2))
        return 0
    if args.cmd == "scene":
        err = str(iface.ApplyScene(args.name))
        if err:
            print(err, file=sys.stderr)
            return 1
        print(f"Applied scene '{args.name}'")
        return 0
    if args.cmd == "save-scene":
        err = str(iface.SaveScene(args.name, args.label or args.name.title()))
        if err:
            print(err, file=sys.stderr)
            return 1
        print(f"Saved scene '{args.name}'")
        return 0
    if args.cmd == "ambient":
        if args.state == "toggle":
            st = json.loads(str(iface.GetStateJson()))
            want = not bool(st.get("ambient", False))
        else:
            want = args.state == "on"
        err = str(iface.SetAmbient(want))
        if err:
            print(err, file=sys.stderr)
            return 1
        print(f"Ambient mode {'enabled' if want else 'disabled'}")
        return 0
    if args.cmd == "lock-auto-off":
        want = args.state == "on"
        iface.SetAutoOffOnLock(want)
        print(f"Lock-screen auto-off {'enabled' if want else 'disabled'}")
        return 0
    if args.cmd == "brightness":
        raw = str(args.value).strip().rstrip("%")
        show_osd = not bool(args.no_osd)
        if raw.startswith(("+", "-")):
            res = json.loads(str(iface.AdjustAllMonitorsBrightness(int(raw), show_osd)))
        else:
            res = json.loads(str(iface.SetAllMonitorsBrightness(int(raw), show_osd)))
        print(json.dumps(res, indent=2))
        return 0
    if args.cmd == "wake-tv":
        print(str(iface.WakeTV(args.ip, args.mac)))
        return 0
    if args.cmd == "accessories":
        print(json.dumps(json.loads(str(iface.GetAccessoriesJson())), indent=2))
        return 0
    if args.cmd == "reload-accessories":
        print(json.dumps(json.loads(str(iface.ReloadAccessories())), indent=2))
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
