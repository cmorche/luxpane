"""
Native Windows display brightness controller for LuxPane (pure ctypes, zero extra deps).

Supports:
1. External DDC/CI monitors via Windows Monitor Configuration API (`dxva2.dll` + `user32.dll`).
2. Internal laptop panels via Windows WMI (`WmiMonitorBrightness` / `WmiMonitorBrightnessMethods`).
3. Configured LG webOS SSAP and Samsung Smart TVs via `tv_control.py`.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from ctypes import wintypes
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import tv_control  # noqa: E402

PHYSICAL_MONITOR_DESCRIPTION_SIZE = 128


class PHYSICAL_MONITOR(ctypes.Structure):
    _fields_ = [
        ("hPhysicalMonitor", wintypes.HANDLE),
        ("szPhysicalMonitorDescription", wintypes.WCHAR * PHYSICAL_MONITOR_DESCRIPTION_SIZE),
    ]


def _discover_dxva2_monitors() -> list[dict[str, Any]]:
    """Enumerate DDC/CI-capable physical monitors via dxva2.dll."""
    if os.name != "nt":
        return []
    results: list[dict[str, Any]] = []
    try:
        user32 = ctypes.windll.user32
        dxva2 = ctypes.windll.dxva2
    except Exception:
        return []

    MonitorEnumProc = ctypes.WINFUNCTYPE(
        wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM
    )
    hmonitors: list[int] = []

    def _cb(hmon, _hdc, _rect, _lparam):
        hmonitors.append(hmon)
        return True

    user32.EnumDisplayMonitors(None, None, MonitorEnumProc(_cb), 0)

    idx = 0
    for hmon in hmonitors:
        count = wintypes.DWORD(0)
        if not dxva2.GetNumberOfPhysicalMonitorsFromHMONITOR(hmon, ctypes.byref(count)) or count.value == 0:
            continue
        arr = (PHYSICAL_MONITOR * count.value)()
        if not dxva2.GetPhysicalMonitorsFromHMONITOR(hmon, count.value, arr):
            continue
        try:
            for i in range(count.value):
                pm = arr[i]
                mn = wintypes.DWORD(0)
                cur = wintypes.DWORD(0)
                mx = wintypes.DWORD(0)
                if dxva2.GetMonitorBrightness(pm.hPhysicalMonitor, ctypes.byref(mn), ctypes.byref(cur), ctypes.byref(mx)):
                    span = max(1, mx.value - mn.value)
                    pct = int(round(((cur.value - mn.value) / float(span)) * 100.0))
                    desc = str(pm.szPhysicalMonitorDescription).strip() or f"Monitor {idx + 1}"
                    results.append(
                        {
                            "id": f"dxva2:{idx}",
                            "name": desc,
                            "backend": "dxva2",
                            "index": idx,
                            "brightness": max(0, min(100, pct)),
                        }
                    )
                idx += 1
        finally:
            dxva2.DestroyPhysicalMonitors(count.value, arr)
    return results


def _set_dxva2_brightness(target_index: int, pct: int) -> str:
    if os.name != "nt":
        return "dxva2 only available on Windows"
    clamped = max(0, min(100, int(pct)))
    try:
        user32 = ctypes.windll.user32
        dxva2 = ctypes.windll.dxva2
    except Exception as exc:
        return str(exc)

    MonitorEnumProc = ctypes.WINFUNCTYPE(
        wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM
    )
    hmonitors: list[int] = []

    def _cb(hmon, _hdc, _rect, _lparam):
        hmonitors.append(hmon)
        return True

    user32.EnumDisplayMonitors(None, None, MonitorEnumProc(_cb), 0)

    idx = 0
    for hmon in hmonitors:
        count = wintypes.DWORD(0)
        if not dxva2.GetNumberOfPhysicalMonitorsFromHMONITOR(hmon, ctypes.byref(count)) or count.value == 0:
            continue
        arr = (PHYSICAL_MONITOR * count.value)()
        if not dxva2.GetPhysicalMonitorsFromHMONITOR(hmon, count.value, arr):
            continue
        try:
            for i in range(count.value):
                if idx == target_index:
                    pm = arr[i]
                    mn = wintypes.DWORD(0)
                    cur = wintypes.DWORD(0)
                    mx = wintypes.DWORD(0)
                    if dxva2.GetMonitorBrightness(pm.hPhysicalMonitor, ctypes.byref(mn), ctypes.byref(cur), ctypes.byref(mx)):
                        raw = mn.value + int(round((clamped / 100.0) * (mx.value - mn.value)))
                    else:
                        raw = clamped
                    ok = dxva2.SetMonitorBrightness(pm.hPhysicalMonitor, wintypes.DWORD(raw))
                    return "" if ok else "SetMonitorBrightness failed"
                idx += 1
        finally:
            dxva2.DestroyPhysicalMonitors(count.value, arr)
    return f"Monitor index {target_index} not found"


def _discover_wmi_internal() -> list[dict[str, Any]]:
    """Query internal laptop panel brightness via Windows WMI."""
    if os.name != "nt":
        return []
    try:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        out = subprocess.check_output(
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness).CurrentBrightness",
            ],
            text=True,
            timeout=2.5,
            creationflags=creationflags,
        ).strip()
        if out.isdigit():
            return [
                {
                    "id": "wmi:internal",
                    "name": "Internal Laptop Display",
                    "backend": "wmi",
                    "brightness": max(0, min(100, int(out))),
                }
            ]
    except Exception:
        pass
    return []


def _set_wmi_internal(pct: int) -> str:
    if os.name != "nt":
        return "WMI only available on Windows"
    clamped = max(0, min(100, int(pct)))
    try:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                f"(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods).WmiSetBrightness(1, {clamped})",
            ],
            check=True,
            timeout=2.5,
            creationflags=creationflags,
        )
        return ""
    except Exception as exc:
        return str(exc)


def list_windows_displays() -> list[dict[str, Any]]:
    displays = _discover_dxva2_monitors()
    displays.extend(_discover_wmi_internal())
    for tv in tv_control.load_tv_configs():
        ip = str(tv.get("host") or tv.get("ip") or "").strip()
        kind = str(tv.get("type", "lg_webos")).strip().lower()
        if not ip:
            continue
        displays.append(
            {
                "id": str(tv.get("id") or f"tv:{kind}:{ip}"),
                "name": str(tv.get("name") or f"Smart TV ({ip})"),
                "backend": "smart_tv",
                "tv_type": kind,
                "tv_ip": ip,
                "brightness": 50,
            }
        )
    return displays


def set_windows_display_brightness(display: dict[str, Any], pct: int) -> str:
    backend = display.get("backend", "")
    if backend == "dxva2":
        return _set_dxva2_brightness(int(display.get("index", 0)), pct)
    if backend == "wmi":
        return _set_wmi_internal(pct)
    if backend == "smart_tv":
        try:
            if display.get("tv_type") == "lg_webos":
                tv_control.LGWebOSTV(display["tv_ip"], display["name"]).set_brightness(pct)
            else:
                tv_control.SamsungTizenTV(display["tv_ip"], display["name"]).set_brightness(pct)
            return ""
        except Exception as exc:
            return str(exc)
    return f"Unsupported backend: {backend}"


def _set_dxva2_vcp(target_index: int, vcp_code: int, value: int) -> str:
    if os.name != "nt":
        return "Not running on Windows"
    try:
        user32 = ctypes.windll.user32
        dxva2 = ctypes.windll.dxva2

        class RECT(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        class PHYSICAL_MONITOR(ctypes.Structure):
            _fields_ = [("hPhysicalMonitor", ctypes.c_void_p), ("szPhysicalMonitorDescription", ctypes.c_wchar * 128)]

        hmonitors: list[int] = []
        MONITORENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(RECT), ctypes.c_ssize_t)

        def cb(hmon, _hdc, _lprect, _lparam):
            hmonitors.append(int(hmon))
            return 1

        user32.EnumDisplayMonitors(0, 0, MONITORENUMPROC(cb), 0)
        idx = 0
        for hmon in hmonitors:
            cnt = ctypes.c_uint32(0)
            if not dxva2.GetNumberOfPhysicalMonitorsFromHMONITOR(ctypes.c_void_p(hmon), ctypes.byref(cnt)) or cnt.value == 0:
                continue
            arr = (PHYSICAL_MONITOR * cnt.value)()
            if not dxva2.GetPhysicalMonitorsFromHMONITOR(ctypes.c_void_p(hmon), cnt.value, arr):
                continue
            try:
                for i in range(cnt.value):
                    if idx == target_index:
                        ok = dxva2.SetVCPFeature(arr[i].hPhysicalMonitor, ctypes.c_ubyte(vcp_code), ctypes.c_uint32(value))
                        return "" if ok else "SetVCPFeature failed"
                    idx += 1
            finally:
                dxva2.DestroyPhysicalMonitors(cnt.value, arr)
        return "Monitor index not found"
    except Exception as exc:
        return str(exc)


def set_windows_display_power(display: dict[str, Any], on: bool) -> str:
    backend = display.get("backend", "")
    display["power"] = bool(on)
    if backend == "dxva2":
        # VESA MCCS VCP 0xD6: 0x01 = On, 0x04 = Standby
        return _set_dxva2_vcp(int(display.get("index", 0)), 0xD6, 0x01 if on else 0x04)
    if backend == "wmi":
        if on:
            return _set_wmi_internal(int(display.get("_saved_bri", 50)))
        display["_saved_bri"] = int(display.get("brightness", 50))
        return _set_wmi_internal(0)
    if backend == "smart_tv":
        try:
            if display.get("tv_type") == "lg_webos":
                if on:
                    ok, _msg = tv_control.wake_tv_wol(display["tv_ip"], str(display.get("mac", "")), try_ssap_screen_on=True)
                    if not ok:
                        tv_control.LGWebOSTV(display["tv_ip"], display["name"]).set_screen_power(True)
                else:
                    tv_control.LGWebOSTV(display["tv_ip"], display["name"]).set_screen_power(False)
            else:
                tv_control.SamsungTizenTV(display["tv_ip"], display["name"]).send_key("KEY_POWER")
            return ""
        except Exception as exc:
            return str(exc)
    return f"Unsupported backend: {backend}"
