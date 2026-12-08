#!/usr/bin/env python3
"""
USB HID-I2C DDC/CI controller for LG monitors (VID 0x043E, PIDs 0x9A8A / 0x9A39 / 0x9A40).

Tunnels standard VESA MCCS / DDC/CI VCP packets over USB HID Usage Page 0xFF00 (Interface 0,
"HID I2C") to I2C slave address 0x37. This bypasses DisplayPort MST hub and docking station
DDC/CI passthrough limitations while exposing full hardware controls (brightness, contrast,
input source, headphone volume, audio mute, color preset, panel usage hours, and standby).

Zero external dependencies: uses only the Python standard library and Linux /dev/hidraw*.
"""

from __future__ import annotations

import argparse
import glob
import os
import select
import sys
import time

LG_VID = "043E"
LG_HID_I2C_PIDS = ("9A8A", "9A39", "9A40")
HID_I2C_PREFIX = bytes([0x06, 0x00, 0xFF])  # Usage Page (Vendor Defined 0xFF00)

INPUT_MAP_MCCS: dict[str, int] = {
    "dp": 0x0F,
    "dp1": 0x0F,
    "dp2": 0x10,
    "hdmi1": 0x11,
    "hdmi2": 0x12,
    "usbc": 0x1B,
}

INPUT_LABELS_MCCS: dict[int, str] = {
    0x0F: "DP 1",
    0x10: "DP 2",
    0x11: "HDMI 1",
    0x12: "HDMI 2",
    0x1B: "USB-C",
}

INPUT_MAP_LG_F4: dict[str, int] = {
    "auto": 0x00,
    "hdmi1": 0x90,
    "hdmi2": 0x91,
    "dp": 0xD0,
    "dp1": 0xD0,
    "dp2": 0xD1,
    "usbc": 0xD2,
}

COLOR_PRESETS_MCCS: dict[int, str] = {
    0x04: "5000K",
    0x05: "6500K (Warm)",
    0x06: "7500K",
    0x08: "9300K (Cool)",
    0x0B: "User Color",
}

KNOWN_VCPS: dict[int, str] = {
    0x10: "Screen Brightness",
    0x12: "Contrast",
    0x14: "Color Preset",
    0x15: "LG Picture Mode",
    0x16: "Video Gain (Red)",
    0x18: "Video Gain (Green)",
    0x1A: "Video Gain (Blue)",
    0x60: "Input Source (MCCS)",
    0x62: "Audio Volume",
    0x8D: "Audio Mute",
    0xC0: "Display Usage Time (Hours)",
    0xD6: "Power Mode",
    0xDF: "VCP Version",
    0xF4: "LG Input Switch",
    0xF5: "LG Response Time / Overdrive",
    0xF6: "LG Game Adjust",
}


def discover_lg_hid_i2c() -> list[dict[str, str]]:
    """Enumerate all LG USB HID-I2C monitor bridges connected to the host."""
    found: list[dict[str, str]] = []
    for sys_path in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
        uevent_path = os.path.join(sys_path, "device", "uevent")
        rdesc_path = os.path.join(sys_path, "device", "report_descriptor")
        try:
            with open(uevent_path, "r", encoding="utf-8") as f:
                uevent = f.read()
            uevent_up = uevent.upper()
            if not any(f"0000{LG_VID}:0000{pid}" in uevent_up for pid in LG_HID_I2C_PIDS):
                continue
            with open(rdesc_path, "rb") as f:
                if f.read(3) != HID_I2C_PREFIX:
                    continue
        except OSError:
            continue

        name = "LG Monitor"
        serial = ""
        for line in uevent.splitlines():
            if line.startswith("HID_NAME="):
                raw_name = line.split("=", 1)[1].strip()
                name = raw_name.replace("Monitor Controls", "UltraGear Monitor").strip()
            elif line.startswith("HID_UNIQ="):
                serial = line.split("=", 1)[1].strip()
        found.append(
            {
                "path": "/dev/" + os.path.basename(sys_path),
                "name": name,
                "serial": serial,
            }
        )
    return found


def find_hid_i2c() -> str:
    """Return the first LG USB HID-I2C /dev/hidrawX path."""
    devs = discover_lg_hid_i2c()
    if devs:
        return devs[0]["path"]
    raise FileNotFoundError(
        "Could not find LG Monitor Controls HID-I2C interface (Usage Page 0xFF00)."
    )


def ddc_checksum(seed: int, data: list[int]) -> int:
    """Compute standard DDC/CI XOR checksum."""
    s = seed
    for b in data:
        s ^= b
    return s & 0xFF


class LGHidI2C:
    """Context-managed USB HID-to-I2C DDC/CI session on /dev/hidrawX."""

    def __init__(self, dev_path: str, verbose: bool = False):
        self.dev_path = dev_path
        self.verbose = verbose
        self.fd = os.open(dev_path, os.O_RDWR | os.O_NONBLOCK)

    def close(self) -> None:
        try:
            os.close(self.fd)
        except OSError:
            pass

    def __enter__(self) -> "LGHidI2C":
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def _drain_rx(self) -> None:
        """Discard any unread packets from prior transactions before issuing a new command."""
        while True:
            rlist, _, _ = select.select([self.fd], [], [], 0.0)
            if not rlist:
                break
            try:
                os.read(self.fd, 64)
            except BlockingIOError:
                break

    def _write64(self, pkt: list[int]) -> None:
        buf = bytes(pkt + [0] * (64 - len(pkt)))[:64]
        if self.verbose:
            print(f"TX: {buf[:20].hex()}...")
        os.write(self.fd, b"\x00" + buf)

    def _read64(self, timeout: float = 0.25) -> bytes:
        rlist, _, _ = select.select([self.fd], [], [], timeout)
        if not rlist:
            return b""
        data = os.read(self.fd, 64)
        if self.verbose:
            print(f"RX: {data[:24].hex()}...")
        return data

    def _send_ddc(self, src_addr: int, payload: list[int], expected_back: int = 0x0B) -> bytes:
        self._drain_rx()
        body = [src_addr, 0x80 | len(payload)] + payload
        body.append(ddc_checksum(0x6E, body))

        # Step 1: I2C write transaction to DDC/CI slave 0x37.
        tx = [0x08, 0x01, 0x55, 0x03, len(body), 0x00, 0x03, 0x37] + body
        self._write64(tx)
        time.sleep(0.04)

        # Step 2: I2C read request from DDC/CI slave 0x37.
        rx_req = [0x08, 0x02, 0x55, 0x04, expected_back, 0x00, 0x0B, 0x37] + body
        self._write64(rx_req)
        return self._read64(0.25)

    def get_vcp(self, vcp: int, retries: int = 3) -> tuple[int, int] | None:
        """Read a VCP register; returns (current_value, max_value) or None on timeout."""
        for _ in range(retries):
            data = self._send_ddc(0x51, [0x01, vcp], expected_back=0x0B)
            if len(data) < 14:
                time.sleep(0.03)
                continue
            data_len = data[5] & 0x7F
            if data_len <= 0 or 5 + data_len + 2 > len(data):
                continue
            chk = ddc_checksum(0x6E ^ 0x50, list(data[5 : 5 + data_len + 2]))
            if chk == 0 and data[8] == vcp:
                max_val = (data[10] << 8) | data[11]
                cur_val = (data[12] << 8) | data[13]
                return cur_val, max_val
            time.sleep(0.03)
        return None

    def set_vcp(self, vcp: int, val: int, vendor_50: bool = False) -> bytes:
        """Write a 16-bit value to a VCP register (using 0x50 source for LG vendor commands)."""
        src = 0x50 if vendor_50 else 0x51
        expected = 0x26 if vendor_50 else 0x0B
        return self._send_ddc(src, [0x03, vcp, (val >> 8) & 0xFF, val & 0xFF], expected_back=expected)

    def get_capabilities(self) -> str:
        """Read and reassemble the full DDC/CI Capabilities String (command 0xF3)."""
        chunks = []
        offset = 0
        for _ in range(64):
            data = self._send_ddc(0x51, [0xF3, (offset >> 8) & 0xFF, offset & 0xFF], expected_back=0x26)
            if len(data) < 10:
                break
            data_len = data[5] & 0x7F
            if data_len <= 3 or data[6] != 0xE3:
                break
            chunk = data[9 : 6 + data_len]
            if not chunk:
                break
            chunks.append(chunk)
            offset += len(chunk)
            if len(chunk) < 32:
                break
        return b"".join(chunks).decode("ascii", errors="replace").strip("\x00")


def main() -> int:
    parser = argparse.ArgumentParser(description="Control LG monitor DDC/CI settings over USB HID-I2C.")
    parser.add_argument("--device", help="Explicit /dev/hidrawX path (auto-detected if omitted)")
    parser.add_argument("-v", "--verbose", action="store_true", help="Print raw TX/RX hex")
    sub = parser.add_subparsers(dest="action", required=True)

    sub.add_parser("detect", help="Print LG HID-I2C device path")
    sub.add_parser("probe", help="Read common VCP codes to see what responds")
    sub.add_parser("capabilities", help="Read DDC/CI capabilities string over USB")

    p_get = sub.add_parser("get", help="Read a VCP code (hex, e.g. 10 for brightness)")
    p_get.add_argument("vcp")

    p_set = sub.add_parser("set", help="Set a VCP code (hex) to a value")
    p_set.add_argument("vcp")
    p_set.add_argument("value", type=lambda x: int(x, 0))
    p_set.add_argument("--vendor", action="store_true", help="Use LG 0x50 address instead of standard 0x51")

    p_bri = sub.add_parser("brightness", help="Get or set screen brightness (0-100)")
    p_bri.add_argument("value", nargs="?", type=int)

    p_con = sub.add_parser("contrast", help="Get or set contrast (0-100)")
    p_con.add_argument("value", nargs="?", type=int)

    p_vol = sub.add_parser("volume", help="Get or set headphone volume (0-100)")
    p_vol.add_argument("value", nargs="?", type=int)

    p_mute = sub.add_parser("mute", help="Set audio mute (on/off)")
    p_mute.add_argument("state", choices=["on", "off"])

    p_in = sub.add_parser("input", help="Switch monitor input (dp, dp2, hdmi1, hdmi2, usbc)")
    p_in.add_argument("source", choices=sorted(INPUT_MAP_MCCS.keys()))
    p_in.add_argument("--lg-f4", action="store_true", help="Use LG vendor 0xF4 instead of MCCS 0x60")

    sub.add_parser("standby", help="Put monitor into standby (VCP 0xD6 = 0x04)")

    args = parser.parse_args()
    dev = args.device or find_hid_i2c()

    if args.action == "detect":
        print(dev)
        return 0

    try:
        with LGHidI2C(dev, args.verbose) as mon:
            if args.action == "probe":
                print(f"Probing VCP codes over USB HID-I2C ({dev})...")
                for code, name in KNOWN_VCPS.items():
                    res = mon.get_vcp(code, retries=2)
                    if res is not None:
                        print(f"  0x{code:02X} ({name}): current={res[0]} (0x{res[0]:02X}), max={res[1]}")
                    else:
                        print(f"  0x{code:02X} ({name}): (no reply)")
            elif args.action == "capabilities":
                caps = mon.get_capabilities()
                print(caps if caps else "(no capabilities reply)")
            elif args.action == "get":
                code = int(args.vcp, 16)
                res = mon.get_vcp(code)
                if res is None:
                    print(f"No reply for VCP 0x{code:02X}")
                    return 1
                print(f"VCP 0x{code:02X}: current={res[0]} (0x{res[0]:02X}), max={res[1]}")
            elif args.action == "set":
                code = int(args.vcp, 16)
                mon.set_vcp(code, args.value, vendor_50=args.vendor)
                print(f"Sent VCP 0x{code:02X} = {args.value}")
            elif args.action == "brightness":
                if args.value is None:
                    res = mon.get_vcp(0x10)
                    print(f"Screen brightness: {res[0]}/{res[1]}" if res else "No reply")
                else:
                    mon.set_vcp(0x10, max(0, min(100, args.value)))
            elif args.action == "contrast":
                if args.value is None:
                    res = mon.get_vcp(0x12)
                    print(f"Contrast: {res[0]}/{res[1]}" if res else "No reply")
                else:
                    mon.set_vcp(0x12, max(0, min(100, args.value)))
            elif args.action == "volume":
                if args.value is None:
                    res = mon.get_vcp(0x62)
                    print(f"Volume: {res[0]}/{res[1]}" if res else "No reply")
                else:
                    mon.set_vcp(0x62, max(0, min(100, args.value)))
            elif args.action == "mute":
                mon.set_vcp(0x8D, 1 if args.state == "on" else 2)
            elif args.action == "input":
                if args.lg_f4:
                    val = INPUT_MAP_LG_F4[args.source]
                    mon.set_vcp(0xF4, val, vendor_50=True)
                    print(f"Switched input via 0xF4 to {args.source} (0x{val:02X})")
                else:
                    val = INPUT_MAP_MCCS[args.source]
                    mon.set_vcp(0x60, val, vendor_50=False)
                    print(f"Switched input via 0x60 to {args.source} (0x{val:02X})")
            elif args.action == "standby":
                mon.set_vcp(0xD6, 0x04)
                print("Sent monitor standby (VCP 0xD6 = 0x04)")
    except PermissionError:
        print(
            f"Permission denied opening {dev}.\n"
            f"Install udev/70-monitor-rgb.rules or run with sudo.",
            file=sys.stderr,
        )
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
