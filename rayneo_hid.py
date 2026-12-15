#!/usr/bin/env python3
"""
USB HID & KScreen controller for RayNeo Air 3s / 3s Pro / 4 Pro XR glasses (VID 0x1BBB, PID 0xAF50).

Protocol notes:
- Communication uses 64-byte vendor HID reports over /dev/hidrawX (Usage Page 0xFF00).
- Host -> Glasses commands use prefix 0x66 <cmd> [arg...].
- Glasses -> Host reports use prefix 0x99 <type>:
    * 0x65: IMU + Magnetometer + Temp + Proximity + Ambient Light sensor packet.
    * 0xC8: Command ACKs, device info (subcmd 0x00), and temple button / state events.
- Confirmed host commands on RayNeo Air 3s (Board 0x39 / PAU55):
    * 0x00:       Request device info block (board ID, hardware revision string).
    * 0x01 / 0x02: Start / stop IMU streaming.
    * 0x06 / 0x07: Switch to 3D SBS (3840x1080 @ 60 Hz) / 2D (1920x1080).
    * 0x09 <lvl>:  Set native hardware OLED brightness step (1..BRIGHTNESS_MAX_STEP).
    * 0x20 / 0x21: Panel refresh rate 60 Hz / 120 Hz (2D mode only).
    * 0x38 0/1:   Proximity wear auto-sleep sensor OFF / ON.
- Display power & mode sync:
    * Air 3s does not expose VESA DDC/CI over DP AUX.
    * Panel power (DP output disable/enable) and Wayland mode sync are handled via
      KDE KScreen (`kscreen-doctor`), matched strictly by EDID (TCL / SmartGlasses / 0x03d4).

Zero external dependencies: uses Linux /dev/hidraw, sysfs, and optional kscreen-doctor CLI.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import select
import shutil
import stat
import subprocess
import sys
import time
from typing import Any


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

VID = "00001BBB"
PID = "0000AF50"
FRAME_SIZE = 64

# Confirmed RayNeo HID command opcodes (Host -> Glasses: 0x66 <opcode> [value])
CMD_DEVICE_INFO = 0x00
CMD_IMU_START = 0x01
CMD_IMU_STOP = 0x02
CMD_MODE_3D_SBS = 0x06
CMD_MODE_2D = 0x07
CMD_BRIGHTNESS = 0x09
CMD_REFRESH_60HZ = 0x20
CMD_REFRESH_120HZ = 0x21
CMD_WEAR_SENSOR = 0x38

# Glasses -> Host report types (0x99 <type>)
REPORT_IMU = 0x65
REPORT_EVENT = 0xC8

# Hardware brightness step range observed on Air 3s (0x01..0x0b; update if firmware supports up to 0x14)
BRIGHTNESS_MIN_STEP = 1
BRIGHTNESS_MAX_STEP = 11


class RayNeoProtocolError(RuntimeError):
    """Raised when a RayNeo HID device fails to respond or returns invalid frames."""


def pct_to_hw_step(percent: int, max_step: int = BRIGHTNESS_MAX_STEP) -> int:
    """Map 0..100% UI slider value to RayNeo hardware brightness step (1..max_step)."""
    pct = max(0, min(100, int(percent)))
    span = max(1, max_step - BRIGHTNESS_MIN_STEP)
    return BRIGHTNESS_MIN_STEP + int(round((pct / 100.0) * span))


def hw_step_to_pct(step: int, max_step: int = BRIGHTNESS_MAX_STEP) -> int:
    """Map RayNeo hardware brightness step (1..max_step) back to 0..100%."""
    clamped = max(BRIGHTNESS_MIN_STEP, min(max_step, int(step)))
    span = max(1, max_step - BRIGHTNESS_MIN_STEP)
    return int(round(((clamped - BRIGHTNESS_MIN_STEP) / span) * 100.0))


def discover_rayneo_hid() -> list[dict[str, Any]]:
    """Discover connected RayNeo Air glasses /dev/hidraw* nodes via sysfs uevent."""
    found: list[dict[str, Any]] = []
    for uevent_path in sorted(glob.glob("/sys/class/hidraw/hidraw*/device/uevent")):
        try:
            with open(uevent_path, "r", encoding="utf-8", errors="ignore") as f:
                raw = f.read()
        except OSError:
            continue

        upper = raw.upper()
        if f"HID_ID=0003:{VID}:{PID}" not in upper:
            continue

        hidraw_name = uevent_path.split("/")[4]
        dev_path = f"/dev/{hidraw_name}"
        hid_name = "RayNeo Air 3s"
        hid_uniq = ""
        for line in raw.splitlines():
            if line.startswith("HID_NAME="):
                val = line.split("=", 1)[1].strip()
                if val:
                    hid_name = val
            elif line.startswith("HID_UNIQ="):
                hid_uniq = line.split("=", 1)[1].strip()

        found.append(
            {
                "path": dev_path,
                "hidraw": hidraw_name,
                "name": "RayNeo Air 3s",
                "raw_name": hid_name,
                "serial": hid_uniq,
                "vid": "1bbb",
                "pid": "af50",
            }
        )
    return found


def find_kscreen_output() -> dict[str, Any] | None:
    """
    Locate the RayNeo glasses KScreen Wayland output by EDID/name (TCL / SmartGlasses / 0x03d4).
    Returns dict with connector (e.g. 'DP-3'), enabled, width, height, refresh_hz, sbs, or None.
    """
    exe = shutil.which("kscreen-doctor")
    env = resolve_wayland_env() if exe else None
    if not exe or env is None:
        return None
    try:
        proc = subprocess.run(
            [exe, "-j"],
            capture_output=True,
            text=True,
            timeout=3.0,
            check=False,
            env=env,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        data = json.loads(proc.stdout)
    except Exception:
        return None

    for out in data.get("outputs", []):
        name = str(out.get("name", ""))
        blob = json.dumps(out).upper()
        if "SMARTGLASSES" in blob or "RAYNEO" in blob or ('"TCL"' in blob and ("980" in blob or "03D4" in blob)):
            modes = out.get("modes", [])
            cur_id = out.get("currentModeId")
            cur_mode = next((m for m in modes if m.get("id") == cur_id), None)
            width = cur_mode.get("size", {}).get("width", 1920) if cur_mode else 1920
            height = cur_mode.get("size", {}).get("height", 1080) if cur_mode else 1080
            refresh = round(float(cur_mode.get("refreshRate", 60.0))) if cur_mode else 60
            return {
                "connector": name,
                "enabled": bool(out.get("enabled", True)),
                "width": width,
                "height": height,
                "refresh_hz": refresh,
                "sbs": width >= 3840,
                "modes": modes,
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
    proc = subprocess.run(
        [exe, f"output.{connector}.{action}"],
        capture_output=True,
        text=True,
        timeout=4.0,
        check=False,
        env=env,
    )
    return "" if proc.returncode == 0 else (proc.stderr or proc.stdout).strip()


def kscreen_set_mode(connector: str, width: int, height: int, hz: int) -> str:
    exe = shutil.which("kscreen-doctor")
    if not exe:
        return "kscreen-doctor not installed"
    env = resolve_wayland_env()
    if env is None:
        return "No active Wayland/X11 display session for kscreen-doctor"
    proc = subprocess.run(
        [exe, f"output.{connector}.mode.{width}x{height}@{hz}"],
        capture_output=True,
        text=True,
        timeout=4.0,
        check=False,
        env=env,
    )
    return "" if proc.returncode == 0 else (proc.stderr or proc.stdout).strip()


class RayNeoHID:
    """
    Ephemeral context-managed /dev/hidraw client for RayNeo Air glasses (1BBB:AF50).
    Keep connections short-lived in daemons so external IMU / OpenTrack scripts stay unblocked.
    """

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
        pkt = bytearray(FRAME_SIZE)
        pkt[0] = 0x66
        pkt[1] = cmd & 0xFF
        for idx, val in enumerate(args, start=2):
            if idx < FRAME_SIZE:
                pkt[idx] = val & 0xFF
        return bytes(pkt)

    def _drain_rx(self) -> None:
        while True:
            r, _, _ = select.select([self.fd], [], [], 0.0)
            if not r:
                break
            try:
                os.read(self.fd, FRAME_SIZE)
            except OSError:
                break

    def send_command(self, cmd: int, *args: int, wait_ack: bool = True, timeout: float = 0.4) -> bytes | None:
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
                raw = os.read(self.fd, FRAME_SIZE)
            except BlockingIOError:
                continue
            if len(raw) < 10 or raw[0] != 0x99:
                continue
            if raw[1] == REPORT_EVENT:
                if self.verbose:
                    print(f"RX [0xC8]: {raw[:24].hex(' ')}")
                if raw[8] == (cmd & 0xFF):
                    return raw
        return None

    def get_device_info(self) -> dict[str, Any]:
        ack = self.send_command(CMD_DEVICE_INFO, wait_ack=True, timeout=0.5)
        if not ack:
            return {"board_id": None, "board_id_hex": "", "hw_rev": "", "raw": ""}
        board_id = ack[9]
        ascii_chunk = bytes(b for b in ack[13:20] if 0x20 <= b <= 0x7E).decode("ascii", errors="ignore").strip()
        return {
            "board_id": board_id,
            "board_id_hex": f"0x{board_id:02x}",
            "hw_rev": ascii_chunk,
            "raw": ack[:24].hex(" "),
        }

    def set_brightness_step(self, step: int) -> int:
        """Set native hardware OLED brightness step (1..BRIGHTNESS_MAX_STEP) via 0x66 0x09."""
        lvl = max(BRIGHTNESS_MIN_STEP, min(BRIGHTNESS_MAX_STEP, int(step)))
        self.send_command(CMD_BRIGHTNESS, lvl, wait_ack=True, timeout=0.35)
        return lvl

    def set_brightness_percent(self, percent: int) -> int:
        """Set native hardware OLED brightness from 0..100% slider scale."""
        step = pct_to_hw_step(percent)
        return self.set_brightness_step(step)

    def set_sbs_mode(self, enabled: bool) -> bool:
        cmd = CMD_MODE_3D_SBS if enabled else CMD_MODE_2D
        ack = self.send_command(cmd, wait_ack=True, timeout=0.5)
        return ack is not None

    def set_refresh_rate(self, hz: int) -> bool:
        if hz not in (60, 120):
            raise ValueError("RayNeo refresh rate must be 60 or 120")
        cmd = CMD_REFRESH_120HZ if hz == 120 else CMD_REFRESH_60HZ
        ack = self.send_command(cmd, wait_ack=True, timeout=0.5)
        return ack is not None

    def set_wear_sensor(self, enabled: bool) -> bool:
        ack = self.send_command(CMD_WEAR_SENSOR, 1 if enabled else 0, wait_ack=True, timeout=0.4)
        return ack is not None


def main() -> int:
    parser = argparse.ArgumentParser(description="Control RayNeo Air 3s XR glasses (1BBB:AF50).")
    parser.add_argument("--device", help="Explicit /dev/hidrawX path")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="action", required=True)

    sub.add_parser("detect", help="Print detected RayNeo HID path and KScreen output")
    sub.add_parser("probe", help="Query device info and KScreen display state")

    p_bri = sub.add_parser("brightness", help="Set native hardware brightness (0-100%%)")
    p_bri.add_argument("value", type=int)

    p_step = sub.add_parser("brightness-step", help=f"Set raw hardware brightness step ({BRIGHTNESS_MIN_STEP}-{BRIGHTNESS_MAX_STEP})")
    p_step.add_argument("step", type=int)

    p_sbs = sub.add_parser("sbs", help="Switch between 2D (1920x1080) and 3D SBS (3840x1080)")
    p_sbs.add_argument("mode", choices=["on", "off"])

    p_hz = sub.add_parser("refresh", help="Switch panel refresh rate (60 or 120 Hz)")
    p_hz.add_argument("hz", type=int, choices=[60, 120])

    p_wear = sub.add_parser("wear-sensor", help="Enable or disable proximity auto-sleep sensor")
    p_wear.add_argument("mode", choices=["on", "off"])

    p_pwr = sub.add_parser("power", help="Enable or disable DisplayPort output via KScreen")
    p_pwr.add_argument("mode", choices=["on", "off"])

    p_raw = sub.add_parser("probe-cmd", help="Send raw 0x66 <hex bytes...> and print 0xC8 replies")
    p_raw.add_argument("hex_bytes", nargs="+", help="Hex bytes after 0x66 (e.g. 09 05)")

    args = parser.parse_args()
    devices = discover_rayneo_hid()
    dev_path = args.device or (devices[0]["path"] if devices else "")
    kout = find_kscreen_output()

    if args.action == "detect":
        print(json.dumps({"hid": devices, "kscreen": kout}, indent=2))
        return 0 if devices else 1

    if args.action == "power":
        if not kout:
            print("RayNeo KScreen output not found.", file=sys.stderr)
            return 1
        err = kscreen_set_power(kout["connector"], args.mode == "on")
        if err:
            print(err, file=sys.stderr)
            return 1
        return 0

    if not dev_path:
        print("RayNeo glasses (1BBB:AF50) not found.", file=sys.stderr)
        return 1

    try:
        with RayNeoHID(dev_path, verbose=args.verbose) as xr:
            if args.action == "probe":
                print(json.dumps({"hid": dev_path, "info": xr.get_device_info(), "kscreen": kout}, indent=2))
            elif args.action == "brightness":
                step = xr.set_brightness_percent(args.value)
                print(f"Set hardware brightness: {args.value}% (step {step}/{BRIGHTNESS_MAX_STEP})")
            elif args.action == "brightness-step":
                step = xr.set_brightness_step(args.step)
                print(f"Set hardware brightness step: {step}/{BRIGHTNESS_MAX_STEP}")
            elif args.action == "sbs":
                enabled = args.mode == "on"
                xr.set_sbs_mode(enabled)
                if kout:
                    time.sleep(0.75)
                    kscreen_set_mode(kout["connector"], 3840 if enabled else 1920, 1080, 60)
            elif args.action == "refresh":
                xr.set_refresh_rate(args.hz)
                if kout and not kout.get("sbs"):
                    time.sleep(0.4)
                    kscreen_set_mode(kout["connector"], 1920, 1080, args.hz)
            elif args.action == "wear-sensor":
                xr.set_wear_sensor(args.mode == "on")
            elif args.action == "probe-cmd":
                raw_vals = [int(x, 16) for x in args.hex_bytes]
                ack = xr.send_command(raw_vals[0], *raw_vals[1:], wait_ack=True, timeout=0.8)
                print(f"ACK: {ack[:24].hex(' ')}" if ack else "No matching 0xC8 ACK within 0.8s")
    except PermissionError:
        print(f"Permission denied opening {dev_path}. Install udev/70-monitor-rgb.rules.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
