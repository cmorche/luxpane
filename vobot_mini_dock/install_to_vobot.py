#!/usr/bin/env python3
"""
Upload the LuxPaneRGB MicroPython companion app directly to a Vobot Mini Dock
over USB-C serial (no Thonny required).

Uses non-blocking POSIX termios I/O so ESP32-S3 USB-Serial/JTAG never stalls on
tcdrain(), explicitly closes files to flush to flash, and triggers a clean RTS
hardware reset so LVGL boots with fresh PSRAM.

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

COMPACT_INIT = """import asyncio,json,socket
try:import peripherals as P
except:P=None
NAME="LuxPaneRGB"
CAN_BE_AUTO_SWITCHED=False
ICON=""
_t=None;_ac=False
async def _u():
 global _ac
 s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
 s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
 s.bind(("0.0.0.0",19520));s.setblocking(False)
 while True:
  try:
   d,_=s.recvfrom(256)
   if d and P:
    m=json.loads(d);al=P.ambient_light
    if not m.get("on",True):
     if _ac:
      al.brightness(0)
      if m.get("release"):al.release();_ac=False
    else:
     if not _ac:_ac=bool(al.acquire())
     if _ac:al.set_color([(int(m.get("r",0)),int(m.get("g",0)),int(m.get("b",0)))],True);al.brightness(int(m.get("bri",80)))
  except:pass
  await asyncio.sleep_ms(40)
async def on_boot(apm):
 global _t
 if _t is None:_t=asyncio.create_task(_u())
async def on_start():await on_boot(None)
async def on_stop():pass
async def on_running_foreground():pass
"""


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
    for i in range(0, len(data), 32):
        part = data[i : i + 32]
        sent = 0
        end = time.monotonic() + 1.0
        while sent < len(part) and time.monotonic() < end:
            _, w, _ = select.select([], [fd], [], 0.05)
            if w:
                try:
                    sent += os.write(fd, part[sent:])
                except BlockingIOError:
                    pass
        time.sleep(0.015)


def main() -> int:
    parser = argparse.ArgumentParser(description="Upload LuxPaneRGB app to Vobot Mini Dock over USB-C serial.")
    parser.add_argument("port", help="Serial port (e.g., /dev/ttyACM1)")
    args = parser.parse_args()

    manifest_bytes = (Path(__file__).resolve().parent / "LuxPaneRGB" / "manifest.yml").read_bytes()
    ib = base64.b64encode(COMPACT_INIT.encode("utf-8")).decode("ascii")
    mb = base64.b64encode(manifest_bytes).decode("ascii")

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
        for _ in range(10):
            _write_paced(fd, b"\x03")
            got += _read_for(fd, 0.35, b">>>")
            if b">>>" in got:
                break
        if b">>>" not in got:
            print("Could not reach MicroPython >>> prompt. Ensure Developer Mode is ON and power-cycled.")
            return 1

        cmd = (
            "import os,ubinascii\r\n"
            "for d in ('/apps','/apps/LuxPaneRGB'):\r\n"
            " try: os.mkdir(d)\r\n"
            " except OSError: pass\r\n"
            f"f=open('/apps/LuxPaneRGB/__init__.py','wb'); f.write(ubinascii.a2b_base64('{ib}')); f.close()\r\n"
            f"f=open('/apps/LuxPaneRGB/manifest.yml','wb'); f.write(ubinascii.a2b_base64('{mb}')); f.close()\r\n"
            "print('LUXPANE_OK', os.listdir('/apps/LuxPaneRGB'))\r\n"
        )
        _write_paced(fd, cmd.encode("ascii"))
        res = _read_for(fd, 2.5, b"LUXPANE_OK") + _read_for(fd, 0.25)
        if b"LUXPANE_OK" not in res:
            print("Upload verification failed:", res[-200:])
            return 1

        # Hardware reset via RTS pulse so LVGL boots with clean PSRAM
        _set_modem(fd, dtr=False, rts=True)
        time.sleep(0.1)
        _set_modem(fd, dtr=False, rts=False)
        boot = _read_for(fd, 6.0).decode("utf-8", errors="replace")
        for line in boot.splitlines():
            if "LuxPaneRGB" in line:
                print(line)
        print("Installed /apps/LuxPaneRGB successfully! Listening on UDP port 19520.")
        return 0
    finally:
        os.close(fd)


if __name__ == "__main__":
    raise SystemExit(main())
