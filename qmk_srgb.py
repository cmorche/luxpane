#!/usr/bin/env python3
"""
Universal QMK / VIA / Vial / SignalRGB keyboard lighting controller over Raw HID.

Supported protocols (auto-probed per device on Usage Page 0xFF60, Usage 0x61):
1. VIA v11/v12 Custom Lighting (commands 0x07 set, 0x08 get, 0x09 save):
   - Channel 0x03: QMK RGB Matrix (per-key RGB keyboards such as Keychron K/Q/V Pro)
   - Channel 0x02: QMK RGBlight (underglow / strip keyboards)
   - Channel 0x01: QMK Backlight (single-color LED keyboards, brightness + breathing)
2. VialRGB (command prefix 0xFE, subcommands 0x40..0x44):
   - Supports built-in VialRGB effect modes/speed/HSV and direct per-LED mode.
3. QMK SignalRGB Pass-Through (commands 0x21..0x28):
   - Real-time per-LED RGB streaming in 9-LED 32-byte HID chunks.
4. VIA Legacy Lighting (protocol < 11, commands 0x07/0x08 with value IDs 0x80..0x83):
   - Brightness (0x80), Effect (0x81), Speed (0x82), Color HSV (0x83).

Notes on flash longevity:
- VIA/Vial set commands update SRAM state in QMK without writing to EEPROM unless save (0x09)
  is explicitly invoked, making real-time color syncing and spectrum fades safe for flash memory.

Zero external dependencies: uses only the Python standard library and Linux /dev/hidraw*.
"""

from __future__ import annotations

import argparse
import colorsys
import glob
import os
import select
import struct
import sys
import time

QMK_RAWHID_USAGE_PAGE = bytes([0x06, 0x60, 0xFF])  # Usage Page 0xFF60 (QMK Raw HID)
QMK_RAWHID_USAGE = bytes([0x09, 0x61])             # Usage 0x61 (QMK Raw HID)
QMK_RAWHID_PREFIX = QMK_RAWHID_USAGE_PAGE + QMK_RAWHID_USAGE

# VIA protocol constants
VIA_GET_PROTOCOL_VERSION = 0x01
VIA_CUSTOM_SET_VALUE = 0x07
VIA_CUSTOM_GET_VALUE = 0x08
VIA_CUSTOM_SAVE = 0x09
VIA_UNHANDLED = 0xFF

VIA_CH_BACKLIGHT = 0x01
VIA_CH_RGBLIGHT = 0x02
VIA_CH_RGB_MATRIX = 0x03

VIA_VAL_BRIGHTNESS = 0x01
VIA_VAL_EFFECT = 0x02
VIA_VAL_EFFECT_SPEED = 0x03
VIA_VAL_COLOR = 0x04

# VIA legacy value IDs (VIA protocol <= 9)
VIA_LEGACY_BRIGHTNESS = 0x80
VIA_LEGACY_EFFECT = 0x81
VIA_LEGACY_EFFECT_SPEED = 0x82
VIA_LEGACY_COLOR = 0x83

# VialRGB constants
VIAL_PREFIX = 0xFE
VIALRGB_GET_INFO = 0x40
VIALRGB_GET_MODE = 0x41
VIALRGB_GET_SUPPORTED = 0x42
VIALRGB_SET_MODE = 0x43

# QMK SignalRGB constants
SRGB_GET_QMK_VERSION = 0x21
SRGB_GET_PROTOCOL_VERSION = 0x22
SRGB_STREAM_RGB_DATA = 0x24
SRGB_ENABLE = 0x25
SRGB_DISABLE = 0x26
SRGB_GET_TOTAL_LEDS = 0x27

RGB_MATRIX_EFFECT_OFF = 0x00
RGB_MATRIX_EFFECT_SOLID = 0x01

# Common QMK RGB Matrix effect presets (standard QMK enum ordering on Keychron / VIA builds).
COMMON_QMK_EFFECTS: dict[str, int] = {
    "off": 0,
    "solid": 1,
    "breathing": 2,
    "band_sat": 3,
    "band_val": 4,
    "pinwheel_sat": 5,
    "spiral_val": 6,
    "cycle_all": 7,
    "cycle_left_right": 8,
    "cycle_up_down": 9,
    "rainbow_chevron": 10,
    "cycle_out_in": 11,
    "raindrops": 12,
    "jellybean": 13,
}


def discover_qmk_devices() -> list[dict[str, str]]:
    """
    Enumerate all connected QMK Raw HID keyboards (Usage Page 0xFF60, Usage 0x61).
    Returns a list of dicts containing path, name, vid, and pid.
    """
    devices: list[dict[str, str]] = []
    for sys_path in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
        uevent_path = os.path.join(sys_path, "device", "uevent")
        rdesc_path = os.path.join(sys_path, "device", "report_descriptor")
        try:
            with open(rdesc_path, "rb") as f:
                rdesc = f.read(64)
                up_idx = rdesc.find(QMK_RAWHID_USAGE_PAGE)
                if up_idx < 0 or rdesc.find(QMK_RAWHID_USAGE, up_idx, up_idx + 12) < 0:
                    continue
            with open(uevent_path, "r", encoding="utf-8") as f:
                uevent = f.read()
        except OSError:
            continue

        name = "QMK Keyboard"
        vid = ""
        pid = ""
        for line in uevent.splitlines():
            if line.startswith("HID_NAME="):
                name = line.split("=", 1)[1].strip()
            elif line.startswith("HID_ID="):
                parts = line.split("=", 1)[1].strip().split(":")
                if len(parts) == 3:
                    vid = parts[1][-4:].lower()
                    pid = parts[2][-4:].lower()

        devices.append(
            {
                "path": "/dev/" + os.path.basename(sys_path),
                "name": name,
                "vid": vid,
                "pid": pid,
            }
        )
    return devices


def find_qmk_hidraw(vid: str | None = None, pid: str | None = None) -> str:
    """Return the first matching QMK Raw HID /dev/hidrawX path."""
    devices = discover_qmk_devices()
    if vid and pid:
        v_low, p_low = vid.lower(), pid.lower()
        for d in devices:
            if d["vid"] == v_low and d["pid"] == p_low:
                return d["path"]
    if devices:
        return devices[0]["path"]
    raise FileNotFoundError("Could not find any QMK Raw HID keyboard (Usage Page 0xFF60, Usage 0x61).")


class _SingleQMKDevice:
    """
    Persistent Raw HID controller for a single QMK/VIA/Vial/SignalRGB keyboard.
    Automatically detects which lighting protocol the firmware implements and caches
    the open file descriptor for low-latency updates.
    """

    def __init__(self, dev_path: str, name: str = "QMK Keyboard", vid: str = "", pid: str = ""):
        self.dev_path: str = dev_path
        self.name: str = name
        self.vid: str = vid
        self.pid: str = pid
        self.protocol: str = ""       # 'via_rgb_matrix', 'via_rgblight', 'via_backlight', 'vialrgb', 'signalrgb', 'via_legacy'
        self.via_version: int = 0
        self.srgb_leds: int = 84
        self.vial_max_bri: int = 255
        self._fd: int | None = None
        self._saved_state: dict | None = None

    def open(self) -> None:
        if self._fd is not None:
            return
        self._fd = os.open(self.dev_path, os.O_RDWR | os.O_NONBLOCK)
        if not self.protocol:
            self._detect_protocol()

    def close(self) -> None:
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None
        self.protocol = ""

    def __enter__(self) -> "_SingleQMKDevice":
        self.open()
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def _drain_rx(self) -> None:
        if self._fd is None:
            return
        while True:
            rlist, _, _ = select.select([self._fd], [], [], 0.0)
            if not rlist:
                break
            try:
                os.read(self._fd, 64)
            except BlockingIOError:
                break

    def _write_raw(self, data: bytes) -> None:
        pkt = b"\x00" + data.ljust(32, b"\x00")[:32]
        for attempt in range(2):
            try:
                self.open()
                assert self._fd is not None
                os.write(self._fd, pkt)
                return
            except OSError:
                self.close()
                if attempt == 1:
                    raise

    def _query_raw(self, data: bytes, timeout: float = 0.2) -> bytes:
        for attempt in range(2):
            try:
                self.open()
                assert self._fd is not None
                self._drain_rx()
                os.write(self._fd, b"\x00" + data.ljust(32, b"\x00")[:32])
                rlist, _, _ = select.select([self._fd], [], [], timeout)
                if rlist:
                    return os.read(self._fd, 32)
                return b""
            except OSError:
                self.close()
                if attempt == 1:
                    raise
        return b""

    def _detect_protocol(self) -> None:
        """Probe which lighting protocol the connected QMK firmware implements."""
        ver = self._query_raw(bytes([VIA_GET_PROTOCOL_VERSION]))
        if len(ver) >= 3 and ver[0] == VIA_GET_PROTOCOL_VERSION:
            self.via_version = (ver[1] << 8) | ver[2]

        # 1. Check VIA v11+ Custom Lighting channels (RGB Matrix, RGBlight, Backlight)
        for ch, proto_name in (
            (VIA_CH_RGB_MATRIX, "via_rgb_matrix"),
            (VIA_CH_RGBLIGHT, "via_rgblight"),
            (VIA_CH_BACKLIGHT, "via_backlight"),
        ):
            rep = self._query_raw(bytes([VIA_CUSTOM_GET_VALUE, ch, VIA_VAL_BRIGHTNESS]))
            if len(rep) >= 4 and rep[0] != VIA_UNHANDLED and rep[1] == ch:
                self.protocol = proto_name
                return

        # 2. Check VialRGB (0xFE 0x40)
        rep = self._query_raw(bytes([VIAL_PREFIX, VIALRGB_GET_INFO]))
        if len(rep) >= 3 and rep[0] != VIA_UNHANDLED and (rep[0] | (rep[1] << 8)) in (1, 2):
            self.vial_max_bri = rep[2] or 255
            self.protocol = "vialrgb"
            return

        # 3. Check QMK SignalRGB pass-through (0x27 GET_TOTAL_LEDS)
        rep = self._query_raw(bytes([SRGB_GET_TOTAL_LEDS]))
        if len(rep) >= 2 and rep[0] == SRGB_GET_TOTAL_LEDS and 0 < rep[1] <= 255:
            self.srgb_leds = int(rep[1])
            self.protocol = "signalrgb"
            return

        # 4. Fallback to VIA Legacy Lighting (protocol <= 9)
        rep = self._query_raw(bytes([VIA_CUSTOM_GET_VALUE, VIA_LEGACY_BRIGHTNESS]))
        if len(rep) >= 3 and rep[0] != VIA_UNHANDLED:
            self.protocol = "via_legacy"
            return

        # Default to VIA RGB Matrix if firmware does not reply to read queries
        self.protocol = "via_rgb_matrix"

    def _via_channel(self) -> int:
        if self.protocol == "via_rgblight":
            return VIA_CH_RGBLIGHT
        if self.protocol == "via_backlight":
            return VIA_CH_BACKLIGHT
        return VIA_CH_RGB_MATRIX

    def get_state(self) -> dict:
        """Read current keyboard lighting state for display or later restoration."""
        self.open()
        if self.protocol in ("via_rgb_matrix", "via_rgblight", "via_backlight"):
            ch = self._via_channel()
            bri = self._query_raw(bytes([VIA_CUSTOM_GET_VALUE, ch, VIA_VAL_BRIGHTNESS]))
            eff = self._query_raw(bytes([VIA_CUSTOM_GET_VALUE, ch, VIA_VAL_EFFECT]))
            spd = self._query_raw(bytes([VIA_CUSTOM_GET_VALUE, ch, VIA_VAL_EFFECT_SPEED]))
            col = (
                self._query_raw(bytes([VIA_CUSTOM_GET_VALUE, ch, VIA_VAL_COLOR]))
                if ch != VIA_CH_BACKLIGHT
                else b""
            )
            return {
                "protocol": self.protocol,
                "brightness": bri[3] if len(bri) >= 4 else 180,
                "effect": eff[3] if len(eff) >= 4 else RGB_MATRIX_EFFECT_SOLID,
                "speed": spd[3] if len(spd) >= 4 else 128,
                "hue": col[3] if len(col) >= 4 else 0,
                "sat": col[4] if len(col) >= 5 else 255,
            }
        if self.protocol == "vialrgb":
            rep = self._query_raw(bytes([VIAL_PREFIX, VIALRGB_GET_MODE]))
            if len(rep) >= 6:
                mode = rep[0] | (rep[1] << 8)
                return {
                    "protocol": "vialrgb",
                    "effect": mode,
                    "speed": rep[2],
                    "hue": rep[3],
                    "sat": rep[4],
                    "brightness": rep[5],
                }
        if self.protocol == "via_legacy":
            bri = self._query_raw(bytes([VIA_CUSTOM_GET_VALUE, VIA_LEGACY_BRIGHTNESS]))
            eff = self._query_raw(bytes([VIA_CUSTOM_GET_VALUE, VIA_LEGACY_EFFECT]))
            col = self._query_raw(bytes([VIA_CUSTOM_GET_VALUE, VIA_LEGACY_COLOR]))
            return {
                "protocol": "via_legacy",
                "brightness": bri[2] if len(bri) >= 3 else 180,
                "effect": eff[2] if len(eff) >= 3 else 1,
                "speed": 128,
                "hue": col[2] if len(col) >= 3 else 0,
                "sat": col[3] if len(col) >= 4 else 255,
            }
        return {"protocol": self.protocol, "brightness": 180, "effect": 1, "speed": 128, "hue": 0, "sat": 255}

    def save_snapshot(self) -> None:
        """Capture current lighting state once before host sync takes over."""
        if self._saved_state is None:
            self._saved_state = self.get_state()

    def restore_snapshot(self) -> None:
        """Restore the keyboard's pre-sync lighting state and release host control."""
        self.open()
        if self.protocol == "signalrgb":
            self._write_raw(bytes([SRGB_DISABLE]))
            self._saved_state = None
            return
        if self._saved_state is None:
            return
        st = self._saved_state
        self._saved_state = None
        if self.protocol in ("via_rgb_matrix", "via_rgblight", "via_backlight"):
            ch = self._via_channel()
            self._write_raw(bytes([VIA_CUSTOM_SET_VALUE, ch, VIA_VAL_EFFECT, st["effect"] & 0xFF]))
            self._write_raw(bytes([VIA_CUSTOM_SET_VALUE, ch, VIA_VAL_EFFECT_SPEED, st.get("speed", 128) & 0xFF]))
            if ch != VIA_CH_BACKLIGHT:
                self._write_raw(bytes([VIA_CUSTOM_SET_VALUE, ch, VIA_VAL_COLOR, st["hue"] & 0xFF, st["sat"] & 0xFF]))
            self._write_raw(bytes([VIA_CUSTOM_SET_VALUE, ch, VIA_VAL_BRIGHTNESS, st["brightness"] & 0xFF]))
        elif self.protocol == "vialrgb":
            payload = struct.pack(
                "<BBHBBBB",
                VIAL_PREFIX,
                VIALRGB_SET_MODE,
                st["effect"] & 0xFFFF,
                st.get("speed", 128) & 0xFF,
                st["hue"] & 0xFF,
                st["sat"] & 0xFF,
                st["brightness"] & 0xFF,
            )
            self._write_raw(payload)
        elif self.protocol == "via_legacy":
            self._write_raw(bytes([VIA_CUSTOM_SET_VALUE, VIA_LEGACY_EFFECT, st["effect"] & 0xFF]))
            self._write_raw(bytes([VIA_CUSTOM_SET_VALUE, VIA_LEGACY_COLOR, st["hue"] & 0xFF, st["sat"] & 0xFF]))
            self._write_raw(bytes([VIA_CUSTOM_SET_VALUE, VIA_LEGACY_BRIGHTNESS, st["brightness"] & 0xFF]))

    def set_off(self) -> None:
        """Turn off keyboard LEDs without overwriting EEPROM."""
        self.open()
        if self.protocol in ("via_rgb_matrix", "via_rgblight", "via_backlight"):
            ch = self._via_channel()
            if ch == VIA_CH_BACKLIGHT:
                self._write_raw(bytes([VIA_CUSTOM_SET_VALUE, ch, VIA_VAL_BRIGHTNESS, 0]))
            else:
                self._write_raw(bytes([VIA_CUSTOM_SET_VALUE, ch, VIA_VAL_EFFECT, RGB_MATRIX_EFFECT_OFF]))
        elif self.protocol == "vialrgb":
            self._write_raw(struct.pack("<BBHBBBB", VIAL_PREFIX, VIALRGB_SET_MODE, 0, 128, 0, 0, 0))
        elif self.protocol == "signalrgb":
            self._write_raw(bytes([SRGB_ENABLE]))
            self._stream_signalrgb_solid(0, 0, 0)
        elif self.protocol == "via_legacy":
            self._write_raw(bytes([VIA_CUSTOM_SET_VALUE, VIA_LEGACY_EFFECT, 0]))

    def set_hsv(self, hue_deg: float, sat_0_1: float, val_0_1: float, ensure_solid: bool = True) -> None:
        """Set solid HSV color across any supported QMK lighting backend."""
        self.open()
        qmk_h = int(round(((hue_deg % 360.0) / 360.0) * 255.0)) & 0xFF
        qmk_s = int(round(max(0.0, min(1.0, sat_0_1)) * 255.0)) & 0xFF
        qmk_v = int(round(max(0.0, min(1.0, val_0_1)) * 255.0)) & 0xFF

        if self.protocol in ("via_rgb_matrix", "via_rgblight", "via_backlight"):
            ch = self._via_channel()
            if ch == VIA_CH_BACKLIGHT:
                self._write_raw(bytes([VIA_CUSTOM_SET_VALUE, ch, VIA_VAL_BRIGHTNESS, qmk_v]))
            else:
                if ensure_solid:
                    self._write_raw(bytes([VIA_CUSTOM_SET_VALUE, ch, VIA_VAL_EFFECT, RGB_MATRIX_EFFECT_SOLID]))
                self._write_raw(bytes([VIA_CUSTOM_SET_VALUE, ch, VIA_VAL_COLOR, qmk_h, qmk_s]))
                self._write_raw(bytes([VIA_CUSTOM_SET_VALUE, ch, VIA_VAL_BRIGHTNESS, qmk_v]))
        elif self.protocol == "vialrgb":
            scaled_v = int(round(max(0.0, min(1.0, val_0_1)) * self.vial_max_bri)) & 0xFF
            # VialRGB mode 2 is Solid Color across Vial builds.
            self._write_raw(struct.pack("<BBHBBBB", VIAL_PREFIX, VIALRGB_SET_MODE, 2, 128, qmk_h, qmk_s, scaled_v))
        elif self.protocol == "signalrgb":
            if ensure_solid:
                self._write_raw(bytes([SRGB_ENABLE]))
            rf, gf, bf = colorsys.hsv_to_rgb((hue_deg % 360.0) / 360.0, max(0.0, min(1.0, sat_0_1)), max(0.0, min(1.0, val_0_1)))
            self._stream_signalrgb_solid(int(round(rf * 255)), int(round(gf * 255)), int(round(bf * 255)))
        elif self.protocol == "via_legacy":
            if ensure_solid:
                self._write_raw(bytes([VIA_CUSTOM_SET_VALUE, VIA_LEGACY_EFFECT, 1]))
            self._write_raw(bytes([VIA_CUSTOM_SET_VALUE, VIA_LEGACY_COLOR, qmk_h, qmk_s]))
            self._write_raw(bytes([VIA_CUSTOM_SET_VALUE, VIA_LEGACY_BRIGHTNESS, qmk_v]))

    def set_effect(self, effect_id: int, speed_0_1: float | None = None) -> None:
        """Select a built-in QMK hardware lighting effect ID and optional speed (0.0..1.0)."""
        self.open()
        if self.protocol in ("via_rgb_matrix", "via_rgblight", "via_backlight"):
            ch = self._via_channel()
            self._write_raw(bytes([VIA_CUSTOM_SET_VALUE, ch, VIA_VAL_EFFECT, effect_id & 0xFF]))
            if speed_0_1 is not None and ch != VIA_CH_BACKLIGHT:
                spd = int(round(max(0.0, min(1.0, speed_0_1)) * 255.0)) & 0xFF
                self._write_raw(bytes([VIA_CUSTOM_SET_VALUE, ch, VIA_VAL_EFFECT_SPEED, spd]))
        elif self.protocol == "vialrgb":
            st = self.get_state()
            spd = int(round(max(0.0, min(1.0, speed_0_1)) * 255.0)) if speed_0_1 is not None else st.get("speed", 128)
            self._write_raw(
                struct.pack("<BBHBBBB", VIAL_PREFIX, VIALRGB_SET_MODE, effect_id & 0xFFFF, spd & 0xFF, st["hue"], st["sat"], st["brightness"])
            )
        elif self.protocol == "via_legacy":
            self._write_raw(bytes([VIA_CUSTOM_SET_VALUE, VIA_LEGACY_EFFECT, effect_id & 0xFF]))
            if speed_0_1 is not None:
                spd = int(round(max(0.0, min(1.0, speed_0_1)) * 255.0)) & 0xFF
                self._write_raw(bytes([VIA_CUSTOM_SET_VALUE, VIA_LEGACY_EFFECT_SPEED, spd]))

    def save_eeprom(self) -> None:
        """Persist current VIA lighting state to keyboard EEPROM (command 0x09)."""
        self.open()
        if self.protocol in ("via_rgb_matrix", "via_rgblight", "via_backlight"):
            self._write_raw(bytes([VIA_CUSTOM_SAVE, self._via_channel()]))
        elif self.protocol == "via_legacy":
            self._write_raw(bytes([VIA_CUSTOM_SAVE]))

    def _stream_signalrgb_solid(self, r: int, g: int, b: int) -> None:
        idx = 0
        while idx < self.srgb_leds:
            count = min(9, self.srgb_leds - idx)
            payload = bytearray([SRGB_STREAM_RGB_DATA, idx, count])
            for _ in range(count):
                payload.extend((r & 0xFF, g & 0xFF, b & 0xFF))
            self._write_raw(bytes(payload))
            idx += count


class QMKKeyboardController:
    """
    Multi-device Raw HID controller for QMK/VIA/Vial/SignalRGB keyboards.
    When `dev_path` is omitted, automatically discovers and broadcasts lighting updates
    across all connected QMK Raw HID devices (e.g. Framework 16 RGB keyboard + macropad
    + external Keychron / NuPhy / Glorious / ZSA / Drop / System76 boards).
    """

    def __init__(self, dev_path: str | None = None):
        self._explicit_path = dev_path
        self._devices: dict[str, _SingleQMKDevice] = {}
        self._last_scan_ts: float = 0.0
        self.dev_path: str = dev_path or ""
        self.name: str = "QMK Keyboard"
        self.vid: str = ""
        self.pid: str = ""
        self.protocol: str = ""
        self.via_version: int = 0

    def _sync_primary_meta(self) -> None:
        if not self._devices:
            self.dev_path = self._explicit_path or ""
            self.name = "QMK Keyboard"
            self.vid = ""
            self.pid = ""
            self.protocol = ""
            self.via_version = 0
            return
        devs = list(self._devices.values())
        first = devs[0]
        self.dev_path = first.dev_path
        self.vid = first.vid
        self.pid = first.pid
        self.protocol = first.protocol
        self.via_version = first.via_version
        if len(devs) == 1:
            self.name = first.name
        elif len(devs) == 2:
            self.name = f"{devs[0].name} + {devs[1].name}"
        else:
            self.name = f"{first.name} (+{len(devs) - 1} more)"

    def open(self, force_scan: bool = False) -> None:
        now = time.monotonic()
        if not force_scan and self._devices and (now - self._last_scan_ts) < 2.5:
            return
        self._last_scan_ts = now

        if self._explicit_path:
            discovered = discover_qmk_devices()
            match = next((d for d in discovered if d["path"] == self._explicit_path), None)
            if match is None:
                match = {"path": self._explicit_path, "name": "QMK Keyboard", "vid": "", "pid": ""}
            targets = [match]
        else:
            targets = discover_qmk_devices()

        if not targets:
            self.close()
            raise FileNotFoundError("No QMK Raw HID keyboard connected.")

        target_paths = {d["path"] for d in targets}
        for stale in list(self._devices.keys()):
            if stale not in target_paths:
                self._devices.pop(stale).close()

        last_err: Exception | None = None
        for d in targets:
            p = d["path"]
            dev = self._devices.get(p)
            if dev is None:
                dev = _SingleQMKDevice(p, name=d["name"], vid=d["vid"], pid=d["pid"])
            try:
                dev.open()
                self._devices[p] = dev
            except Exception as exc:
                last_err = exc
                dev.close()
                self._devices.pop(p, None)

        self._sync_primary_meta()
        if not self._devices and last_err is not None:
            raise last_err

    def close(self) -> None:
        for dev in list(self._devices.values()):
            dev.close()
        self._devices.clear()
        self._last_scan_ts = 0.0
        self._sync_primary_meta()

    def __enter__(self) -> "QMKKeyboardController":
        self.open(force_scan=True)
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def _broadcast(self, method_name: str, *args, **kwargs) -> None:
        self.open()
        last_err: Exception | None = None
        succeeded = 0
        for p, dev in list(self._devices.items()):
            try:
                getattr(dev, method_name)(*args, **kwargs)
                succeeded += 1
            except Exception as exc:
                last_err = exc
                dev.close()
                self._devices.pop(p, None)
        self._sync_primary_meta()
        if succeeded == 0 and last_err is not None:
            raise last_err

    def get_state(self) -> dict:
        self.open()
        first = next(iter(self._devices.values()))
        return first.get_state()

    def save_snapshot(self) -> None:
        self._broadcast("save_snapshot")

    def restore_snapshot(self) -> None:
        self._broadcast("restore_snapshot")

    def set_off(self) -> None:
        self._broadcast("set_off")

    def set_hsv(self, hue_deg: float, sat_0_1: float, val_0_1: float, ensure_solid: bool = True) -> None:
        self._broadcast("set_hsv", hue_deg, sat_0_1, val_0_1, ensure_solid=ensure_solid)

    def set_effect(self, effect_id: int, speed_0_1: float | None = None) -> None:
        self._broadcast("set_effect", effect_id, speed_0_1=speed_0_1)

    def save_eeprom(self) -> None:
        self._broadcast("save_eeprom")


def main() -> int:
    parser = argparse.ArgumentParser(description="Control QMK/VIA/Vial/SignalRGB keyboard lighting over Raw HID.")
    parser.add_argument("--device", help="Explicit /dev/hidrawX path (auto-detected if omitted)")
    sub = parser.add_subparsers(dest="action", required=True)

    sub.add_parser("list", help="List all detected QMK Raw HID keyboards")
    sub.add_parser("detect", help="Print primary QMK Raw HID device path")
    sub.add_parser("info", help="Show detected lighting protocol and current state")
    sub.add_parser("off", help="Turn keyboard LEDs off")
    sub.add_parser("save", help="Persist current lighting settings to keyboard EEPROM")

    p_col = sub.add_parser("color", help="Set solid hex RGB color (e.g. 00d9ff)")
    p_col.add_argument("rgb", help="6-digit hex RGB color")
    p_col.add_argument("--brightness", type=float, default=None, help="Optional brightness override 0.0-1.0")

    p_eff = sub.add_parser("effect", help="Select a built-in QMK effect by name or numeric ID")
    p_eff.add_argument("effect", help=f"Numeric ID or preset name ({', '.join(COMMON_QMK_EFFECTS.keys())})")
    p_eff.add_argument("--speed", type=float, default=None, help="Optional effect speed 0.0-1.0")

    args = parser.parse_args()

    if args.action == "list":
        devs = discover_qmk_devices()
        if not devs:
            print("No QMK Raw HID keyboards found.")
            return 1
        for d in devs:
            print(f"{d['path']}  {d['vid']}:{d['pid']}  {d['name']}")
        return 0

    if args.action == "detect":
        print(args.device or find_qmk_hidraw())
        return 0

    try:
        with QMKKeyboardController(dev_path=args.device) as kbd:
            if args.action == "info":
                st = kbd.get_state()
                print(f"Device:   {kbd.dev_path} ({kbd.vid}:{kbd.pid} {kbd.name})")
                print(f"Protocol: {kbd.protocol} (VIA v{kbd.via_version})")
                print(
                    f"State:    effect={st['effect']}, brightness={st['brightness']}/255, "
                    f"speed={st['speed']}/255, hue={st['hue']}, sat={st['sat']}"
                )
            elif args.action == "off":
                kbd.set_off()
            elif args.action == "save":
                kbd.save_eeprom()
                print("Saved lighting settings to keyboard EEPROM.")
            elif args.action == "color":
                c = args.rgb.lstrip("#").lower()
                if len(c) != 6 or any(ch not in "0123456789abcdef" for ch in c):
                    raise ValueError("RGB color must be a 6-digit hex value")
                r, g, b = int(c[0:2], 16) / 255.0, int(c[2:4], 16) / 255.0, int(c[4:6], 16) / 255.0
                h, s, v = colorsys.rgb_to_hsv(r, g, b)
                if args.brightness is not None:
                    v = max(0.0, min(1.0, args.brightness))
                kbd.set_hsv(h * 360.0, s, v, ensure_solid=True)
            elif args.action == "effect":
                eff_key = args.effect.lower()
                eff_id = COMMON_QMK_EFFECTS[eff_key] if eff_key in COMMON_QMK_EFFECTS else int(args.effect, 0)
                kbd.set_effect(eff_id, speed_0_1=args.speed)
    except PermissionError as e:
        print(
            f"Permission denied opening {e.filename or 'hidraw device'}.\n"
            f"Install udev/70-monitor-rgb.rules or run with sudo.",
            file=sys.stderr,
        )
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
