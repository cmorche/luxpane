#!/usr/bin/env python3
"""
Unified multi-backend monitor discovery and control engine for Linux desktops.

Supported backends (selected automatically per monitor in capability priority order):
1. ddcutil (/dev/i2c-N):
   - Works with any standard VESA DDC/CI monitor over DisplayPort, HDMI, or USB-C.
   - Uses batched `ddcutil getvcp --terse` queries for fast multi-register reads.
   - Exposes Brightness (0x10), Contrast (0x12), Color Preset (0x14), Input Source (0x60),
     Audio Volume (0x62), Audio Mute (0x8D), Usage Hours (0xC0), and Standby (0xD6).
2. lg_usb_ddc (/dev/hidrawX, VID 0x043E Usage Page 0xFF00):
   - Tunnels standard MCCS DDC/CI over USB HID-I2C on LG UltraGear / UltraFine monitors.
   - Works even when DisplayPort MST hubs or Thunderbolt docks block DDC/CI over video cables.
3. gigabyte_usb (/dev/bus/usb/BBB/DDD, VID 0x2109 PID 0x8883):
   - Controls Gigabyte M-series OSD Sidekick registers and KVM switching over USB control transfers.
3b. xr_glasses (RayNeo Air/GT, XREAL Air family, VITURE, Rokid):
   - Device-agnostic capability-driven XR glasses backend combining vendor USB HID protocols
     with sysfs DRM EDID -> KDE KScreen Wayland power, brightness, and mode synchronization.
4. kde_screenbrightness (org.kde.ScreenBrightness session D-Bus API):
   - Universal brightness control for KDE Plasma 6.2+ (covers MST-docked displays without USB-DDC,
     Wayland HDR brightness scaling, and internal laptop eDP panels).
5. gnome_power_screen (org.gnome.SettingsDaemon.Power.Screen session D-Bus API):
   - Native display brightness integration on GNOME 40+ sessions.
6. sysfs_backlight (/sys/class/backlight/* via systemd-logind SetBrightness or brightnessctl):
   - Rootless backlight control on tiling Wayland compositors (Hyprland, Sway, Niri) and X11 WMs.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import glob
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from typing import Any

import gigabyte_m27q
import lg_monitor_ddc
import tv_control
import xr_glasses

STANDARD_INPUTS = [
    {"code": 0x0F, "label": "DP 1"},
    {"code": 0x10, "label": "DP 2"},
    {"code": 0x11, "label": "HDMI 1"},
    {"code": 0x12, "label": "HDMI 2"},
    {"code": 0x1B, "label": "USB-C"},
]

STANDARD_COLOR_PRESETS = [
    {"code": 0x05, "label": "6500K (Warm)"},
    {"code": 0x08, "label": "9300K (Cool)"},
    {"code": 0x0B, "label": "User"},
]


def _normalize_token(text: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", text.upper())


def _monitors_match(name_a: str, name_b: str) -> bool:
    """Heuristic match so duplicate backends for the same physical panel merge cleanly."""
    ta = _normalize_token(name_a)
    tb = _normalize_token(name_b)
    if not ta or not tb:
        return False
    if ta in tb or tb in ta:
        return True
    if "ULTRAGEAR" in ta and ("ULTRAGEAR" in tb or "LG" in tb):
        return True
    if "LG" in ta and "ULTRAGEAR" in tb:
        return True
    if ("M27Q" in ta and "M27Q" in tb) or ("GIGABYTE" in ta and "GIGABYTE" in tb):
        return True
    xr_groups = (
        ("RAYNEO", "SMARTGLASSES"),
        ("XREAL", "NREAL"),
        ("VITURE",),
        ("ROKID",),
    )
    for grp in xr_groups:
        if any(g in ta for g in grp) and any(g in tb for g in grp):
            return True
    return False


# ---------------------------------------------------------------------------
# Backend 1: Standard ddcutil (/dev/i2c-N)
# ---------------------------------------------------------------------------

def _discover_ddcutil() -> list[dict]:
    exe = shutil.which("ddcutil")
    if not exe:
        return []
    try:
        proc = subprocess.run(
            [exe, "--syslog=NEVER", "detect", "--brief"],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
    except Exception:
        return []

    monitors: list[dict] = []
    current_valid = False
    bus_num: int | None = None
    model_name = ""
    connector = ""

    def flush() -> None:
        nonlocal current_valid, bus_num, model_name, connector
        if current_valid and bus_num is not None:
            label = model_name or f"Display (i2c-{bus_num})"
            monitors.append(
                {
                    "id": f"ddcutil:{bus_num}",
                    "name": label,
                    "backend": "ddcutil",
                    "backend_label": f"ddcutil (i2c-{bus_num})",
                    "bus": bus_num,
                    "connector": connector,
                }
            )
        current_valid = False
        bus_num = None
        model_name = ""
        connector = ""

    for raw_line in proc.stdout.splitlines():
        line = raw_line.strip()
        if line.startswith("Display "):
            flush()
            current_valid = True
        elif line.startswith("Invalid display"):
            flush()
            current_valid = False
        elif current_valid:
            if line.startswith("I2C bus:"):
                m = re.search(r"/dev/i2c-(\d+)", line)
                if m:
                    bus_num = int(m.group(1))
            elif line.startswith("DRM connector:"):
                connector = line.split(":", 1)[1].strip()
            elif line.startswith("Monitor:"):
                # Format: Mfg:Model:Serial
                parts = [p.strip() for p in line.split(":", 1)[1].split(":") if p.strip()]
                model_name = " ".join(parts[:2]) if parts else "External Monitor"

    flush()
    return monitors


def _read_ddcutil_state(bus_num: int, brightness_only: bool = False) -> dict:
    exe = shutil.which("ddcutil")
    if not exe:
        return {"error": "ddcutil not installed"}

    # Query only VCP 0x10 when brightness_only is requested, or batch common VCPs for CLI inspection.
    vcps = ["10"] if brightness_only else ["10", "12", "60", "62", "8d", "14", "c0"]
    try:
        proc = subprocess.run(
            [exe, "--syslog=NEVER", "--bus", str(bus_num), "--terse", "--sleep-multiplier", "0.5", "getvcp", *vcps],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
    except Exception as e:
        return {"error": str(e)}

    parsed: dict[int, int] = {}
    for line in proc.stdout.splitlines():
        # Terse format examples:
        #   VCP 10 C 50 100
        #   VCP 60 SNC x0f
        parts = line.strip().split()
        if len(parts) >= 4 and parts[0] == "VCP":
            try:
                code = int(parts[1], 16)
                raw_val = parts[3]
                val = int(raw_val[1:], 16) if raw_val.lower().startswith("x") else int(raw_val, 0)
                parsed[code] = val
            except ValueError:
                continue

    return {
        "brightness": parsed.get(0x10, -1),
        "contrast": parsed.get(0x12, -1),
        "input": parsed.get(0x60, -1),
        "volume": parsed.get(0x62, -1),
        "muted": (parsed.get(0x8D) == 1) if 0x8D in parsed else None,
        "color_preset": parsed.get(0x14, -1),
        "hours": parsed.get(0xC0, -1),
        "supports_contrast": 0x12 in parsed,
        "supports_volume": 0x62 in parsed,
        "supports_mute": 0x8D in parsed,
        "supports_input": 0x60 in parsed,
        "supports_color_preset": 0x14 in parsed,
        "supports_standby": True,
        "supports_kvm": False,
        "inputs": STANDARD_INPUTS,
        "color_presets": STANDARD_COLOR_PRESETS,
        "error": "",
    }


def _set_ddcutil_vcp(bus_num: int, vcp: int, val: int) -> str:
    exe = shutil.which("ddcutil")
    if not exe:
        return "ddcutil not installed"
    try:
        proc = subprocess.run(
            [exe, "--syslog=NEVER", "--bus", str(bus_num), "--sleep-multiplier", "0.5", "setvcp", f"0x{vcp:02x}", str(int(val))],
            capture_output=True,
            text=True,
            timeout=4.0,
            check=False,
        )
        if proc.returncode != 0:
            return (proc.stderr or proc.stdout).strip() or f"ddcutil exited with {proc.returncode}"
        return ""
    except Exception as e:
        return str(e)


# ---------------------------------------------------------------------------
# Backend 2: LG USB HID-I2C (/dev/hidrawX)
# ---------------------------------------------------------------------------

def _discover_lg_usb() -> list[dict]:
    results = []
    for d in lg_monitor_ddc.discover_lg_hid_i2c():
        # Verify responsiveness under _LG_DDC_LOCK so we never open a second competing
        # hidraw fd alongside _LG_DDC_HANDLE while a slider write or VCP read is active.
        try:
            bri = _run_lg_ddc(d["path"], lambda mon: mon.get_vcp(0x10, retries=2))
            if bri is None:
                continue
        except PermissionError:
            # Keep the entry so the UI can surface a clear udev permission message.
            pass
        except Exception:
            continue

        suffix = d["serial"] or os.path.basename(d["path"])
        results.append(
            {
                "id": f"lg_usb:{suffix}",
                "name": d["name"],
                "backend": "lg_usb_ddc",
                "backend_label": f"LG USB-DDC ({d['path']})",
                "path": d["path"],
                "serial": d["serial"],
            }
        )
    return results


def _read_lg_usb_state(dev_path: str, brightness_only: bool = False) -> dict:
    try:
        def _query(mon: lg_monitor_ddc.LGHidI2C) -> tuple:
            b = mon.get_vcp(0x10, retries=2)
            if brightness_only:
                return (b, None, None, None, None, None, None)
            return (
                b,
                mon.get_vcp(0x12, retries=2),
                mon.get_vcp(0x62, retries=2),
                mon.get_vcp(0x8D, retries=1),
                mon.get_vcp(0x60, retries=2),
                mon.get_vcp(0x14, retries=1),
                mon.get_vcp(0xC0, retries=1),
            )

        bri, con, vol, mut, inp, pre, hrs = _run_lg_ddc(dev_path, _query)
        return {
            "brightness": bri[0] if bri else -1,
            "contrast": con[0] if con else -1,
            "volume": vol[0] if vol else -1,
            "muted": (mut[0] == 1) if mut else None,
            "input": inp[0] if inp else -1,
            "color_preset": pre[0] if pre else -1,
            "hours": hrs[0] if hrs else -1,
            "supports_contrast": con is not None,
            "supports_volume": vol is not None,
            "supports_mute": mut is not None,
            "supports_input": inp is not None,
            "supports_color_preset": pre is not None,
            "supports_standby": True,
            "supports_kvm": False,
            "inputs": [
                {"code": 0x0F, "label": "DP"},
                {"code": 0x11, "label": "HDMI 1"},
                {"code": 0x12, "label": "HDMI 2"},
            ],
            "color_presets": STANDARD_COLOR_PRESETS,
            "error": "",
        }
    except PermissionError as e:
        return {"error": f"Permission denied ({e.filename}). Install udev/70-monitor-rgb.rules."}
    except Exception as e:
        return {"error": str(e)}


# ---------------------------------------------------------------------------
# Backend 3: Gigabyte USB Billboard (2109:8883)
# ---------------------------------------------------------------------------

def _discover_gigabyte_usb() -> list[dict]:
    try:
        dev_path, pid = gigabyte_m27q.find_gigabyte_usb()
        with gigabyte_m27q.GigabyteOSD(dev_path) as mon:
            mon.get_brightness()
        return [
            {
                "id": f"gigabyte_usb:{pid}",
                "name": "Gigabyte M-Series Monitor",
                "backend": "gigabyte_usb",
                "backend_label": f"Gigabyte USB (2109:{pid})",
                "path": dev_path,
            }
        ]
    except Exception:
        return []


def _read_gigabyte_usb_state(dev_path: str, brightness_only: bool = False) -> dict:
    try:
        with gigabyte_m27q.GigabyteOSD(dev_path) as mon:
            bri = mon.get_brightness()
            if brightness_only:
                con = vol = kvm = -1
            else:
                con = mon.get_contrast()
                vol = mon.get_volume()
                kvm = mon.get_kvm()
        return {
            "brightness": bri,
            "contrast": con,
            "volume": vol,
            "muted": None,
            "input": -1,
            "color_preset": -1,
            "hours": -1,
            "kvm": kvm,
            "supports_contrast": True,
            "supports_volume": True,
            "supports_mute": False,
            "supports_input": False,
            "supports_color_preset": False,
            "supports_standby": False,
            "supports_kvm": True,
            "inputs": [],
            "color_presets": [],
            "error": "",
        }
    except Exception as e:
        return {"error": str(e)}


# ---------------------------------------------------------------------------
# Backend 3b: Device-Agnostic XR Glasses (RayNeo / XREAL / VITURE / Rokid)
# ---------------------------------------------------------------------------

_XR_STATE_CACHE: dict[str, dict[str, Any]] = {}


def _discover_xr_glasses() -> list[dict]:
    try:
        return xr_glasses.discover_xr_glasses()
    except Exception:
        return []


def _read_xr_glasses_state(descriptor: dict[str, Any], brightness_only: bool = False) -> dict:
    cache = _XR_STATE_CACHE.setdefault(
        descriptor["id"], {"brightness": 60, "wear_sensor_enabled": True}
    )
    return xr_glasses.get_adapter(descriptor).read_state(cache, brightness_only=brightness_only)


# ---------------------------------------------------------------------------
# Backend 4: KDE PowerDevil org.kde.ScreenBrightness (D-Bus)
# ---------------------------------------------------------------------------

def _discover_kde_displays() -> list[dict]:
    try:
        import dbus
        bus = dbus.SessionBus()
        root_obj = bus.get_object("org.kde.ScreenBrightness", "/org/kde/ScreenBrightness")
        root_props = dbus.Interface(root_obj, "org.freedesktop.DBus.Properties")
        names = root_props.Get("org.kde.ScreenBrightness", "DisplaysDBusNames")
    except Exception:
        return []

    displays: list[dict] = []
    for name in names:
        try:
            obj = bus.get_object("org.kde.ScreenBrightness", f"/org/kde/ScreenBrightness/{name}")
            props = dbus.Interface(obj, "org.freedesktop.DBus.Properties")
            label = str(props.Get("org.kde.ScreenBrightness.Display", "Label")).strip()
            is_internal = bool(props.Get("org.kde.ScreenBrightness.Display", "IsInternal"))
            displays.append(
                {
                    "id": f"kde:{name}",
                    "name": label or f"Display ({name})",
                    "backend": "kde_screenbrightness",
                    "backend_label": "KDE ScreenBrightness",
                    "kde_name": str(name),
                    "is_internal": is_internal,
                }
            )
        except Exception:
            continue
    return displays


def _read_kde_state(kde_name: str) -> dict:
    try:
        import dbus
        bus = dbus.SessionBus()
        obj = bus.get_object("org.kde.ScreenBrightness", f"/org/kde/ScreenBrightness/{kde_name}")
        props = dbus.Interface(obj, "org.freedesktop.DBus.Properties")
        cur = int(props.Get("org.kde.ScreenBrightness.Display", "Brightness"))
        mx = int(props.Get("org.kde.ScreenBrightness.Display", "MaxBrightness")) or 10000
        pct = int(round((cur / mx) * 100))
        return {
            "brightness": pct,
            "contrast": -1,
            "volume": -1,
            "muted": None,
            "input": -1,
            "color_preset": -1,
            "hours": -1,
            "supports_contrast": False,
            "supports_volume": False,
            "supports_mute": False,
            "supports_input": False,
            "supports_color_preset": False,
            "supports_standby": False,
            "supports_kvm": False,
            "inputs": [],
            "color_presets": [],
            "error": "",
        }
    except Exception as e:
        return {"error": str(e)}


def _get_kde_brightness(kde_name: str) -> int:
    st = _read_kde_state(kde_name)
    return int(st.get("brightness", -1))


def _set_kde_brightness(kde_name: str, pct: int) -> str:
    try:
        import dbus
        bus = dbus.SessionBus()
        obj = bus.get_object("org.kde.ScreenBrightness", f"/org/kde/ScreenBrightness/{kde_name}")
        props = dbus.Interface(obj, "org.freedesktop.DBus.Properties")
        disp = dbus.Interface(obj, "org.kde.ScreenBrightness.Display")
        mx = int(props.Get("org.kde.ScreenBrightness.Display", "MaxBrightness")) or 10000
        target = int(round((max(0, min(100, int(pct))) / 100.0) * mx))
        # flags=1 (SuppressIndicator) prevents PowerDevil from flashing a duplicate OSD
        disp.SetBrightness(dbus.Int32(target), dbus.UInt32(1))
        return ""
    except Exception as e:
        return str(e)


# ---------------------------------------------------------------------------
# Backend 5: GNOME SettingsDaemon Power.Screen (D-Bus)
# ---------------------------------------------------------------------------

def _discover_gnome_display() -> list[dict]:
    try:
        import dbus
        bus = dbus.SessionBus()
        obj = bus.get_object("org.gnome.SettingsDaemon.Power", "/org/gnome/SettingsDaemon/Power")
        props = dbus.Interface(obj, "org.freedesktop.DBus.Properties")
        val = int(props.Get("org.gnome.SettingsDaemon.Power.Screen", "Brightness"))
        if val < 0:
            return []
        return [
            {
                "id": "gnome:primary",
                "name": "GNOME Display",
                "backend": "gnome_power_screen",
                "backend_label": "GNOME Power.Screen",
                "is_internal": True,
            }
        ]
    except Exception:
        return []


def _read_gnome_state() -> dict:
    try:
        import dbus
        bus = dbus.SessionBus()
        obj = bus.get_object("org.gnome.SettingsDaemon.Power", "/org/gnome/SettingsDaemon/Power")
        props = dbus.Interface(obj, "org.freedesktop.DBus.Properties")
        pct = int(props.Get("org.gnome.SettingsDaemon.Power.Screen", "Brightness"))
        return {
            "brightness": pct,
            "contrast": -1,
            "volume": -1,
            "muted": None,
            "input": -1,
            "color_preset": -1,
            "hours": -1,
            "supports_contrast": False,
            "supports_volume": False,
            "supports_mute": False,
            "supports_input": False,
            "supports_color_preset": False,
            "supports_standby": False,
            "supports_kvm": False,
            "inputs": [],
            "color_presets": [],
            "error": "",
        }
    except Exception as e:
        return {"error": str(e)}


def _set_gnome_brightness(pct: int) -> str:
    try:
        import dbus
        bus = dbus.SessionBus()
        obj = bus.get_object("org.gnome.SettingsDaemon.Power", "/org/gnome/SettingsDaemon/Power")
        props = dbus.Interface(obj, "org.freedesktop.DBus.Properties")
        clamped = max(0, min(100, int(pct)))
        props.Set("org.gnome.SettingsDaemon.Power.Screen", "Brightness", dbus.Int32(clamped))
        return ""
    except Exception as e:
        return str(e)


# ---------------------------------------------------------------------------
# Backend 6: Sysfs Backlight via systemd-logind / brightnessctl (Hyprland/Sway)
# ---------------------------------------------------------------------------

def _discover_sysfs_backlights() -> list[dict]:
    results: list[dict] = []
    for path in sorted(glob.glob("/sys/class/backlight/*")):
        name = os.path.basename(path)
        if os.path.isfile(os.path.join(path, "brightness")) and os.path.isfile(os.path.join(path, "max_brightness")):
            results.append(
                {
                    "id": f"backlight:{name}",
                    "name": f"Internal Display ({name})",
                    "backend": "sysfs_backlight",
                    "backend_label": f"logind backlight ({name})",
                    "backlight_name": name,
                    "sysfs_path": path,
                    "is_internal": True,
                }
            )
    return results


def _read_sysfs_backlight_state(sysfs_path: str) -> dict:
    try:
        with open(os.path.join(sysfs_path, "brightness"), "r", encoding="utf-8") as fb:
            cur = int(fb.read().strip())
        with open(os.path.join(sysfs_path, "max_brightness"), "r", encoding="utf-8") as fm:
            mx = int(fm.read().strip()) or 100
        pct = int(round((cur / mx) * 100))
        return {
            "brightness": pct,
            "contrast": -1,
            "volume": -1,
            "muted": None,
            "input": -1,
            "color_preset": -1,
            "hours": -1,
            "supports_contrast": False,
            "supports_volume": False,
            "supports_mute": False,
            "supports_input": False,
            "supports_color_preset": False,
            "supports_standby": False,
            "supports_kvm": False,
            "inputs": [],
            "color_presets": [],
            "error": "",
        }
    except Exception as e:
        return {"error": str(e)}


def _set_sysfs_backlight(backlight_name: str, sysfs_path: str, pct: int) -> str:
    clamped = max(1, min(100, int(pct)))
    try:
        with open(os.path.join(sysfs_path, "max_brightness"), "r", encoding="utf-8") as fm:
            mx = int(fm.read().strip()) or 100
        raw_target = max(1, int(round((clamped / 100.0) * mx)))

        # Prefer rootless systemd-logind D-Bus SetBrightness on the active seat session.
        import dbus
        sys_bus = dbus.SystemBus()
        sess_obj = sys_bus.get_object("org.freedesktop.login1", "/org/freedesktop/login1/session/auto")
        sess_iface = dbus.Interface(sess_obj, "org.freedesktop.login1.Session")
        sess_iface.SetBrightness("backlight", backlight_name, dbus.UInt32(raw_target))
        return ""
    except Exception as logind_err:
        bctl = shutil.which("brightnessctl")
        if bctl:
            proc = subprocess.run(
                [bctl, "-d", backlight_name, "set", f"{clamped}%"],
                capture_output=True,
                text=True,
                timeout=3.0,
                check=False,
            )
            if proc.returncode == 0:
                return ""
        return str(logind_err)


# ---------------------------------------------------------------------------
# Unified Monitor Manager (Parallel Discovery, Descriptor Cache & Persistent LG DDC)
# ---------------------------------------------------------------------------

_DESC_CACHE_LOCK = threading.Lock()
_DESC_CACHE: dict[str, dict] = {}
_DESC_LIST_ALL: list[dict] = []
_DESC_LIST_EXT: list[dict] = []
_DESC_CACHE_TS: float = 0.0
_DESC_CACHE_TTL: float = 20.0

_LG_DDC_LOCK = threading.Lock()
_LG_DDC_HANDLE: lg_monitor_ddc.LGHidI2C | None = None
_LG_DDC_PATH: str = ""


def invalidate_monitor_cache() -> None:
    """Clear cached monitor descriptors and close persistent LG DDC handle (e.g. on hot-plug/sleep)."""
    global _DESC_CACHE_TS, _LG_DDC_HANDLE, _LG_DDC_PATH
    with _DESC_CACHE_LOCK:
        _DESC_CACHE.clear()
        _DESC_LIST_ALL.clear()
        _DESC_LIST_EXT.clear()
        _DESC_CACHE_TS = 0.0
    with _LG_DDC_LOCK:
        if _LG_DDC_HANDLE is not None:
            try:
                _LG_DDC_HANDLE.close()
            except Exception:
                pass
            _LG_DDC_HANDLE = None
            _LG_DDC_PATH = ""


def _run_lg_ddc(preferred_path: str, fn: Any) -> Any:
    """Execute `fn(LGHidI2C)` using a persistent hidraw handle, auto-reopening on USB disconnect."""
    global _LG_DDC_HANDLE, _LG_DDC_PATH
    with _LG_DDC_LOCK:
        for attempt in range(2):
            try:
                if _LG_DDC_HANDLE is None:
                    path = preferred_path
                    if attempt > 0 or not path or not os.path.exists(path):
                        devs = lg_monitor_ddc.discover_lg_hid_i2c()
                        path = devs[0]["path"] if devs else preferred_path
                    dev = lg_monitor_ddc.LGHidI2C(path)
                    _LG_DDC_HANDLE = dev
                    _LG_DDC_PATH = path
                return fn(_LG_DDC_HANDLE)
            except Exception:
                if _LG_DDC_HANDLE is not None:
                    try:
                        _LG_DDC_HANDLE.close()
                    except Exception:
                        pass
                    _LG_DDC_HANDLE = None
                    _LG_DDC_PATH = ""
                if attempt == 1:
                    raise


def discover_monitors(include_internal: bool = False, force_refresh: bool = False) -> list[dict]:
    """
    Discover all controllable monitors in parallel and deduplicate overlapping backends.
    Priority order per physical display: lg_usb_ddc > gigabyte_usb > rayneo_usb > ddcutil > kde_screenbrightness.
    Results are cached in memory for 20s (invalidated on DisplayAdded/DisplayRemoved or force_refresh=True).
    """
    global _DESC_CACHE_TS
    now = time.monotonic()
    with _DESC_CACHE_LOCK:
        if not force_refresh and _DESC_CACHE_TS > 0 and (now - _DESC_CACHE_TS) < _DESC_CACHE_TTL:
            cached = _DESC_LIST_ALL if include_internal else _DESC_LIST_EXT
            return [dict(m) for m in cached]

    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        f_lg = pool.submit(_discover_lg_usb)
        f_gb = pool.submit(_discover_gigabyte_usb)
        f_xr = pool.submit(_discover_xr_glasses)
        f_ddc = pool.submit(_discover_ddcutil)
        f_kde = pool.submit(_discover_kde_displays)
        lg_list = f_lg.result()
        gb_list = f_gb.result()
        xr_list = f_xr.result()
        ddc_list = f_ddc.result()
        kde_displays = f_kde.result()

    base_primary: list[dict] = []
    base_primary.extend(lg_list)
    base_primary.extend(gb_list)
    base_primary.extend(xr_list)
    for ddc_mon in ddc_list:
        if not any(_monitors_match(ddc_mon["name"], p["name"]) for p in base_primary):
            base_primary.append(ddc_mon)

    def build_merged(with_internal: bool) -> list[dict]:
        out = [dict(p) for p in base_primary]
        for kde_mon in kde_displays:
            if kde_mon.get("is_internal") and not with_internal:
                continue
            matched = None
            for p in out:
                if _monitors_match(kde_mon["name"], p["name"]):
                    matched = p
                    break
            if matched is not None:
                if matched.get("backend") != "xr_glasses":
                    if len(kde_mon["name"]) > len(matched["name"]) or "Monitor" in matched["name"]:
                        matched["name"] = kde_mon["name"]
                matched["kde_name"] = kde_mon["kde_name"]
            else:
                out.append(dict(kde_mon))

        if not kde_displays:
            gnome_displays = _discover_gnome_display()
            if gnome_displays and (with_internal or not out):
                out.extend(gnome_displays)
            elif not gnome_displays and (with_internal or not out):
                out.extend(_discover_sysfs_backlights())

        for tv in tv_control.load_tv_configs():
            ip = str(tv.get("host") or tv.get("ip") or "").strip()
            kind = str(tv.get("type", "lg_webos")).strip().lower()
            if not ip:
                continue
            out.append(
                {
                    "id": str(tv.get("id") or f"tv:{kind}:{ip}"),
                    "name": str(tv.get("name") or f"{'LG webOS TV' if kind == 'lg_webos' else 'Samsung TV'} ({ip})"),
                    "backend": "smart_tv",
                    "backend_label": f"{kind} ({ip})",
                    "tv_type": kind,
                    "tv_ip": ip,
                    "mac": str(tv.get("mac", "")),
                    "smartthings_token": str(tv.get("smartthings_token", "")),
                    "device_id": str(tv.get("device_id", "")),
                    "is_internal": False,
                }
            )
        return out

    ext_list = build_merged(False)
    all_list = build_merged(True)
    with _DESC_CACHE_LOCK:
        _DESC_LIST_EXT.clear()
        _DESC_LIST_EXT.extend(ext_list)
        _DESC_LIST_ALL.clear()
        _DESC_LIST_ALL.extend(all_list)
        _DESC_CACHE.clear()
        for m in all_list:
            _DESC_CACHE[m["id"]] = dict(m)
        _DESC_CACHE_TS = time.monotonic()

    return [dict(m) for m in (all_list if include_internal else ext_list)]


_SMART_TV_BRI_CACHE: dict[str, int] = {}


def _probe_smart_tv_reachable(ip: str, tv_type: str, timeout: float = 0.22) -> bool:
    """Fast non-blocking TCP check so offline/standby LAN TVs do not stall tray scroll."""
    host = str(ip or "").strip()
    if not host:
        return False
    ports = (3000, 3001) if tv_type == "lg_webos" else (8002, 8001)
    for port in ports:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            continue
    return False


def get_all_monitors_state(include_internal: bool = False, brightness_only: bool = False, force_refresh: bool = False) -> list[dict]:
    """Discover monitors and populate each monitor's live control values concurrently."""
    monitors = discover_monitors(include_internal=include_internal, force_refresh=force_refresh)
    if not monitors:
        return []

    def read_one(m: dict) -> dict:
        backend = m["backend"]
        if backend == "lg_usb_ddc":
            st = _read_lg_usb_state(m["path"], brightness_only=brightness_only)
        elif backend == "gigabyte_usb":
            st = _read_gigabyte_usb_state(m["path"], brightness_only=brightness_only)
        elif backend == "xr_glasses":
            st = _read_xr_glasses_state(m, brightness_only=brightness_only)
        elif backend == "ddcutil":
            st = _read_ddcutil_state(m["bus"], brightness_only=brightness_only)
        elif backend == "kde_screenbrightness":
            st = _read_kde_state(m["kde_name"])
        elif backend == "gnome_power_screen":
            st = _read_gnome_state()
        elif backend == "sysfs_backlight":
            st = _read_sysfs_backlight_state(m["sysfs_path"])
        elif backend == "smart_tv":
            online = _probe_smart_tv_reachable(str(m.get("tv_ip", "")), str(m.get("tv_type", "lg_webos")))
            st = {
                "brightness": _SMART_TV_BRI_CACHE.get(m["id"], 50),
                "power": online,
                "reachable": online,
                "contrast": -1,
                "volume": -1,
                "muted": None,
                "input": -1,
                "color_preset": -1,
                "hours": -1,
                "supports_contrast": False,
                "supports_volume": False,
                "supports_mute": False,
                "supports_input": False,
                "supports_color_preset": False,
                "supports_standby": True,
                "supports_kvm": False,
                "inputs": [],
                "color_presets": [],
                "error": "",
            }
        else:
            st = {"error": f"Unknown backend {backend}"}

        merged = dict(m)
        merged.update(st)
        merged.setdefault("power", True)
        return merged

    if len(monitors) == 1:
        return [read_one(monitors[0])]
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(monitors))) as pool:
        return list(pool.map(read_one, monitors))


_SAVED_PRE_OFF_BRI: dict[str, int] = {}


def set_monitor_property(monitor_id: str, prop: str, value: int) -> str:
    """
    Update a property ('brightness', 'contrast', 'volume', 'mute', 'input', 'color_preset',
    'power', 'standby', 'kvm_toggle', 'sbs', 'refresh_hz', 'wear_sensor') on the monitor
    identified by monitor_id.
    Uses O(1) cached descriptors and persistent LG USB-DDC handle for low-latency slider drags.
    """
    with _DESC_CACHE_LOCK:
        target = dict(_DESC_CACHE[monitor_id]) if monitor_id in _DESC_CACHE else None
    if target is None:
        monitors = discover_monitors(include_internal=True, force_refresh=True)
        target = next((m for m in monitors if m["id"] == monitor_id), None)
    if target is None:
        return f"Monitor '{monitor_id}' not found"

    backend = target["backend"]
    vcp_map = {
        "brightness": 0x10,
        "contrast": 0x12,
        "color_preset": 0x14,
        "input": 0x60,
        "volume": 0x62,
        "mute": 0x8D,
        "standby": 0xD6,
    }

    if backend == "lg_usb_ddc":
        try:
            def do_set(mon: lg_monitor_ddc.LGHidI2C) -> str:
                if prop == "power":
                    mon.set_vcp(0xD6, 0x01 if value else 0x04)
                elif prop == "standby":
                    mon.set_vcp(0xD6, 0x04)
                elif prop == "mute":
                    mon.set_vcp(0x8D, 1 if value else 2)
                elif prop in vcp_map:
                    val = max(0, min(100, int(value))) if prop in ("brightness", "contrast", "volume") else int(value)
                    mon.set_vcp(vcp_map[prop], val)
                else:
                    return f"Unsupported property '{prop}' for LG USB-DDC"
                return ""

            return _run_lg_ddc(target["path"], do_set)
        except Exception as e:
            return str(e)

    if backend == "ddcutil":
        bus_num = int(target["bus"])
        if prop == "power":
            return _set_ddcutil_vcp(bus_num, 0xD6, 0x01 if value else 0x04)
        if prop == "standby":
            return _set_ddcutil_vcp(bus_num, 0xD6, 0x04)
        if prop == "mute":
            return _set_ddcutil_vcp(bus_num, 0x8D, 1 if value else 2)
        if prop in vcp_map:
            val = max(0, min(100, int(value))) if prop in ("brightness", "contrast", "volume") else int(value)
            return _set_ddcutil_vcp(bus_num, vcp_map[prop], val)
        return f"Unsupported property '{prop}' for ddcutil"

    if backend == "gigabyte_usb":
        try:
            with gigabyte_m27q.GigabyteOSD(target["path"]) as mon:
                if prop == "brightness":
                    mon.set_brightness(value)
                elif prop == "contrast":
                    mon.set_contrast(value)
                elif prop == "volume":
                    mon.set_volume(value)
                elif prop == "kvm_toggle":
                    mon.toggle_kvm()
                else:
                    return f"Unsupported property '{prop}' for Gigabyte USB"
            return ""
        except Exception as e:
            return str(e)

    if backend == "xr_glasses":
        cache = _XR_STATE_CACHE.setdefault(
            target["id"], {"brightness": 60, "wear_sensor_enabled": True}
        )
        return xr_glasses.get_adapter(target).set_property(prop, value, cache)

    if backend == "kde_screenbrightness":
        if prop == "brightness":
            return _set_kde_brightness(target["kde_name"], value)
        if prop == "power":
            if value:
                restore = _SAVED_PRE_OFF_BRI.pop(monitor_id, 50)
                return _set_kde_brightness(target["kde_name"], restore)
            cur = _get_kde_brightness(target["kde_name"])
            if cur > 0:
                _SAVED_PRE_OFF_BRI[monitor_id] = cur
            return _set_kde_brightness(target["kde_name"], 0)
        return f"Backend KDE ScreenBrightness only supports 'brightness' and 'power' (requested '{prop}')"

    if backend == "gnome_power_screen":
        if prop == "brightness":
            return _set_gnome_brightness(value)
        if prop == "power":
            return _set_gnome_brightness(_SAVED_PRE_OFF_BRI.pop(monitor_id, 50) if value else 0)
        return f"Backend GNOME Power.Screen only supports 'brightness' and 'power' (requested '{prop}')"

    if backend == "sysfs_backlight":
        if prop == "brightness":
            return _set_sysfs_backlight(target["backlight_name"], target["sysfs_path"], value)
        if prop == "power":
            return _set_sysfs_backlight(
                target["backlight_name"],
                target["sysfs_path"],
                _SAVED_PRE_OFF_BRI.pop(monitor_id, 50) if value else 0,
            )
        return f"Backend sysfs_backlight only supports 'brightness' and 'power' (requested '{prop}')"

    if backend == "smart_tv":
        try:
            if target.get("tv_type") == "lg_webos":
                tv = tv_control.LGWebOSTV(target["tv_ip"], target["name"])
                if prop == "brightness":
                    clamped_b = max(0, min(100, int(value)))
                    _SMART_TV_BRI_CACHE[monitor_id] = clamped_b
                    tv.set_brightness(clamped_b)
                    return ""
                if prop == "power":
                    if value:
                        ok, _msg = tv_control.wake_tv_wol(target["tv_ip"], str(target.get("mac", "")), try_ssap_screen_on=True)
                        if not ok:
                            tv.set_screen_power(True)
                    else:
                        tv.set_screen_power(False)
                    return ""
                if prop == "standby":
                    tv.set_screen_power(False)
                    return ""
            else:
                tv = tv_control.SamsungTizenTV(
                    target["tv_ip"],
                    target["name"],
                    smartthings_token=target.get("smartthings_token", ""),
                    device_id=target.get("device_id", ""),
                )
                if prop == "brightness":
                    tv.set_brightness(value)
                    return ""
                if prop in ("power", "standby"):
                    tv.send_key("KEY_POWER")
                    return ""
            return f"Unsupported property '{prop}' for Smart TV"
        except Exception as e:
            return str(e)

    return f"Unknown backend '{backend}'"


def main() -> int:
    parser = argparse.ArgumentParser(description="Unified generic monitor controller (ddcutil / USB-DDC / RayNeo / KDE).")
    parser.add_argument("--include-internal", action="store_true", help="Include laptop internal eDP panel")
    sub = parser.add_subparsers(dest="action", required=True)

    sub.add_parser("list", help="Discover all monitors and print their active backend and state")
    sub.add_parser("json", help="Dump discovered monitors and live state as JSON")

    p_set = sub.add_parser("set", help="Set a monitor property")
    p_set.add_argument("monitor_id", help="Monitor ID from `list` (e.g. lg_usb:..., xr:rayneo:..., ddcutil:4, kde:display1)")
    p_set.add_argument(
        "property",
        choices=[
            "brightness",
            "contrast",
            "volume",
            "mute",
            "input",
            "color_preset",
            "power",
            "dp_power",
            "standby",
            "kvm_toggle",
            "sbs",
            "refresh_hz",
            "wear_sensor",
            "audio_mode",
        ],
    )
    p_set.add_argument("value", nargs="?", type=lambda x: int(x, 0), default=0)

    args = parser.parse_args()

    if args.action == "json":
        print(json.dumps(get_all_monitors_state(include_internal=args.include_internal), indent=2))
        return 0

    if args.action == "list":
        states = get_all_monitors_state(include_internal=args.include_internal)
        if not states:
            print("No controllable monitors detected.")
            return 1
        for m in states:
            print(f"[{m['id']}] {m['name']}  --  Backend: {m['backend_label']}")
            if m.get("error"):
                print(f"    Error: {m['error']}")
                continue
            parts = [f"brightness={m.get('brightness')}%"]
            if m.get("supports_contrast"):
                parts.append(f"contrast={m.get('contrast')}%")
            if m.get("supports_volume"):
                parts.append(f"volume={m.get('volume')}%")
            if m.get("supports_input"):
                parts.append(f"input=0x{m.get('input', 0):02X}")
            if m.get("hours", -1) >= 0:
                parts.append(f"hours={m['hours']}")
            if m.get("supports_xr") or m.get("supports_rayneo"):
                if m.get("supports_sbs"):
                    parts.append(f"mode={'3D-SBS' if m.get('sbs_enabled') else '2D'}")
                if m.get("supports_refresh_toggle"):
                    parts.append(f"refresh={m.get('refresh_hz', 60)}Hz")
                if m.get("supports_xr_volume") and m.get("volume", -1) >= 0:
                    parts.append(f"vol={m['volume']}%")
                if m.get("supports_xr_audio_mode"):
                    parts.append(f"audio={'Whisper' if m.get('xr_audio_mode') == 1 else 'Standard'}")
                if m.get("supports_wear_sensor"):
                    parts.append(f"wear_sleep={'on' if m.get('wear_sensor_enabled', True) else 'off'}")
            print("    " + ", ".join(parts))
        return 0

    if args.action == "set":
        err = set_monitor_property(args.monitor_id, args.property, args.value)
        if err:
            print(f"Error: {err}", file=sys.stderr)
            return 1
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
