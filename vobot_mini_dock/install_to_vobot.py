#!/usr/bin/env python3
"""
Upload the LuxPaneRGB MicroPython companion app to a Vobot Mini Dock over USB-C serial
(MicroPython raw REPL) without needing Thonny.

Usage:
  1. Enable Developer Mode on the Vobot Mini Dock (Settings -> Misc -> Experimental -> Developer Mode).
  2. Power-cycle the Vobot Mini Dock and connect a USB-C data cable to its COMPUTER port.
  3. Run: python3 vobot_mini_dock/install_to_vobot.py /dev/ttyACM1   (or COM3 on Windows)
"""

from __future__ import annotations

import argparse
import base64
import time
from pathlib import Path

import serial


def exec_raw_repl(ser: serial.Serial, code: str, wait: float = 0.4) -> str:
    ser.write(code.encode("utf-8") + b"\x04")
    time.sleep(wait)
    return ser.read_all().decode("utf-8", errors="replace")


def main() -> int:
    parser = argparse.ArgumentParser(description="Upload LuxPaneRGB app to Vobot Mini Dock over USB-C serial.")
    parser.add_argument("port", help="Serial port (e.g., /dev/ttyACM1 on Linux, COM4 on Windows)")
    parser.add_argument("--baud", type=int, default=115200)
    args = parser.parse_args()

    app_dir = Path(__file__).resolve().parent / "LuxPaneRGB"
    init_b64 = base64.b64encode((app_dir / "__init__.py").read_bytes()).decode("ascii")
    manifest_b64 = base64.b64encode((app_dir / "manifest.yml").read_bytes()).decode("ascii")

    with serial.Serial(args.port, args.baud, timeout=1.0) as ser:
        # Interrupt running script and enter MicroPython raw REPL (Ctrl-C, Ctrl-A)
        ser.write(b"\x03\x03")
        time.sleep(0.3)
        ser.read_all()
        ser.write(b"\x01")
        time.sleep(0.3)
        ser.read_all()

        setup_code = f"""
import os, ubinascii
try:
    os.mkdir('/apps')
except OSError:
    pass
try:
    os.mkdir('/apps/LuxPaneRGB')
except OSError:
    pass
with open('/apps/LuxPaneRGB/__init__.py', 'wb') as f:
    f.write(ubinascii.a2b_base64('{init_b64}'))
with open('/apps/LuxPaneRGB/manifest.yml', 'wb') as f:
    f.write(ubinascii.a2b_base64('{manifest_b64}'))
print('LUXPANE_UPLOAD_OK')
"""
        out = exec_raw_repl(ser, setup_code, wait=0.8)
        # Exit raw REPL (Ctrl-B) and soft-reboot (Ctrl-D)
        ser.write(b"\x02")
        time.sleep(0.2)
        ser.write(b"\x04")
        print(out.strip())
        if "LUXPANE_UPLOAD_OK" in out:
            print("Successfully installed /apps/LuxPaneRGB on Vobot Mini Dock and triggered soft reboot.")
            return 0
        print("Upload finished; verify output above.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
