"""
Windows USB HID drivers for LG UltraGear Hexagon RGB and QMK/VIA/Vial keyboards.

Uses `hidapi` (`pip install hidapi`) on Windows while reusing the exact frame
builders and CRC-8 implementation from `lg_rgb.py`.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import lg_rgb  # noqa: E402

try:
    import hid  # type: ignore
except Exception:
    hid = None

LG_VID_INT = 0x043E
LG_PIDS_INT = (0x9A8A, 0x9A57)
LG_USAGE_PAGE = 0xFF01

QMK_USAGE_PAGE = 0xFF60
QMK_USAGE = 0x61


class WinLGRGBDevice:
    """Persistent Windows HID handle for LG UltraGear rear Hexagon RGB."""

    def __init__(self) -> None:
        self._dev = None

    def open(self) -> bool:
        if self._dev is not None:
            return True
        if hid is None:
            return False
        for info in hid.enumerate(LG_VID_INT):
            if info.get("product_id") in LG_PIDS_INT and info.get("usage_page") == LG_USAGE_PAGE:
                dev = hid.device()
                dev.open_path(info["path"])
                dev.set_nonblocking(True)
                self._dev = dev
                return True
        return False

    def close(self) -> None:
        if self._dev is not None:
            try:
                self._dev.close()
            except Exception:
                pass
            self._dev = None

    def send_cmd(self, cmd_hex: str) -> bool:
        if not self.open():
            return False
        try:
            frame = lg_rgb.build_frame(cmd_hex)
            self._dev.write(b"\x00" + frame)
            return True
        except Exception:
            self.close()
            return False

    def set_slot_rgb(self, slot: int, r: int, g: int, b: int) -> bool:
        cmd_hex = f"cd03{slot:02x}{r:02x}{g:02x}{b:02x}"
        return self.send_cmd(cmd_hex)


class WinQMKKeyboard:
    """Persistent Windows Raw HID handle for QMK / VIA v11-v12 RGB Matrix keyboards."""

    def __init__(self) -> None:
        self._dev = None
        self.name = ""

    def discover(self) -> str:
        if hid is None:
            return ""
        for info in hid.enumerate():
            if info.get("usage_page") == QMK_USAGE_PAGE and info.get("usage") == QMK_USAGE:
                prod = (info.get("product_string") or "").strip()
                mfr = (info.get("manufacturer_string") or "").strip()
                return f"{mfr} {prod}".strip() or "QMK Keyboard"
        return ""

    def open(self) -> bool:
        if self._dev is not None:
            return True
        if hid is None:
            return False
        for info in hid.enumerate():
            if info.get("usage_page") == QMK_USAGE_PAGE and info.get("usage") == QMK_USAGE:
                dev = hid.device()
                dev.open_path(info["path"])
                dev.set_nonblocking(True)
                self._dev = dev
                prod = (info.get("product_string") or "").strip()
                mfr = (info.get("manufacturer_string") or "").strip()
                self.name = f"{mfr} {prod}".strip() or "QMK Keyboard"
                return True
        return False

    def close(self) -> None:
        if self._dev is not None:
            try:
                self._dev.close()
            except Exception:
                pass
            self._dev = None

    def _send_via_set(self, channel: int, value_id: int, payload: bytes) -> bool:
        if not self.open():
            return False
        pkt = bytes([0x07, channel, value_id]) + payload
        pkt = pkt.ljust(32, b"\x00")[:32]
        try:
            self._dev.write(b"\x00" + pkt)
            return True
        except Exception:
            self.close()
            return False

    def set_off(self) -> None:
        self._send_via_set(0x03, 0x02, bytes([0]))

    def set_hsv(self, hue_deg: float, sat_0_1: float, val_0_1: float, ensure_solid: bool = False) -> None:
        h_qmk = int(round((hue_deg % 360.0) / 360.0 * 255.0)) & 0xFF
        s_qmk = max(0, min(255, int(round(sat_0_1 * 255.0))))
        v_qmk = max(0, min(255, int(round(val_0_1 * 255.0))))
        if ensure_solid:
            self._send_via_set(0x03, 0x02, bytes([1]))  # Solid Color effect
        self._send_via_set(0x03, 0x01, bytes([v_qmk]))
        self._send_via_set(0x03, 0x04, bytes([h_qmk, s_qmk]))
