#!/usr/bin/env python3
"""
Zero-dependency OpenRGB SDK TCP client for LuxPane (Linux & Windows).

Connects to a local or LAN OpenRGB SDK server (default `127.0.0.1:6742`) using
OpenRGB binary protocol v3 (with automatic v0-v3 negotiation) to control PC
internal and peripheral RGB lighting:
- RAM (DRAM)
- GPU
- Fans / Coolers / Motherboard / Case / ARGB LED Strips
- Mice & Mousemats
- Microphones, Headsets, Headset Stands & Speakers
- Keyboards (optional; disabled by default when using LuxPane's native QMK driver)
- Storage, Gamepads, Lights & Other Accessories
"""

from __future__ import annotations

import socket
import struct
import threading
import time
from typing import Any

PKT_REQUEST_CONTROLLER_COUNT = 0
PKT_REQUEST_CONTROLLER_DATA = 1
PKT_REQUEST_PROTOCOL_VERSION = 40
PKT_SET_CLIENT_NAME = 50
PKT_UPDATE_LEDS = 1050
PKT_SET_CUSTOM_MODE = 1100

# OpenRGB device_type enum -> human label & LuxPane category key
DEVICE_TYPE_MAP: dict[int, tuple[str, str]] = {
    0: ("Motherboard", "fans_case"),
    1: ("RAM", "ram"),
    2: ("GPU", "gpu"),
    3: ("Cooler / Fans", "fans_case"),
    4: ("LED Strip", "fans_case"),
    5: ("Keyboard", "keyboards"),
    6: ("Mouse", "mice"),
    7: ("Mousemat", "mice"),
    8: ("Headset", "audio_mic"),
    9: ("Headset Stand", "audio_mic"),
    10: ("Gamepad", "other"),
    11: ("Light", "other"),
    12: ("Speaker", "audio_mic"),
    13: ("Virtual", "other"),
    14: ("Storage", "other"),
    15: ("Case", "fans_case"),
    16: ("Microphone", "audio_mic"),
    17: ("Accessory", "other"),
    18: ("Keypad", "keyboards"),
}

DEFAULT_PC_RGB: dict[str, Any] = {
    "enabled": False,
    "host": "127.0.0.1",
    "port": 6742,
    "brightness": 0.85,
    "categories": {
        "ram": True,
        "gpu": True,
        "fans_case": True,
        "mice": True,
        "audio_mic": True,
        "keyboards": False,
        "other": True,
    },
}


def merge_pc_rgb_config(raw: dict[str, Any] | None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "enabled": DEFAULT_PC_RGB["enabled"],
        "host": DEFAULT_PC_RGB["host"],
        "port": DEFAULT_PC_RGB["port"],
        "brightness": DEFAULT_PC_RGB["brightness"],
        "categories": dict(DEFAULT_PC_RGB["categories"]),
    }
    if isinstance(raw, dict):
        if "enabled" in raw:
            out["enabled"] = bool(raw["enabled"])
        if "host" in raw:
            out["host"] = str(raw["host"]).strip() or "127.0.0.1"
        if "port" in raw:
            out["port"] = max(1, min(65535, int(raw["port"])))
        if "brightness" in raw:
            out["brightness"] = max(0.05, min(1.0, float(raw["brightness"])))
        if isinstance(raw.get("categories"), dict):
            for k in out["categories"]:
                if k in raw["categories"]:
                    out["categories"][k] = bool(raw["categories"][k])
    return out


def _pack_pkt(dev_id: int, pkt_id: int, payload: bytes = b"") -> bytes:
    return struct.pack("<4sIII", b"ORGB", int(dev_id), int(pkt_id), len(payload)) + payload


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("OpenRGB SDK closed connection")
        buf.extend(chunk)
    return bytes(buf)


def _recv_pkt(sock: socket.socket) -> tuple[int, int, bytes]:
    hdr = _recv_exact(sock, 16)
    magic, dev_id, pkt_id, size = struct.unpack("<4sIII", hdr)
    if magic != b"ORGB":
        raise ValueError(f"Invalid OpenRGB packet magic: {magic!r}")
    payload = _recv_exact(sock, size) if size > 0 else b""
    return dev_id, pkt_id, payload


def _read_str(buf: bytes, off: int) -> tuple[str, int]:
    if off + 2 > len(buf):
        return "", len(buf)
    slen = struct.unpack_from("<H", buf, off)[0]
    off += 2
    end = min(len(buf), off + slen)
    raw = buf[off:end]
    return raw.rstrip(b"\x00").decode("utf-8", errors="replace"), end


def _parse_controller_data(dev_idx: int, data: bytes, proto_ver: int) -> dict[str, Any]:
    """Parse OpenRGB ControllerData binary payload (protocol v0..v3)."""
    off = 4  # skip data_size u32
    dev_type = struct.unpack_from("<i", data, off)[0] if off + 4 <= len(data) else 17
    off += 4

    name, off = _read_str(data, off)
    if proto_ver >= 1:
        _vendor, off = _read_str(data, off)
    _desc, off = _read_str(data, off)
    _ver, off = _read_str(data, off)
    _serial, off = _read_str(data, off)
    _loc, off = _read_str(data, off)

    # Modes
    num_modes = struct.unpack_from("<H", data, off)[0] if off + 2 <= len(data) else 0
    off += 2
    off += 4  # active_mode i32
    for _ in range(num_modes):
        if off >= len(data):
            break
        _mname, off = _read_str(data, off)
        # value(4) + flags(4) + speed_min(4) + speed_max(4)
        off += 16
        if proto_ver >= 3:
            off += 8  # brightness_min(4) + brightness_max(4)
        # colors_min(4) + colors_max(4) + speed(4)
        off += 12
        if proto_ver >= 3:
            off += 4  # brightness(4)
        # direction(4) + color_mode(4)
        off += 8
        m_colors = struct.unpack_from("<H", data, off)[0] if off + 2 <= len(data) else 0
        off += 2 + (m_colors * 4)

    # Zones
    num_zones = struct.unpack_from("<H", data, off)[0] if off + 2 <= len(data) else 0
    off += 2
    zone_led_sum = 0
    for _ in range(num_zones):
        if off >= len(data):
            break
        _zname, off = _read_str(data, off)
        if off + 18 > len(data):
            break
        _ztype, _lmin, _lmax, lcnt, mat_len = struct.unpack_from("<iIIIH", data, off)
        zone_led_sum += int(lcnt)
        off += 18 + int(mat_len)

    # LEDs
    num_leds = struct.unpack_from("<H", data, off)[0] if off + 2 <= len(data) else 0
    off += 2
    for _ in range(num_leds):
        if off >= len(data):
            break
        _lname, off = _read_str(data, off)
        off += 4  # led_value u32

    num_colors = struct.unpack_from("<H", data, off)[0] if off + 2 <= len(data) else 0
    led_count = max(num_colors, num_leds, zone_led_sum)

    type_label, cat_key = DEVICE_TYPE_MAP.get(dev_type, ("Accessory", "other"))
    return {
        "index": dev_idx,
        "name": name or f"OpenRGB Device {dev_idx}",
        "type_id": dev_type,
        "type_label": type_label,
        "category": cat_key,
        "leds": int(led_count),
    }


def probe_openrgb_devices(host: str = "127.0.0.1", port: int = 6742, timeout: float = 2.0) -> tuple[bool, list[dict[str, Any]], str]:
    """Connect briefly to OpenRGB SDK server and return `(ok, devices, status_msg)`."""
    try:
        with socket.create_connection((host.strip() or "127.0.0.1", int(port)), timeout=timeout) as sock:
            sock.settimeout(timeout)
            # Negotiate protocol v3
            sock.sendall(_pack_pkt(0, PKT_REQUEST_PROTOCOL_VERSION, struct.pack("<I", 3)))
            _, _, v_pl = _recv_pkt(sock)
            server_ver = struct.unpack("<I", v_pl[:4])[0] if len(v_pl) >= 4 else 0
            proto = min(3, int(server_ver))

            sock.sendall(_pack_pkt(0, PKT_SET_CLIENT_NAME, b"LuxPane\x00"))
            sock.sendall(_pack_pkt(0, PKT_REQUEST_CONTROLLER_COUNT))
            _, _, c_pl = _recv_pkt(sock)
            count = struct.unpack("<I", c_pl[:4])[0] if len(c_pl) >= 4 else 0

            devices: list[dict[str, Any]] = []
            for idx in range(count):
                req_pl = struct.pack("<I", proto) if proto >= 1 else b""
                sock.sendall(_pack_pkt(idx, PKT_REQUEST_CONTROLLER_DATA, req_pl))
                _, _, d_pl = _recv_pkt(sock)
                devices.append(_parse_controller_data(idx, d_pl, proto))

            return True, devices, f"Connected to OpenRGB SDK v{proto} ({len(devices)} device(s))"
    except Exception as exc:
        return False, [], f"OpenRGB SDK unreachable at {host}:{port} ({exc})"


class OpenRGBHardwareSync:
    """Non-blocking coalesced OpenRGB SDK client for PC RAM, GPU, fans, mice, and microphones."""

    def __init__(self) -> None:
        self.config: dict[str, Any] = merge_pc_rgb_config(None)
        self._lock = threading.Lock()
        self._event = threading.Event()
        self._stop = False
        self._sock: socket.socket | None = None
        self._proto = 3
        self._devices: list[dict[str, Any]] = []
        self._custom_mode_set: set[int] = set()
        self._pending: tuple[bool, int, int, int] | None = None
        self.connected: bool = False
        self.last_error: str = ""
        self._worker = threading.Thread(target=self._loop, name="luxpane-openrgb-sdk", daemon=True)
        self._worker.start()

    def configure(self, raw: dict[str, Any] | None) -> None:
        new_cfg = merge_pc_rgb_config(raw)
        with self._lock:
            changed_conn = (
                new_cfg["enabled"] != self.config.get("enabled")
                or new_cfg["host"] != self.config.get("host")
                or new_cfg["port"] != self.config.get("port")
            )
            self.config = new_cfg
            if changed_conn:
                self._close_sock_locked()
        self._event.set()

    def list_devices(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(d) for d in self._devices]

    def sync_rgb(self, power: bool, r: int, g: int, b: int) -> None:
        with self._lock:
            if not self.config.get("enabled", False):
                return
            self._pending = (bool(power), int(r), int(g), int(b))
        self._event.set()

    def _close_sock_locked(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        self.connected = False
        self._custom_mode_set.clear()

    def _ensure_connected(self) -> bool:
        with self._lock:
            if not self.config.get("enabled", False):
                self._close_sock_locked()
                return False
            if self._sock is not None:
                return True
            host = str(self.config.get("host", "127.0.0.1"))
            port = int(self.config.get("port", 6742))

        try:
            s = socket.create_connection((host, port), timeout=2.5)
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            s.settimeout(2.5)
            s.sendall(_pack_pkt(0, PKT_REQUEST_PROTOCOL_VERSION, struct.pack("<I", 3)))
            _, _, v_pl = _recv_pkt(s)
            server_ver = struct.unpack("<I", v_pl[:4])[0] if len(v_pl) >= 4 else 0
            proto = min(3, int(server_ver))

            s.sendall(_pack_pkt(0, PKT_SET_CLIENT_NAME, b"LuxPane\x00"))
            s.sendall(_pack_pkt(0, PKT_REQUEST_CONTROLLER_COUNT))
            _, _, c_pl = _recv_pkt(s)
            count = struct.unpack("<I", c_pl[:4])[0] if len(c_pl) >= 4 else 0

            devs: list[dict[str, Any]] = []
            for idx in range(count):
                req_pl = struct.pack("<I", proto) if proto >= 1 else b""
                s.sendall(_pack_pkt(idx, PKT_REQUEST_CONTROLLER_DATA, req_pl))
                _, _, d_pl = _recv_pkt(s)
                devs.append(_parse_controller_data(idx, d_pl, proto))

            with self._lock:
                self._sock = s
                self._proto = proto
                self._devices = devs
                self._custom_mode_set.clear()
                self.connected = True
                self.last_error = ""
            return True
        except Exception as exc:
            with self._lock:
                self._close_sock_locked()
                self.last_error = str(exc)
            return False

    def _loop(self) -> None:
        last_tx = 0.0
        while not self._stop:
            self._event.wait(timeout=2.0)
            self._event.clear()

            with self._lock:
                enabled = bool(self.config.get("enabled", False))
                pending = self._pending
                if not enabled:
                    self._pending = None
                    self._close_sock_locked()
                    continue
                if pending is None:
                    continue
                self._pending = None
                bri_scale = float(self.config.get("brightness", 0.85))
                cats = dict(self.config.get("categories") or {})

            # Rate-limit to ~20 Hz max so SMBus RAM / USB mice never saturate
            dt = time.monotonic() - last_tx
            if dt < 0.05:
                time.sleep(0.05 - dt)

            if not self._ensure_connected():
                time.sleep(2.0)
                continue

            power, r, g, b = pending
            if power:
                sr = max(0, min(255, int(round(r * bri_scale))))
                sg = max(0, min(255, int(round(g * bri_scale))))
                sb = max(0, min(255, int(round(b * bri_scale))))
            else:
                sr = sg = sb = 0

            with self._lock:
                sock = self._sock
                devs = list(self._devices)
            if sock is None:
                continue

            try:
                out = bytearray()
                for d in devs:
                    cat = str(d.get("category", "other"))
                    if not cats.get(cat, False):
                        continue
                    led_cnt = int(d.get("leds", 0))
                    if led_cnt <= 0:
                        continue
                    idx = int(d["index"])
                    if idx not in self._custom_mode_set:
                        out.extend(_pack_pkt(idx, PKT_SET_CUSTOM_MODE))
                        self._custom_mode_set.add(idx)
                    payload = struct.pack("<IH", 6 + (4 * led_cnt), led_cnt) + (bytes((sr, sg, sb, 0)) * led_cnt)
                    out.extend(_pack_pkt(idx, PKT_UPDATE_LEDS, payload))
                if out:
                    sock.sendall(bytes(out))
                    last_tx = time.monotonic()
            except Exception as exc:
                with self._lock:
                    self._close_sock_locked()
                    self.last_error = str(exc)
