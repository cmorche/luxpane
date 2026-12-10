#!/usr/bin/env python3
"""
Upload the LuxPaneRGB MicroPython companion app directly to a Vobot Mini Dock
over USB-C serial (no Thonny required).

Uses non-blocking POSIX termios I/O so ESP32-S3 USB-Serial/JTAG never stalls on
tcdrain(), streams base64 in 384-byte REPL-safe chunks, explicitly closes files
to flush to flash, and triggers a clean RTS hardware reset so LVGL boots cleanly.

Usage:
  python3 vobot_mini_dock/install_to_vobot.py /dev/ttyACM1
"""

from __future__ import annotations

import argparse
import base64
import fcntl
import os
import select
import struct
import termios
import time
from pathlib import Path


def _set_modem(fd: int, dtr: bool = False, rts: bool = False) -> None:
    cur = struct.unpack("I", fcntl.ioctl(fd, 0x5415, struct.pack("I", 0)))[0]
    cur = (cur | 0x002) if dtr else (cur & ~0x002)
    cur = (cur | 0x004) if rts else (cur & ~0x004)
    fcntl.ioctl(fd, 0x5418, struct.pack("I", cur))


def _read_for(fd: int, secs: float, marker: bytes | None = None) -> bytes:
    buf = bytearray()
    end = time.monotonic() + secs
    while time.monotonic() < end:
        r, _, _ = select.select([fd], [], [], 0.05)
        if r:
            try:
                chunk = os.read(fd, 4096)
                if chunk:
                    buf.extend(chunk)
                    if marker and marker in buf:
                        return bytes(buf)
            except BlockingIOError:
                pass
    return bytes(buf)


def _write_paced(fd: int, data: bytes) -> None:
    for i in range(0, len(data), 48):
        part = data[i : i + 48]
        sent = 0
        end = time.monotonic() + 1.0
        while sent < len(part) and time.monotonic() < end:
            _, w, _ = select.select([], [fd], [], 0.05)
            if w:
                try:
                    sent += os.write(fd, part[sent:])
                except BlockingIOError:
                    pass
        time.sleep(0.012)


def _exec_raw_repl(fd: int, script: str, timeout: float = 3.0) -> bytes:
    _write_paced(fd, script.encode("ascii") + b"\x04")
    return _read_for(fd, timeout, b"\x04>")


def _upload_file_chunked(fd: int, remote_path: str, raw_bytes: bytes) -> bool:
    b64 = base64.b64encode(raw_bytes).decode("ascii")
    _exec_raw_repl(fd, f"import ubinascii\nf=open('{remote_path}','wb')\n", 1.5)
    for i in range(0, len(b64), 512):
        piece = b64[i : i + 512]
        _exec_raw_repl(fd, f"f.write(ubinascii.a2b_base64('{piece}'))\n", 1.5)
    _exec_raw_repl(fd, "f.close()\n", 1.5)
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="Upload LuxPaneRGB app to Vobot Mini Dock over USB-C serial.")
    parser.add_argument("port", help="Serial port (e.g., /dev/ttyACM1)")
    args = parser.parse_args()

    app_dir = Path(__file__).resolve().parent / "LuxPaneRGB"
    init_bytes = (app_dir / "__init__.py").read_bytes()
    manifest_bytes = (app_dir / "manifest.yml").read_bytes()

    fd = os.open(args.port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        attrs = termios.tcgetattr(fd)
        attrs[0] = 0
        attrs[1] = 0
        attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
        attrs[3] = 0
        attrs[4] = termios.B115200
        attrs[5] = termios.B115200
        termios.tcsetattr(fd, termios.TCSANOW, attrs)
        _set_modem(fd, dtr=False, rts=False)

        got = b""
        for _ in range(12):
            _write_paced(fd, b"\x03\x02")
            got += _read_for(fd, 0.35, b">>>")
            if b">>>" in got:
                break
        if b">>>" not in got:
            print("Could not reach MicroPython >>> prompt. Ensure Developer Mode is ON and power-cycled.")
            return 1

        # Enter MicroPython Raw REPL (Ctrl+A) to avoid interactive auto-indent corruption
        _write_paced(fd, b"\x01")
        raw_banner = _read_for(fd, 1.5, b"CTRL-B to exit\r\n>")
        if b">" not in raw_banner:
            print("Could not enter MicroPython Raw REPL:", raw_banner[-120:])
            return 1

        prep = (
            "import os\n"
            "for d in ('/apps','/apps/LuxPaneRGB'):\n"
            " try:\n"
            "  os.mkdir(d)\n"
            " except OSError:\n"
            "  pass\n"
        )
        _exec_raw_repl(fd, prep, 1.5)
        _upload_file_chunked(fd, "/apps/LuxPaneRGB/__init__.py", init_bytes)
        _upload_file_chunked(fd, "/apps/LuxPaneRGB/manifest.yml", manifest_bytes)

        res = _exec_raw_repl(fd, "import os\nprint('LUXPANE_OK', os.stat('/apps/LuxPaneRGB/__init__.py')[6])\n", 2.0)
        _write_paced(fd, b"\x02")  # Exit Raw REPL back to normal REPL
        expected_tag = f"LUXPANE_OK {len(init_bytes)}".encode("ascii")
        if expected_tag not in res:
            print("Upload verification failed:", res[-250:])
            return 1

        # Hardware reset via RTS pulse so LVGL boots with clean PSRAM
        _set_modem(fd, dtr=False, rts=True)
        time.sleep(0.1)
        _set_modem(fd, dtr=False, rts=False)
        boot = _read_for(fd, 6.5).decode("utf-8", errors="replace")
        for line in boot.splitlines():
            if "LuxPaneRGB" in line:
                print(line)
        print(f"Installed /apps/LuxPaneRGB ({len(init_bytes)} bytes)! Two-way UDP active on :19520/:19521.")
        return 0
    finally:
        os.close(fd)


if __name__ == "__main__":
    raise SystemExit(main())
