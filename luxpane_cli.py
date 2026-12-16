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


def _find_xr_monitor(iface: dbus.Interface, vendor_filter: str = "") -> dict | None:
    mons = json.loads(str(iface.GetAllMonitorsJson(False)))
    for m in mons:
        if m.get("backend") == "xr_glasses" or m.get("supports_xr") or m.get("supports_rayneo"):
            if not vendor_filter or str(m.get("xr_vendor", "")).lower() == vendor_filter:
                return m
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="LuxPane D-Bus CLI (scenes, ambient mode, lock auto-off, accessories, XR glasses).")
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

    p_xr = sub.add_parser("xr", aliases=["rayneo"], help="Control connected XR glasses (RayNeo / XREAL / VITURE / Rokid)")
    p_xr.add_argument("--vendor", default="", help="Optional vendor filter (rayneo, xreal, viture, rokid)")
    xr_sub = p_xr.add_subparsers(dest="xr_cmd", required=True)
    xr_sub.add_parser("status", help="Print XR glasses display state JSON")
    p_xr_bri = xr_sub.add_parser("brightness", help="Set brightness (0..100)")
    p_xr_bri.add_argument("value", type=int)
    p_xr_pwr = xr_sub.add_parser("power", help="Enable or disable glasses DisplayPort output")
    p_xr_pwr.add_argument("state", choices=["on", "off"])
    p_xr_sbs = xr_sub.add_parser("sbs", help="Switch 3D SBS (on) or 2D (off)")
    p_xr_sbs.add_argument("state", choices=["on", "off"])
    p_xr_hz = xr_sub.add_parser("refresh", help="Switch panel refresh rate (60 or 120 Hz)")
    p_xr_hz.add_argument("hz", type=int, choices=[60, 120])
    p_xr_vol = xr_sub.add_parser("volume", help="Set hardware audio volume (0..100)")
    p_xr_vol.add_argument("value", type=int)
    p_xr_am = xr_sub.add_parser("audio-mode", help="Set audio mode (standard, whisper, spatial)")
    p_xr_am.add_argument("mode", choices=["standard", "whisper", "spatial"])
    p_xr_wear = xr_sub.add_parser("wear-sensor", help="Enable or disable proximity auto-sleep sensor")
    p_xr_wear.add_argument("state", choices=["on", "off"])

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
    if args.cmd in ("xr", "rayneo"):
        vfilter = args.vendor.lower() or ("rayneo" if args.cmd == "rayneo" else "")
        mon = _find_xr_monitor(iface, vendor_filter=vfilter)
        if not mon:
            print("No connected XR glasses found.", file=sys.stderr)
            return 1
        mid = str(mon["id"])
        if args.xr_cmd == "status":
            print(json.dumps(mon, indent=2))
            return 0
        if args.xr_cmd == "brightness":
            err = str(iface.SetMonitorProperty(mid, "brightness", max(0, min(100, args.value))))
        elif args.xr_cmd == "power":
            err = str(iface.SetMonitorProperty(mid, "power", 1 if args.state == "on" else 0))
        elif args.xr_cmd == "sbs":
            err = str(iface.SetMonitorProperty(mid, "sbs", 1 if args.state == "on" else 0))
        elif args.xr_cmd == "refresh":
            err = str(iface.SetMonitorProperty(mid, "refresh_hz", int(args.hz)))
        elif args.xr_cmd == "volume":
            err = str(iface.SetMonitorProperty(mid, "volume", max(0, min(100, args.value))))
        elif args.xr_cmd == "audio-mode":
            am_map = {"standard": 0, "whisper": 1, "spatial": 2}
            err = str(iface.SetMonitorProperty(mid, "audio_mode", am_map[args.mode]))
        elif args.xr_cmd == "wear-sensor":
            err = str(iface.SetMonitorProperty(mid, "wear_sensor", 1 if args.state == "on" else 0))
        else:
            err = ""
        if err:
            print(err, file=sys.stderr)
            return 1
        print(f"{mon.get('name', 'XR Glasses')}: {args.xr_cmd} updated")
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
