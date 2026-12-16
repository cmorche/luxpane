#!/usr/bin/env python3
"""
Device-agnostic Linux USB HID & KScreen Wayland controller for XR / AR smart glasses.

Architecture:
- Capability-driven adapter registry (`XRAdapter` subclasses) so LuxPane's monitor controller,
  D-Bus daemon, CLI, and Plasma 6 widget never hardcode vendor-specific UI or logic.
- Sysfs DRM EDID resolver (`/sys/class/drm/card*-*/edid`) maps each headset's hardware PNP ID,
  product code, or monitor descriptor string to its exact Wayland connector (e.g. `DP-3`).
- Ephemeral HID open/write/close in daemon paths so external 3DoF/IMU tools (XRLinuxDriver,
  Breezy Desktop, rayneo_companion.py) can coexist cleanly.

Supported XR families:
1. RayNeo Air / GT (`1bbb:af50` Air 2/2s/3/3s/3s Pro/4 Pro; `3941:af50` GT / GT Max):
   - Live hardware state readback via `0x00` (with optional `0xE3` support): brightness,
     refresh rate (60/120 Hz), 2D/3D SBS, volume, max_volume, audio mode (Standard/Whisper),
     firmware build date & revision, and `0xE0` capability bitmap.
   - Instant silent hardware brightness (`0x66 0x09 <0..20>`) + flash commit (`0x66 0x0D 0x00`).
   - Native MCU panel power (`0x66 0x0E` ON / `0x66 0x0F` OFF) without tearing down Wayland DP
     (with KScreen DP fallback if HID fails).
   - Native hardware volume (`0x66 0x50 <step>`) and audio mode (`0x66 0x49 <0=Standard|1=Whisper>`).
   - 2D/3D SBS (`0x07`/`0x06`), 60/120 Hz (`0x20`/`0x21`), and wear auto-sleep (`0x38 0/1`).
2. XREAL Air family (`3318:0424` Air, `0428` Air 2, `0432` Air 2 Pro, `0426` Air 2 Ultra):
   - Open-source MCU HID protocol (`0xFD` packet + CRC32 over HID interface 4) for
     2D/3D SBS and 60/120 Hz switching (`0x0008`), plus KScreen brightness/power.
3. VITURE One / Pro / Luma / Beast (`35ca:*`):
   - Sysfs EDID + KScreen Wayland brightness, DP power, and refresh mode control.
4. Rokid Air / Max / Max 2 (`04d2:162f`):
   - Sysfs EDID + KScreen Wayland brightness, DP power, and refresh mode control.

Zero external dependencies: uses Linux `/dev/hidraw*`, `/sys/class/drm/*`, and `kscreen-doctor`.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import select
import shutil
import stat
import struct
import subprocess
import sys
import threading
import time
import zlib
from typing import Any

# Process-wide lock serializing /dev/hidraw writes/reads between ephemeral RayNeoHID commands
# and the background XRWearMonitor proximity sensor watcher.
RAYNEO_HID_LOCK = threading.RLock()


def resolve_wayland_env() -> dict[str, str] | None:
    """
    Build a subprocess environment with WAYLAND_DISPLAY resolved from XDG_RUNTIME_DIR.
    Prevents Qt GUI helpers like kscreen-doctor from aborting/core-dumping inside
    systemd --user services that lack WAYLAND_DISPLAY in their initial environment.
    Returns None when neither a live Wayland socket nor X11 DISPLAY is available.
    """
    xdg = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    disp = os.environ.get("WAYLAND_DISPLAY", "").strip()
    sock_name = ""
    if disp:
        candidate = disp if disp.startswith("/") else os.path.join(xdg, disp)
        try:
            if stat.S_ISSOCK(os.stat(candidate).st_mode):
                sock_name = disp
        except OSError:
            pass
    if not sock_name and os.path.isdir(xdg):
        for path in sorted(glob.glob(os.path.join(xdg, "wayland-*"))):
            if path.endswith(".lock"):
                continue
            try:
                if stat.S_ISSOCK(os.stat(path).st_mode):
                    sock_name = os.path.basename(path)
                    break
            except OSError:
                continue
    if sock_name:
        env = dict(os.environ)
        env["XDG_RUNTIME_DIR"] = xdg
        env["WAYLAND_DISPLAY"] = sock_name
        env.setdefault("QT_QPA_PLATFORM", "wayland")
        return env
    if os.environ.get("DISPLAY"):
        return dict(os.environ)
    return None

# ---------------------------------------------------------------------------
# Sysfs DRM EDID & KScreen Wayland Helpers (Device-Agnostic)
# ---------------------------------------------------------------------------

def _scan_drm_edids() -> list[dict[str, Any]]:
    """Read connected DRM connectors and decode basic EDID identity fields."""
    outputs: list[dict[str, Any]] = []
    for status_path in sorted(glob.glob("/sys/class/drm/card*-*/status")):
        try:
            with open(status_path, "r", encoding="utf-8", errors="ignore") as fs:
                if fs.read().strip().lower() != "connected":
                    continue
            edid_path = os.path.join(os.path.dirname(status_path), "edid")
            with open(edid_path, "rb") as fe:
                edid = fe.read(256)
            if len(edid) < 128:
                continue
            mfg_raw = (edid[8] << 8) | edid[9]
            mfg = "".join(chr(((mfg_raw >> shift) & 0x1F) + 64) for shift in (10, 5, 0))
            prod_code = edid[10] | (edid[11] << 8)
            dir_name = os.path.basename(os.path.dirname(status_path))
            connector = dir_name.split("-", 1)[1] if "-" in dir_name else dir_name
            outputs.append(
                {
                    "connector": connector,
                    "mfg": mfg,
                    "prod_code": prod_code,
                    "edid": edid,
                }
            )
        except OSError:
            continue
    return outputs


def find_kscreen_output_for_connector(connector: str, fallback_tokens: tuple[str, ...] = ()) -> dict[str, Any] | None:
    """Resolve KScreen Wayland output state for a DRM connector name (e.g. 'DP-3')."""
    exe = shutil.which("kscreen-doctor")
    env = resolve_wayland_env() if exe else None
    if not exe or env is None:
        return None
    try:
        proc = subprocess.run([exe, "-j"], capture_output=True, text=True, timeout=3.0, check=False, env=env)
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        data = json.loads(proc.stdout)
    except Exception:
        return None

    target_conn = connector.upper()
    for out in data.get("outputs", []):
        name = str(out.get("name", ""))
        blob = json.dumps(out).upper()
        matched = (target_conn and name.upper() == target_conn) or any(tok in blob for tok in fallback_tokens)
        if not matched:
            continue
        modes = out.get("modes", [])
        cur_id = out.get("currentModeId")
        cur_mode = next((m for m in modes if m.get("id") == cur_id), None)
        width = cur_mode.get("size", {}).get("width", 1920) if cur_mode else 1920
        height = cur_mode.get("size", {}).get("height", 1080) if cur_mode else 1080
        refresh = round(float(cur_mode.get("refreshRate", 60.0))) if cur_mode else 60
        avail_hz = sorted(
            {
                round(float(m.get("refreshRate", 60.0)))
                for m in modes
                if m.get("size", {}).get("width") == width and m.get("size", {}).get("height") == height
            }
        )
        return {
            "connector": name,
            "enabled": bool(out.get("enabled", True)),
            "width": width,
            "height": height,
            "refresh_hz": refresh,
            "sbs": width >= 3840,
            "available_hz": avail_hz,
            "brightness": out.get("brightness"),
        }
    return None


def kscreen_set_power(connector: str, enabled: bool) -> str:
    exe = shutil.which("kscreen-doctor")
    if not exe:
        return "kscreen-doctor not installed"
    env = resolve_wayland_env()
    if env is None:
        return "No active Wayland/X11 display session for kscreen-doctor"
    action = "enable" if enabled else "disable"
    proc = subprocess.run([exe, f"output.{connector}.{action}"], capture_output=True, text=True, timeout=4.0, check=False, env=env)
    return "" if proc.returncode == 0 else (proc.stderr or proc.stdout).strip()


def kscreen_set_brightness(connector: str, percent: int) -> str:
    exe = shutil.which("kscreen-doctor")
    if not exe:
        return "kscreen-doctor not installed"
    env = resolve_wayland_env()
    if env is None:
        return "No active Wayland/X11 display session for kscreen-doctor"
    val = max(0, min(100, int(percent)))
    proc = subprocess.run([exe, f"output.{connector}.brightness.{val}"], capture_output=True, text=True, timeout=4.0, check=False, env=env)
    return "" if proc.returncode == 0 else (proc.stderr or proc.stdout).strip()


def kscreen_set_mode(connector: str, width: int, height: int, hz: int) -> str:
    exe = shutil.which("kscreen-doctor")
    if not exe:
        return "kscreen-doctor not installed"
    env = resolve_wayland_env()
    if env is None:
        return "No active Wayland/X11 display session for kscreen-doctor"
    proc = subprocess.run([exe, f"output.{connector}.mode.{width}x{height}@{hz}"], capture_output=True, text=True, timeout=4.0, check=False, env=env)
    return "" if proc.returncode == 0 else (proc.stderr or proc.stdout).strip()


def _scan_hidraw_devices() -> list[dict[str, str]]:
    """Return metadata for all /dev/hidraw* nodes via sysfs uevent."""
    found: list[dict[str, str]] = []
    for uevent_path in sorted(glob.glob("/sys/class/hidraw/hidraw*/device/uevent")):
        try:
            with open(uevent_path, "r", encoding="utf-8", errors="ignore") as f:
                raw = f.read()
        except OSError:
            continue
        hidraw_name = uevent_path.split("/")[4]
        dev_path = f"/dev/{hidraw_name}"
        vid = pid = hid_name = hid_uniq = ""
        for line in raw.splitlines():
            if line.startswith("HID_ID="):
                parts = line.split("=", 1)[1].strip().split(":")
                if len(parts) == 3:
                    vid = parts[1][-4:].lower()
                    pid = parts[2][-4:].lower()
            elif line.startswith("HID_NAME="):
                hid_name = line.split("=", 1)[1].strip()
            elif line.startswith("HID_UNIQ="):
                hid_uniq = line.split("=", 1)[1].strip()
        if not vid or not pid:
            continue
        iface_num = -1
        iface_file = os.path.join(os.path.dirname(uevent_path), "..", "bInterfaceNumber")
        try:
            with open(iface_file, "r", encoding="utf-8") as fi:
                iface_num = int(fi.read().strip(), 16)
        except OSError:
            pass
        found.append(
            {
                "path": dev_path,
                "hidraw": hidraw_name,
                "vid": vid,
                "pid": pid,
                "name": hid_name,
                "serial": hid_uniq,
                "interface": str(iface_num),
            }
        )
    return found


# ---------------------------------------------------------------------------
# Base Capability Adapter
# ---------------------------------------------------------------------------

class XRAdapter:
    """Base interface for vendor XR glasses drivers."""

    vendor_key: str = "generic"
    display_name: str = "XR Glasses"
    edid_tokens: tuple[str, ...] = ()

    def __init__(self, descriptor: dict[str, Any]):
        self.descriptor = descriptor
        self.path: str = str(descriptor.get("path", ""))
        self.connector: str = str(descriptor.get("connector", ""))

    def capabilities(self) -> dict[str, Any]:
        return {
            "supports_xr": True,
            "supports_rayneo": self.vendor_key == "rayneo",
            "xr_vendor": self.vendor_key,
            "xr_brightness_badge": "SW",
            "supports_sbs": False,
            "supports_refresh_toggle": False,
            "supported_refresh_rates": [60],
            "supports_wear_sensor": False,
            "supports_xr_volume": False,
            "supports_xr_audio_mode": False,
            "xr_audio_modes": [],
            "supports_standby": bool(self.connector),
        }

    def read_state(self, cache: dict[str, Any], brightness_only: bool = False) -> dict[str, Any]:
        kout = find_kscreen_output_for_connector(self.connector, self.edid_tokens)
        connector = (kout["connector"] if kout else "") or self.connector
        bri = int(cache.get("brightness", 60))
        if kout and kout.get("brightness") is not None and self.capabilities()["xr_brightness_badge"] != "HW":
            raw_b = float(kout["brightness"])
            bri = int(round(raw_b * 100)) if raw_b <= 1.0 else int(round(raw_b))
        state = {
            "brightness": bri,
            "power": bool(kout["enabled"]) if kout else True,
            "contrast": -1,
            "volume": int(cache.get("volume", -1)),
            "muted": None,
            "input": -1,
            "color_preset": -1,
            "hours": -1,
            "connector": connector,
            "sbs_enabled": bool(kout["sbs"]) if kout else False,
            "refresh_hz": int(kout["refresh_hz"]) if kout else 60,
            "wear_sensor_enabled": bool(cache.get("wear_sensor_enabled", True)),
            "xr_audio_mode": int(cache.get("audio_mode", 0)),
            "supports_contrast": False,
            "supports_volume": False,
            "supports_mute": False,
            "supports_input": False,
            "supports_color_preset": False,
            "supports_kvm": False,
            "inputs": [],
            "color_presets": [],
            "error": "",
        }
        state.update(self.capabilities())
        state["supports_standby"] = bool(connector)
        return state

    def set_property(self, prop: str, value: int, cache: dict[str, Any]) -> str:
        kout = find_kscreen_output_for_connector(self.connector, self.edid_tokens)
        connector = (kout["connector"] if kout else "") or self.connector
        if prop == "brightness":
            if not connector:
                return f"{self.display_name} KScreen output not found"
            pct = max(0, min(100, int(value)))
            err = kscreen_set_brightness(connector, pct)
            if not err:
                cache["brightness"] = pct
            return err
        if prop in ("power", "standby"):
            if not connector:
                return f"{self.display_name} KScreen output not found"
            want_on = bool(value) if prop == "power" else False
            return kscreen_set_power(connector, want_on)
        if prop == "refresh_hz":
            if not connector:
                return f"{self.display_name} KScreen output not found"
            hz = int(value)
            width = 3840 if (kout and kout.get("sbs")) else 1920
            return kscreen_set_mode(connector, width, 1080, hz)
        return f"Unsupported property '{prop}' for {self.display_name}"


# ---------------------------------------------------------------------------
# Adapter 1: RayNeo Air / GT Family (1bbb:af50, 3941:af50)
# ---------------------------------------------------------------------------

RAYNEO_FRAME_SIZE = 64
RAYNEO_CMD_DEVICE_INFO = 0x00
RAYNEO_CMD_IMU_START = 0x01
RAYNEO_CMD_IMU_STOP = 0x02
RAYNEO_CMD_MODE_3D_SBS = 0x06
RAYNEO_CMD_MODE_2D = 0x07
RAYNEO_CMD_BRIGHTNESS = 0x09        # PanelLunaSet (silent write; readback via 0x00[0x29])
RAYNEO_CMD_BRIGHTNESS_SAVE = 0x0D   # PanelLunaSave (commits staged brightness, returns 0xC8 ACK)
RAYNEO_CMD_PANEL_POWER_ON = 0x0E    # PanelPowerOn (returns 0xC8 ACK)
RAYNEO_CMD_PANEL_POWER_OFF = 0x0F   # PanelPowerOff (returns 0xC8 ACK)
RAYNEO_CMD_REFRESH_60HZ = 0x20
RAYNEO_CMD_REFRESH_120HZ = 0x21
RAYNEO_CMD_WEAR_SENSOR = 0x38
RAYNEO_CMD_AUDIO_MODE = 0x49        # SetAudioMode: 0=Standard, 1=Whisper, 2=Spatial
RAYNEO_CMD_AUDIO_VOLUME = 0x50      # SetAudioVolume: 0..(max_volume - 1)
RAYNEO_CMD_FUNC_SUPPORT = 0xE0      # AcquireDeviceFuncSupport (capability bitmap)
RAYNEO_REPORT_EVENT = 0xC8

# Measured on RayNeo Air 3s (Board 0x39 / PAU55): 0x00..0x14 (0..20) echo 1-to-1 in 0x00[0x29]
RAYNEO_BRI_MIN_STEP = 0
RAYNEO_BRI_MAX_STEP = 20

RAYNEO_AUDIO_MODES = [
    {"id": 0, "label": "Standard"},
    {"id": 1, "label": "Whisper"},
]


def rayneo_pct_to_step(percent: int, max_step: int = RAYNEO_BRI_MAX_STEP) -> int:
    """Map 0..100% slider to 0..20 RayNeo Air 3s hardware step (5% per step)."""
    pct = max(0, min(100, int(percent)))
    return max(RAYNEO_BRI_MIN_STEP, min(max_step, int(round((pct / 100.0) * max_step))))


def rayneo_step_to_pct(step: int, max_step: int = RAYNEO_BRI_MAX_STEP) -> int:
    """Map 0..20 RayNeo Air 3s hardware step back to 0..100%."""
    clamped = max(RAYNEO_BRI_MIN_STEP, min(max_step, int(step)))
    return int(round((clamped / max(1, max_step)) * 100.0))


def rayneo_vol_pct_to_step(percent: int, max_vol_count: int = 13) -> int:
    """Map 0..100% to 0..(max_vol_count - 1). Air 3s reports max_volume=13 (indices 0..12)."""
    max_idx = max(1, int(max_vol_count) - 1)
    pct = max(0, min(100, int(percent)))
    return int(round((pct / 100.0) * max_idx))


def rayneo_vol_step_to_pct(step: int, max_vol_count: int = 13) -> int:
    max_idx = max(1, int(max_vol_count) - 1)
    clamped = max(0, min(max_idx, int(step)))
    return int(round((clamped / max_idx) * 100.0))


def decode_rayneo_device_info(raw: bytes) -> dict[str, Any]:
    """Decode RayNeo 0x00 AcquireDeviceInfo 64-byte reply (measured on Air 3s board 0x39)."""
    if len(raw) < 63:
        return {}
    board_id = raw[9]
    hw_rev = bytes(b for b in raw[13:20] if 0x20 <= b <= 0x7E).decode("ascii", errors="ignore").strip()
    build_date = raw[0x18:0x24].split(b"\x00", 1)[0].decode("ascii", errors="ignore").strip()
    fw_ver = struct.unpack_from("<H", raw, 0x24)[0]
    frame_rate = raw[0x28]
    luminance = raw[0x29]
    volume_step = raw[0x2A]
    display_3d = bool(raw[0x2B])
    audio_mode = raw[0x2D]
    muted = bool(raw[0x2E])
    max_vol = raw[0x3D] if raw[0x3D] > 0 else 13
    dp_active = bool(raw[0x3E])
    return {
        "board_id": board_id,
        "board_id_hex": f"0x{board_id:02x}",
        "hw_rev": hw_rev,
        "device_type": raw[0x15],
        "build_date": build_date,
        "fw_ver": fw_ver,
        "frame_rate": frame_rate if frame_rate in (60, 72, 90, 120) else 60,
        "luminance_step": luminance,
        "brightness_pct": rayneo_step_to_pct(luminance),
        "volume_step": volume_step,
        "max_volume": max_vol,
        "volume_pct": rayneo_vol_step_to_pct(volume_step, max_vol),
        "sbs_enabled": display_3d,
        "audio_mode": audio_mode,
        "muted": muted,
        "dp_active": dp_active,
        "raw": raw[:24].hex(" "),
    }


class RayNeoHID:
    """Ephemeral /dev/hidraw client for RayNeo Air / GT XR glasses."""

    def __init__(self, dev_path: str, verbose: bool = False):
        self.dev_path = dev_path
        self.verbose = verbose
        self.fd = os.open(dev_path, os.O_RDWR | os.O_NONBLOCK)

    def close(self) -> None:
        try:
            os.close(self.fd)
        except OSError:
            pass

    def __enter__(self) -> "RayNeoHID":
        return self

    def __exit__(self, *_) -> None:
        self.close()

    @staticmethod
    def _build_packet(cmd: int, *args: int) -> bytes:
        pkt = bytearray(RAYNEO_FRAME_SIZE)
        pkt[0] = 0x66
        pkt[1] = cmd & 0xFF
        for idx, val in enumerate(args, start=2):
            if idx < RAYNEO_FRAME_SIZE:
                pkt[idx] = val & 0xFF
        return bytes(pkt)

    def _drain_rx(self) -> None:
        while True:
            r, _, _ = select.select([self.fd], [], [], 0.0)
            if not r:
                break
            try:
                os.read(self.fd, RAYNEO_FRAME_SIZE)
            except OSError:
                break

    def send_command(self, cmd: int, *args: int, wait_ack: bool = True, timeout: float = 0.4) -> bytes | None:
        with RAYNEO_HID_LOCK:
            self._drain_rx()
            pkt = self._build_packet(cmd, *args)
            if self.verbose:
                print(f"TX: {pkt[:16].hex(' ')}")
            os.write(self.fd, pkt)
            if not wait_ack:
                return None
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                rem = max(0.0, deadline - time.monotonic())
                r, _, _ = select.select([self.fd], [], [], rem)
                if not r:
                    break
                try:
                    raw = os.read(self.fd, RAYNEO_FRAME_SIZE)
                except BlockingIOError:
                    continue
                if len(raw) < 10 or raw[0] != 0x99:
                    continue
                if raw[1] == RAYNEO_REPORT_EVENT:
                    if self.verbose:
                        print(f"RX [0xC8]: {raw[:24].hex(' ')}")
                    if raw[8] == (cmd & 0xFF):
                        return raw
            return None

    def get_device_info(self) -> dict[str, Any]:
        ack = self.send_command(RAYNEO_CMD_DEVICE_INFO, wait_ack=True, timeout=0.45)
        if not ack:
            return {}
        return decode_rayneo_device_info(ack)

    def get_func_support(self) -> list[int]:
        """Query 0xE0 AcquireDeviceFuncSupport and return payload bytes [0..23]."""
        ack = self.send_command(RAYNEO_CMD_FUNC_SUPPORT, wait_ack=True, timeout=0.45)
        if not ack or len(ack) < 33:
            return []
        return list(ack[9:33])

    def set_brightness_step(self, step: int, commit: bool = True) -> int:
        """Stage brightness via silent 0x66 0x09 <step> and optionally commit via 0x66 0x0D."""
        lvl = max(RAYNEO_BRI_MIN_STEP, min(RAYNEO_BRI_MAX_STEP, int(step)))
        self.send_command(RAYNEO_CMD_BRIGHTNESS, lvl, wait_ack=False)
        if commit:
            time.sleep(0.015)
            self.send_command(RAYNEO_CMD_BRIGHTNESS_SAVE, 0x00, wait_ack=True, timeout=0.25)
        return lvl

    def set_brightness_percent(self, percent: int, commit: bool = True) -> int:
        return self.set_brightness_step(rayneo_pct_to_step(percent), commit=commit)

    def set_panel_power(self, enabled: bool) -> bool:
        """Native MCU OLED power toggle via 0x66 0x0E (ON) / 0x66 0x0F (OFF)."""
        cmd = RAYNEO_CMD_PANEL_POWER_ON if enabled else RAYNEO_CMD_PANEL_POWER_OFF
        ack = self.send_command(cmd, wait_ack=True, timeout=0.45)
        return ack is not None

    def set_sbs_mode(self, enabled: bool) -> bool:
        ack = self.send_command(RAYNEO_CMD_MODE_3D_SBS if enabled else RAYNEO_CMD_MODE_2D, wait_ack=True, timeout=0.5)
        return ack is not None

    def set_refresh_rate(self, hz: int) -> bool:
        if hz not in (60, 120):
            raise ValueError("RayNeo refresh rate must be 60 or 120")
        ack = self.send_command(RAYNEO_CMD_REFRESH_120HZ if hz == 120 else RAYNEO_CMD_REFRESH_60HZ, wait_ack=True, timeout=0.5)
        return ack is not None

    def set_wear_sensor(self, enabled: bool) -> bool:
        ack = self.send_command(RAYNEO_CMD_WEAR_SENSOR, 1 if enabled else 0, wait_ack=True, timeout=0.4)
        return ack is not None

    def set_volume_step(self, step: int, max_vol_count: int = 13) -> int:
        max_idx = max(1, int(max_vol_count) - 1)
        lvl = max(0, min(max_idx, int(step)))
        self.send_command(RAYNEO_CMD_AUDIO_VOLUME, lvl, wait_ack=False)
        return lvl

    def set_volume_percent(self, percent: int, max_vol_count: int = 13) -> int:
        return self.set_volume_step(rayneo_vol_pct_to_step(percent, max_vol_count), max_vol_count)

    def set_audio_mode(self, mode: int) -> bool:
        """Set audio mode: 0=Standard, 1=Whisper, 2=Spatial."""
        ack = self.send_command(RAYNEO_CMD_AUDIO_MODE, int(mode) & 0xFF, wait_ack=True, timeout=0.4)
        return ack is not None


class RayNeoAdapter(XRAdapter):
    vendor_key = "rayneo"
    display_name = "RayNeo Air"
    edid_tokens = ("SMARTGLASSES", "RAYNEO")

    def capabilities(self) -> dict[str, Any]:
        return {
            "supports_xr": True,
            "supports_rayneo": True,
            "xr_vendor": "rayneo",
            "xr_brightness_badge": "HW",
            "supports_sbs": True,
            "supports_refresh_toggle": True,
            "supported_refresh_rates": [60, 120],
            "supports_wear_sensor": True,
            "supports_xr_volume": True,
            "supports_xr_audio_mode": True,
            "xr_audio_modes": RAYNEO_AUDIO_MODES,
            "supports_standby": True,
        }

    def read_state(self, cache: dict[str, Any], brightness_only: bool = False) -> dict[str, Any]:
        state = super().read_state(cache, brightness_only=brightness_only)
        state["power"] = bool(cache.get("power", True)) and bool(state.get("power", True))
        if self.path:
            try:
                with RayNeoHID(self.path) as xr:
                    info = xr.get_device_info()
                    caps_raw = xr.get_func_support() if not brightness_only else cache.get("func_support", [])
                if info:
                    state["brightness"] = info["brightness_pct"]
                    state["volume"] = info["volume_pct"]
                    state["muted"] = info["muted"]
                    state["sbs_enabled"] = info["sbs_enabled"]
                    state["refresh_hz"] = info["frame_rate"]
                    state["xr_audio_mode"] = info["audio_mode"]
                    state["board_id"] = info["board_id_hex"]
                    state["hw_rev"] = info["hw_rev"]
                    state["fw_build_date"] = info["build_date"]
                    state["fw_ver"] = info["fw_ver"]
                    state["max_volume"] = info["max_volume"]
                    cache["brightness"] = info["brightness_pct"]
                    cache["volume"] = info["volume_pct"]
                    cache["max_volume"] = info["max_volume"]
                    cache["audio_mode"] = info["audio_mode"]
                if caps_raw:
                    cache["func_support"] = caps_raw
                    state["func_support"] = caps_raw
            except PermissionError as e:
                state["error"] = f"Permission denied ({e.filename}). Install udev/70-monitor-rgb.rules."
            except Exception as e:
                state["error"] = str(e)
        return state

    def set_property(self, prop: str, value: int, cache: dict[str, Any]) -> str:
        kout = find_kscreen_output_for_connector(self.connector, self.edid_tokens)
        connector = (kout["connector"] if kout else "") or self.connector
        try:
            if prop == "brightness":
                pct = max(0, min(100, int(value)))
                with RayNeoHID(self.path) as xr:
                    xr.set_brightness_percent(pct, commit=True)
                cache["brightness"] = pct
                return ""
            if prop in ("power", "standby"):
                want_on = bool(value) if prop == "power" else False
                conn = connector or self.connector
                err = ""
                if want_on and conn:
                    # Re-enable the DP output first so the MCU has a signal when the panel wakes.
                    err = kscreen_set_power(conn, True)
                with RayNeoHID(self.path) as xr:
                    xr.set_panel_power(want_on)
                if not want_on and conn:
                    # The MCU alone re-lights the OLED when it still sees an active DP signal,
                    # so also drop the DisplayPort output to keep the panel dark.
                    err = kscreen_set_power(conn, False)
                cache["power"] = want_on
                return err
            if prop == "dp_power":
                if not connector:
                    return "RayNeo KScreen output not found"
                want_on = bool(value)
                cache["power"] = want_on
                return kscreen_set_power(connector, want_on)
            if prop == "sbs":
                enabled = bool(value)
                with RayNeoHID(self.path) as xr:
                    xr.set_sbs_mode(enabled)
                if connector:
                    time.sleep(0.75)
                    kscreen_set_mode(connector, 3840 if enabled else 1920, 1080, 60)
                return ""
            if prop == "refresh_hz":
                hz = 120 if int(value) >= 100 else 60
                if kout and kout.get("sbs") and hz == 120:
                    return "120 Hz is unavailable in 3D SBS mode"
                with RayNeoHID(self.path) as xr:
                    xr.set_refresh_rate(hz)
                if connector:
                    time.sleep(0.4)
                    kscreen_set_mode(connector, 1920, 1080, hz)
                return ""
            if prop == "wear_sensor":
                enabled = bool(value)
                with RayNeoHID(self.path) as xr:
                    xr.set_wear_sensor(enabled)
                cache["wear_sensor_enabled"] = enabled
                return ""
            if prop == "volume":
                pct = max(0, min(100, int(value)))
                max_vol = int(cache.get("max_volume", 13))
                with RayNeoHID(self.path) as xr:
                    xr.set_volume_percent(pct, max_vol_count=max_vol)
                cache["volume"] = pct
                return ""
            if prop == "audio_mode":
                mode = max(0, min(2, int(value)))
                with RayNeoHID(self.path) as xr:
                    xr.set_audio_mode(mode)
                cache["audio_mode"] = mode
                return ""
            return f"Unsupported property '{prop}' for RayNeo HID"
        except Exception as e:
            return str(e)


# ---------------------------------------------------------------------------
# Adapter 2: XREAL Air / Air 2 / Air 2 Pro / Air 2 Ultra (VID 0x3318)
# ---------------------------------------------------------------------------

XREAL_MCU_GET_DISPLAY_MODE = 0x0007
XREAL_MCU_SET_DISPLAY_MODE = 0x0008
XREAL_MODE_2D_60 = 1
XREAL_MODE_SBS_60 = 3
XREAL_MODE_SBS_72 = 4
XREAL_MODE_2D_72 = 5
XREAL_MODE_2D_90 = 10
XREAL_MODE_2D_120 = 11


class XRealAirMCU:
    """
    Open-source HID MCU client for XREAL Air / Air 2 / Air 2 Pro / Air 2 Ultra (interface 4).
    Packet layout (64 bytes LE): [0xFD] [CRC32(4)] [len(2)] [req_id(4)] [ts(4)] [cmd(2)] [0x00*5] [data...]
    """

    def __init__(self, dev_path: str):
        self.dev_path = dev_path
        self.fd = os.open(dev_path, os.O_RDWR | os.O_NONBLOCK)
        self._req_id = 1

    def close(self) -> None:
        try:
            os.close(self.fd)
        except OSError:
            pass

    def __enter__(self) -> "XRealAirMCU":
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def _build_packet(self, cmd_id: int, data: bytes = b"") -> bytes:
        self._req_id += 1
        body = struct.pack("<HIIH5s", 17 + len(data), self._req_id, 0, cmd_id, bytes(5)) + data
        crc = zlib.crc32(body) & 0xFFFFFFFF
        pkt = bytearray(64)
        pkt[0] = 0xFD
        struct.pack_into("<I", pkt, 1, crc)
        pkt[5 : 5 + len(body)] = body
        return bytes(pkt)

    def send_command(self, cmd_id: int, data: bytes = b"", timeout: float = 0.4) -> bytes | None:
        pkt = self._build_packet(cmd_id, data)
        os.write(self.fd, pkt)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            rem = max(0.0, deadline - time.monotonic())
            r, _, _ = select.select([self.fd], [], [], rem)
            if not r:
                break
            try:
                raw = os.read(self.fd, 64)
            except BlockingIOError:
                continue
            if len(raw) >= 22 and raw[0] == 0xFD:
                resp_cmd = struct.unpack_from("<H", raw, 0x0F)[0]
                if resp_cmd == cmd_id:
                    return raw
        return None

    def set_display_mode(self, mode_code: int) -> bool:
        return self.send_command(XREAL_MCU_SET_DISPLAY_MODE, bytes([mode_code & 0xFF])) is not None


class XRealAirAdapter(XRAdapter):
    vendor_key = "xreal"
    display_name = "XREAL Air"
    edid_tokens = ("XREAL", "NREAL")

    def capabilities(self) -> dict[str, Any]:
        base = super().capabilities()
        base.update(
            {
                "xr_vendor": "xreal",
                "supports_sbs": bool(self.path),
                "supports_refresh_toggle": bool(self.path),
                "supported_refresh_rates": [60, 120],
            }
        )
        return base

    def set_property(self, prop: str, value: int, cache: dict[str, Any]) -> str:
        kout = find_kscreen_output_for_connector(self.connector, self.edid_tokens)
        connector = (kout["connector"] if kout else "") or self.connector
        try:
            if prop == "sbs" and self.path:
                enabled = bool(value)
                with XRealAirMCU(self.path) as mcu:
                    mcu.set_display_mode(XREAL_MODE_SBS_60 if enabled else XREAL_MODE_2D_60)
                if connector:
                    time.sleep(0.75)
                    kscreen_set_mode(connector, 3840 if enabled else 1920, 1080, 60)
                return ""
            if prop == "refresh_hz" and self.path:
                hz = 120 if int(value) >= 100 else 60
                if kout and kout.get("sbs") and hz == 120:
                    return "120 Hz is unavailable in 3D SBS mode"
                with XRealAirMCU(self.path) as mcu:
                    mcu.set_display_mode(XREAL_MODE_2D_120 if hz == 120 else XREAL_MODE_2D_60)
                if connector:
                    time.sleep(0.4)
                    kscreen_set_mode(connector, 1920, 1080, hz)
                return ""
            return super().set_property(prop, value, cache)
        except Exception as e:
            return str(e)


# ---------------------------------------------------------------------------
# Adapter 3 & 4: VITURE (35ca:*) & Rokid (04d2:162f) (KScreen Display Control)
# ---------------------------------------------------------------------------

class VitureAdapter(XRAdapter):
    vendor_key = "viture"
    display_name = "VITURE XR"
    edid_tokens = ("VITURE",)

    def capabilities(self) -> dict[str, Any]:
        base = super().capabilities()
        base.update(
            {
                "xr_vendor": "viture",
                "supports_refresh_toggle": bool(self.connector),
                "supported_refresh_rates": [60, 120],
            }
        )
        return base


class RokidAdapter(XRAdapter):
    vendor_key = "rokid"
    display_name = "Rokid XR"
    edid_tokens = ("ROKID",)

    def capabilities(self) -> dict[str, Any]:
        base = super().capabilities()
        base.update(
            {
                "xr_vendor": "rokid",
                "supports_refresh_toggle": bool(self.connector),
                "supported_refresh_rates": [60, 120],
            }
        )
        return base


# ---------------------------------------------------------------------------
# Device-Agnostic Discovery & Factory
# ---------------------------------------------------------------------------

RAYNEO_VID_PIDS = {
    ("1bbb", "af50"): "RayNeo Air 3s",
    ("3941", "af50"): "RayNeo GT",
}

XREAL_AIR_VID_PIDS = {
    ("3318", "0424"): "XREAL Air",
    ("3318", "0428"): "XREAL Air 2",
    ("3318", "0432"): "XREAL Air 2 Pro",
    ("3318", "0426"): "XREAL Air 2 Ultra",
}

VITURE_VID = "35ca"
ROKID_VID_PID = ("04d2", "162f")


def _match_drm_connector(vendor_key: str, drm_outputs: list[dict[str, Any]]) -> str:
    for out in drm_outputs:
        mfg = out["mfg"]
        prod = out["prod_code"]
        edid = out["edid"]
        if vendor_key == "rayneo":
            if b"SmartGlasses" in edid or b"RayNeo" in edid or (mfg == "TCL" and prod == 0x03D4):
                return out["connector"]
        elif vendor_key == "xreal":
            if mfg == "MRG" or b"XREAL" in edid or b"Nreal" in edid:
                return out["connector"]
        elif vendor_key == "viture":
            if b"VITURE" in edid or (mfg == "CVT" and b"VITURE" in edid.upper()):
                return out["connector"]
        elif vendor_key == "rokid":
            if mfg == "LBT" or b"Rokid" in edid or prod == 0x4753:
                return out["connector"]
    return ""


def discover_xr_glasses() -> list[dict[str, Any]]:
    """Discover all connected supported XR glasses across USB HID + sysfs DRM EDID."""
    hid_devs = _scan_hidraw_devices()
    drm_outputs = _scan_drm_edids()
    discovered: list[dict[str, Any]] = []
    seen_keys: set[str] = set()

    for d in hid_devs:
        pair = (d["vid"], d["pid"])
        if pair in RAYNEO_VID_PIDS:
            suffix = d["serial"] or d["hidraw"]
            key = f"rayneo:{suffix}"
            if key in seen_keys:
                continue
            seen_keys.add(key)
            conn = _match_drm_connector("rayneo", drm_outputs)
            discovered.append(
                {
                    "id": f"xr_glasses:rayneo:{suffix}",
                    "name": RAYNEO_VID_PIDS[pair],
                    "backend": "xr_glasses",
                    "xr_vendor": "rayneo",
                    "backend_label": f"RayNeo HID ({d['path']})",
                    "path": d["path"],
                    "serial": d["serial"],
                    "connector": conn,
                }
            )

    xreal_candidates = [d for d in hid_devs if (d["vid"], d["pid"]) in XREAL_AIR_VID_PIDS]
    if xreal_candidates:
        mcu = next((d for d in xreal_candidates if d["interface"] == "4"), xreal_candidates[0])
        pair = (mcu["vid"], mcu["pid"])
        suffix = mcu["serial"] or mcu["hidraw"]
        conn = _match_drm_connector("xreal", drm_outputs)
        discovered.append(
            {
                "id": f"xr_glasses:xreal:{suffix}",
                "name": XREAL_AIR_VID_PIDS[pair],
                "backend": "xr_glasses",
                "xr_vendor": "xreal",
                "backend_label": f"XREAL MCU HID ({mcu['path']})",
                "path": mcu["path"],
                "serial": mcu["serial"],
                "connector": conn,
            }
        )

    viture_devs = [d for d in hid_devs if d["vid"] == VITURE_VID]
    if viture_devs:
        d = viture_devs[0]
        suffix = d["serial"] or d["pid"]
        conn = _match_drm_connector("viture", drm_outputs)
        discovered.append(
            {
                "id": f"xr_glasses:viture:{suffix}",
                "name": d["name"] or "VITURE XR Glasses",
                "backend": "xr_glasses",
                "xr_vendor": "viture",
                "backend_label": f"VITURE XR ({conn or d['path']})",
                "path": d["path"],
                "serial": d["serial"],
                "connector": conn,
            }
        )

    rokid_devs = [d for d in hid_devs if (d["vid"], d["pid"]) == ROKID_VID_PID]
    if rokid_devs:
        d = rokid_devs[0]
        suffix = d["serial"] or d["hidraw"]
        conn = _match_drm_connector("rokid", drm_outputs)
        discovered.append(
            {
                "id": f"xr_glasses:rokid:{suffix}",
                "name": d["name"] or "Rokid XR Glasses",
                "backend": "xr_glasses",
                "xr_vendor": "rokid",
                "backend_label": f"Rokid XR ({conn or d['path']})",
                "path": d["path"],
                "serial": d["serial"],
                "connector": conn,
            }
        )

    return discovered


def get_adapter(descriptor: dict[str, Any]) -> XRAdapter:
    vendor = str(descriptor.get("xr_vendor", "generic")).lower()
    if vendor == "rayneo":
        return RayNeoAdapter(descriptor)
    if vendor == "xreal":
        return XRealAirAdapter(descriptor)
    if vendor == "viture":
        return VitureAdapter(descriptor)
    if vendor == "rokid":
        return RokidAdapter(descriptor)
    return XRAdapter(descriptor)


def main() -> int:
    parser = argparse.ArgumentParser(description="Device-agnostic XR glasses controller (RayNeo / XREAL / VITURE / Rokid).")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="action", required=True)

    sub.add_parser("detect", help="Discover all connected XR glasses and their DRM/KScreen outputs")
    sub.add_parser("probe", help="Inspect first connected XR headset, live hardware state, and KScreen state")

    p_bri = sub.add_parser("brightness", help="Set display brightness (0-100%%)")
    p_bri.add_argument("value", type=int)

    p_vol = sub.add_parser("volume", help="Set hardware audio volume (0-100%%)")
    p_vol.add_argument("value", type=int)

    p_am = sub.add_parser("audio-mode", help="Set audio mode (standard, whisper, spatial)")
    p_am.add_argument("mode", choices=["standard", "whisper", "spatial"])

    p_pwr = sub.add_parser("power", help="Toggle native MCU panel power (on/off)")
    p_pwr.add_argument("mode", choices=["on", "off"])

    p_dp = sub.add_parser("dp-power", help="Toggle DisplayPort output via KScreen (on/off)")
    p_dp.add_argument("mode", choices=["on", "off"])

    p_sbs = sub.add_parser("sbs", help="Switch between 2D and 3D SBS")
    p_sbs.add_argument("mode", choices=["on", "off"])

    p_hz = sub.add_parser("refresh", help="Switch panel refresh rate (60 or 120 Hz)")
    p_hz.add_argument("hz", type=int, choices=[60, 120])

    p_wear = sub.add_parser("wear-sensor", help="Enable or disable proximity auto-sleep sensor (RayNeo)")
    p_wear.add_argument("mode", choices=["on", "off"])

    p_raw = sub.add_parser("probe-cmd", help="Send raw RayNeo 0x66 <hex...> command and print 0xC8 reply")
    p_raw.add_argument("hex_bytes", nargs="+")

    args = parser.parse_args()
    found = discover_xr_glasses()

    if args.action == "detect":
        out = []
        for desc in found:
            adapter = get_adapter(desc)
            out.append(
                {
                    "descriptor": desc,
                    "capabilities": adapter.capabilities(),
                    "kscreen": find_kscreen_output_for_connector(desc.get("connector", ""), adapter.edid_tokens),
                }
            )
        print(json.dumps(out, indent=2))
        return 0 if out else 1

    if not found:
        print("No supported XR glasses detected.", file=sys.stderr)
        return 1

    desc = found[0]
    adapter = get_adapter(desc)
    cache: dict[str, Any] = {"brightness": 60, "wear_sensor_enabled": True}

    if args.action == "probe":
        state = adapter.read_state(cache, brightness_only=False)
        kout = find_kscreen_output_for_connector(desc.get("connector", ""), adapter.edid_tokens)
        print(json.dumps({"descriptor": desc, "state": state, "kscreen": kout}, indent=2))
        return 0

    if args.action == "probe-cmd":
        if desc.get("xr_vendor") != "rayneo":
            print("probe-cmd is currently RayNeo-specific.", file=sys.stderr)
            return 1
        raw_vals = [int(x, 16) for x in args.hex_bytes]
        with RayNeoHID(desc["path"], verbose=args.verbose) as xr:
            ack = xr.send_command(raw_vals[0], *raw_vals[1:], wait_ack=True, timeout=0.8)
            print(f"ACK: {ack[:24].hex(' ')}" if ack else "No matching 0xC8 ACK within 0.8s")
        return 0

    audio_map = {"standard": 0, "whisper": 1, "spatial": 2}
    prop_map = {
        "brightness": ("brightness", getattr(args, "value", 60)),
        "volume": ("volume", getattr(args, "value", 50)),
        "audio-mode": ("audio_mode", audio_map.get(getattr(args, "mode", "standard"), 0)),
        "power": ("power", 1 if getattr(args, "mode", "on") == "on" else 0),
        "dp-power": ("dp_power", 1 if getattr(args, "mode", "on") == "on" else 0),
        "sbs": ("sbs", 1 if getattr(args, "mode", "off") == "on" else 0),
        "refresh": ("refresh_hz", getattr(args, "hz", 60)),
        "wear-sensor": ("wear_sensor", 1 if getattr(args, "mode", "on") == "on" else 0),
    }
    prop, val = prop_map[args.action]
    err = adapter.set_property(prop, val, cache)
    if err:
        print(err, file=sys.stderr)
        return 1
    print(f"{desc['name']}: {prop} -> {val}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
