#!/usr/bin/env python3
"""
USB OSD Sidekick / KVM controller for Gigabyte M-series monitors (VID 0x2109, PID 0x8883).

Protocol notes:
- Original Gigabyte M27Q / M32Q / M32U revisions exposing VIA Labs USB Billboard PID 0x8883
  tunnel DDC/CI-like OSD packets over EP0 vendor control transfers (bRequest 0xB2 write, 0xA2 read).
- Newer models such as the Gigabyte M27QA expose PID 0x8884, which acts strictly as a standard
  USB-C Alt-Mode Billboard device and echoes setup packet headers (6f a2 00 00 6f 00 0c 00 ...)
  rather than returning OSD register data. This module explicitly validates read responses so
  callers detect unsupported 0x8884 firmware cleanly and fall back to ddcutil or KDE ScreenBrightness.

Zero external dependencies: uses Linux usbdevfs ioctls via ctypes/fcntl.
"""

from __future__ import annotations

import argparse
import ctypes
import fcntl
import glob
import os
import sys
import time

VID = "2109"
SUPPORTED_PIDS = ("8883", "8884")


class GigabyteProtocolError(RuntimeError):
    """Raised when a VIA Labs Billboard device does not implement Gigabyte OSD control transfers."""


class UsbDevFsCtrlTransfer(ctypes.Structure):
    _fields_ = [
        ("bRequestType", ctypes.c_uint8),
        ("bRequest", ctypes.c_uint8),
        ("wValue", ctypes.c_uint16),
        ("wIndex", ctypes.c_uint16),
        ("wLength", ctypes.c_uint16),
        ("timeout", ctypes.c_uint32),
        ("data", ctypes.c_void_p),
    ]


USBDEVFS_CONTROL = (3 << 30) | (ctypes.sizeof(UsbDevFsCtrlTransfer) << 16) | (ord("U") << 8) | 0


def find_gigabyte_usb() -> tuple[str, str]:
    """Return (/dev/bus/usb/BBB/DDD, pid) for a Gigabyte VIA Labs USB Billboard device."""
    for d in sorted(glob.glob("/sys/bus/usb/devices/*")):
        vid_f = os.path.join(d, "idVendor")
        pid_f = os.path.join(d, "idProduct")
        if not (os.path.isfile(vid_f) and os.path.isfile(pid_f)):
            continue
        try:
            with open(vid_f, "r", encoding="utf-8") as fv:
                vid = fv.read().strip().lower()
            with open(pid_f, "r", encoding="utf-8") as fp:
                pid = fp.read().strip().lower()
            if vid == VID and pid in SUPPORTED_PIDS:
                with open(os.path.join(d, "busnum"), "r", encoding="utf-8") as fb:
                    busnum = int(fb.read().strip())
                with open(os.path.join(d, "devnum"), "r", encoding="utf-8") as fd:
                    devnum = int(fd.read().strip())
                return f"/dev/bus/usb/{busnum:03d}/{devnum:03d}", pid
        except OSError:
            continue
    raise FileNotFoundError("Could not find Gigabyte USB Billboard device (2109:8883 or 2109:8884).")


class GigabyteOSD:
    """Context-managed usbdevfs control-transfer client for Gigabyte M27Q (2109:8883) monitors."""

    def __init__(self, dev_path: str, delay: float = 0.05, verbose: bool = False):
        self.dev_path = dev_path
        self.delay = delay
        self.verbose = verbose
        self.fd = os.open(dev_path, os.O_RDWR)

    def close(self) -> None:
        try:
            os.close(self.fd)
        except OSError:
            pass

    def __enter__(self) -> "GigabyteOSD":
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def _ctrl_write(self, b_request: int, w_value: int, w_index: int, payload: bytes) -> None:
        buf = ctypes.create_string_buffer(payload, len(payload))
        req = UsbDevFsCtrlTransfer(
            bRequestType=0x40,
            bRequest=b_request,
            wValue=w_value,
            wIndex=w_index,
            wLength=len(payload),
            timeout=1000,
            data=ctypes.addressof(buf),
        )
        if self.verbose:
            print(f"TX req=0x{b_request:02x} idx={w_index}: {payload.hex()}")
        fcntl.ioctl(self.fd, USBDEVFS_CONTROL, req)
        time.sleep(self.delay)

    def _ctrl_read(self, b_request: int, w_value: int, w_index: int, length: int) -> bytes:
        buf = ctypes.create_string_buffer(length)
        req = UsbDevFsCtrlTransfer(
            bRequestType=0xC0,
            bRequest=b_request,
            wValue=w_value,
            wIndex=w_index,
            wLength=length,
            timeout=1000,
            data=ctypes.addressof(buf),
        )
        fcntl.ioctl(self.fd, USBDEVFS_CONTROL, req)
        data = buf.raw[:length]
        if self.verbose:
            print(f"RX req=0x{b_request:02x} idx={w_index}: {data.hex()}")
        time.sleep(self.delay)
        return data

    def get_osd(self, reg: list[int]) -> int:
        msg = bytes([0x6E, 0x51, 0x81 + len(reg), 0x01] + reg)
        self._ctrl_write(0xB2, 0, 0, msg)
        reply = self._ctrl_read(0xA2, 0, 0x6F, 12)
        # Reject dummy setup-packet echoes produced by pure Billboard controllers (e.g. 2109:8884).
        if len(reply) < 11 or reply[:6] == bytes([0x6F, 0xA2, 0x00, 0x00, 0x6F, 0x00]):
            raise GigabyteProtocolError(
                "USB Billboard device echoed setup packet; OSD control transfers are not supported on this PID."
            )
        return reply[10]

    def set_osd(self, reg_and_val: list[int]) -> None:
        msg = bytes([0x6E, 0x51, 0x81 + len(reg_and_val), 0x03] + reg_and_val)
        self._ctrl_write(0xB2, 0, 0, msg)

    def get_brightness(self) -> int:
        return self.get_osd([0x10])

    def set_brightness(self, val: int) -> None:
        self.set_osd([0x10, 0x00, max(0, min(100, int(val)))])

    def get_contrast(self) -> int:
        return self.get_osd([0x12])

    def set_contrast(self, val: int) -> None:
        self.set_osd([0x12, 0x00, max(0, min(100, int(val)))])

    def get_volume(self) -> int:
        return self.get_osd([0x62])

    def set_volume(self, val: int) -> None:
        self.set_osd([0x62, 0x00, max(0, min(100, int(val)))])

    def get_kvm(self) -> int:
        return self.get_osd([0xE0, 0x69])

    def set_kvm(self, val: int) -> None:
        self.set_osd([0xE0, 0x69, 1 if val else 0])

    def toggle_kvm(self) -> int:
        nxt = 1 - (1 if self.get_kvm() else 0)
        self.set_kvm(nxt)
        return nxt


def main() -> int:
    parser = argparse.ArgumentParser(description="Control Gigabyte M27Q (2109:8883) monitor over USB Billboard.")
    parser.add_argument("--device", help="Explicit /dev/bus/usb/BBB/DDD path")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="action", required=True)

    sub.add_parser("detect", help="Print USB device path and PID")
    sub.add_parser("probe", help="Read brightness, contrast, volume, and KVM state")

    p_bri = sub.add_parser("brightness", help="Get or set brightness (0-100)")
    p_bri.add_argument("value", nargs="?", type=int)

    p_con = sub.add_parser("contrast", help="Get or set contrast (0-100)")
    p_con.add_argument("value", nargs="?", type=int)

    p_vol = sub.add_parser("volume", help="Get or set volume (0-100)")
    p_vol.add_argument("value", nargs="?", type=int)

    p_kvm = sub.add_parser("kvm", help="Get, set (0/1), or toggle KVM")
    p_kvm.add_argument("mode", nargs="?", choices=["0", "1", "toggle"])

    args = parser.parse_args()
    if args.device:
        dev, pid = args.device, "unknown"
    else:
        dev, pid = find_gigabyte_usb()

    if args.action == "detect":
        print(f"{dev} (2109:{pid})")
        return 0

    try:
        with GigabyteOSD(dev, verbose=args.verbose) as mon:
            if args.action == "probe":
                print(f"Gigabyte USB ({dev}, 2109:{pid}):")
                print(f"  Brightness: {mon.get_brightness()}")
                print(f"  Contrast:   {mon.get_contrast()}")
                print(f"  Volume:     {mon.get_volume()}")
                print(f"  KVM state:  {mon.get_kvm()}")
            elif args.action == "brightness":
                if args.value is None:
                    print(f"Brightness: {mon.get_brightness()}")
                else:
                    mon.set_brightness(args.value)
            elif args.action == "contrast":
                if args.value is None:
                    print(f"Contrast: {mon.get_contrast()}")
                else:
                    mon.set_contrast(args.value)
            elif args.action == "volume":
                if args.value is None:
                    print(f"Volume: {mon.get_volume()}")
                else:
                    mon.set_volume(args.value)
            elif args.action == "kvm":
                if args.mode is None:
                    print(f"KVM state: {mon.get_kvm()}")
                elif args.mode == "toggle":
                    print(f"KVM switched to: {mon.toggle_kvm()}")
                else:
                    mon.set_kvm(int(args.mode))
    except GigabyteProtocolError as e:
        print(f"Unsupported firmware on {dev} (2109:{pid}): {e}", file=sys.stderr)
        return 2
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
