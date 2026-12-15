#!/usr/bin/env python3
"""
OLED Care & Smart TV Power Companion for LuxPane (Linux & Windows).

Features:
1. Zero-dependency pure-Python Wayland `ext_idle_notifier_v1` client over
   `$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY` (respects `zwp_idle_inhibit_manager_v1`
   video/game inhibitors automatically on KDE Plasma 6, Hyprland, Sway, Niri).
2. Fallbacks for GNOME Wayland (`org.gnome.Mutter.IdleMonitor`) and Windows
   (`GetLastInputInfo` + `SHQueryUserNotificationState`).
3. OLED Idle Dimmer / Blackout: drops monitors to a safe low level (e.g. 5%) and
   sends LG webOS `turnOffScreen` (panel pixels off while keeping HDMI HPD alive
   so desktop windows never rearrange), restoring instantly on input resume.
4. Smart TV Auto Wake/Sleep Sync with PC suspend/resume & screen lock, including
   automatic ARP MAC learning and Wake-on-LAN (WoL) magic packet broadcast.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import select
import socket
import struct
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

import tv_control

DEFAULT_OLED_CARE: dict[str, Any] = {
    "idle_enabled": False,
    "idle_minutes": 5,
    "idle_brightness": 5,
    "idle_tv_screen_off": True,
    "idle_rgb_off": True,
    "tv_power_sync": False,
}


def merge_oled_care_config(raw: dict[str, Any] | None) -> dict[str, Any]:
    out = dict(DEFAULT_OLED_CARE)
    if isinstance(raw, dict):
        if "idle_enabled" in raw:
            out["idle_enabled"] = bool(raw["idle_enabled"])
        if "idle_minutes" in raw:
            out["idle_minutes"] = max(1, min(120, int(raw["idle_minutes"])))
        if "idle_brightness" in raw:
            out["idle_brightness"] = max(0, min(50, int(raw["idle_brightness"])))
        if "idle_tv_screen_off" in raw:
            out["idle_tv_screen_off"] = bool(raw["idle_tv_screen_off"])
        if "idle_rgb_off" in raw:
            out["idle_rgb_off"] = bool(raw["idle_rgb_off"])
        if "tv_power_sync" in raw:
            out["tv_power_sync"] = bool(raw["tv_power_sync"])
    return out


# ----------------------------------------------------------------------
# Wake-on-LAN & Automatic ARP MAC Discovery for Smart TVs
# ----------------------------------------------------------------------

def lookup_arp_mac(ip: str) -> str:
    """Resolve LAN IPv4 -> MAC address from kernel ARP / neighbor table."""
    target = str(ip or "").strip()
    if not target:
        return ""

    if os.name != "nt":
        try:
            arp_text = Path("/proc/net/arp").read_text(encoding="utf-8", errors="replace")
            for line in arp_text.splitlines()[1:]:
                cols = line.split()
                if len(cols) >= 4 and cols[0] == target and cols[3] != "00:00:00:00:00:00":
                    return cols[3].upper()
        except Exception:
            pass
    else:
        try:
            proc = subprocess.run(["arp", "-a", target], capture_output=True, text=True, timeout=1.5, check=False)
            m = re.search(r"([0-9a-fA-F]{2}(?:[:-][0-9a-fA-F]{2}){5})", proc.stdout or "")
            if m:
                return m.group(1).replace("-", ":").upper()
        except Exception:
            pass
    return ""


def send_wake_on_lan(mac: str, broadcast_ip: str = "255.255.255.255") -> bool:
    """Broadcast a standard IEEE 802.3 Wake-on-LAN magic packet over UDP port 9."""
    clean = re.sub(r"[^0-9A-Fa-f]", "", str(mac or ""))
    if len(clean) != 12:
        return False
    mac_bytes = bytes.fromhex(clean)
    magic = (b"\xff" * 6) + (mac_bytes * 16)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            s.sendto(magic, (broadcast_ip, 9))
            s.sendto(magic, (broadcast_ip, 7))
        return True
    except Exception:
        return False


def sync_configured_tvs_power(awake: bool, full_standby: bool = False) -> None:
    """Wake or sleep all enabled Smart TVs in tvs.json asynchronously."""
    tvs = tv_control.load_tv_configs()
    if not tvs:
        return

    def worker() -> None:
        updated_mac = False
        for t in tvs:
            if not t.get("enabled", True):
                continue
            ip = str(t.get("host") or t.get("ip") or "").strip()
            kind = str(t.get("type", "lg_webos")).strip().lower()
            if not ip:
                continue

            #Opportunistically learn and persist MAC address while TV is online
            if not t.get("mac"):
                mac = lookup_arp_mac(ip)
                if mac:
                    t["mac"] = mac
                    updated_mac = True

            if awake:
                if t.get("mac"):
                    parts = ip.split(".")
                    sub_bcast = f"{parts[0]}.{parts[1]}.{parts[2]}.255" if len(parts) == 4 else "255.255.255.255"
                    send_wake_on_lan(str(t["mac"]), "255.255.255.255")
                    if sub_bcast != "255.255.255.255":
                        send_wake_on_lan(str(t["mac"]), sub_bcast)
                if kind == "lg_webos":
                    for attempt in range(3):
                        try:
                            tv_control.LGWebOSTV(ip).set_screen_power(True)
                            break
                        except Exception:
                            time.sleep(1.2)
            else:
                if kind == "lg_webos":
                    try:
                        lg = tv_control.LGWebOSTV(ip)
                        if full_standby:
                            ws = lg._open_and_register(wait_for_prompt=False)
                            try:
                                ws.send_text(json.dumps({"id": "off_1", "type": "request", "uri": "ssap://system/turnOff"}))
                                ws.recv_text(timeout=2.0)
                            finally:
                                ws.close()
                        else:
                            lg.set_screen_power(False)
                    except Exception:
                        pass
                elif kind == "samsung_tizen" and full_standby:
                    try:
                        st = tv_control.SamsungTizenTV(ip)
                        st.send_key("KEY_POWER")
                    except Exception:
                        pass

        if updated_mac:
            try:
                tv_control.save_tv_configs(tvs)
            except Exception:
                pass

    threading.Thread(target=worker, daemon=True).start()


# ----------------------------------------------------------------------
# Pure-Python Wayland `ext_idle_notifier_v1` Wire-Protocol Client
# ----------------------------------------------------------------------

def _wl_pack_str(s: str) -> bytes:
    raw = s.encode("utf-8") + b"\x00"
    pad = (4 - (len(raw) % 4)) % 4
    return struct.pack("<I", len(raw)) + raw + (b"\x00" * pad)


def _wl_msg(obj_id: int, opcode: int, payload: bytes = b"") -> bytes:
    size = 8 + len(payload)
    return struct.pack("<II", obj_id, (size << 16) | (opcode & 0xFFFF)) + payload


class WaylandExtIdleClient:
    """Minimal pure-Python Wayland client for `ext_idle_notifier_v1`."""

    def __init__(self, timeout_ms: int, on_idle: Callable[[], None], on_resume: Callable[[], None]) -> None:
        self.timeout_ms = max(1000, int(timeout_ms))
        self._on_idle = on_idle
        self._on_resume = on_resume
        self._stop = threading.Event()
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> bool:
        if os.name == "nt":
            return False
        xdg = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
        disp = os.environ.get("WAYLAND_DISPLAY", "").strip()
        sock_path: Path | None = None
        if disp:
            cand = Path(disp) if disp.startswith("/") else (Path(xdg) / disp)
            if cand.is_socket():
                sock_path = cand
        if sock_path is None and os.path.isdir(xdg):
            for cand in sorted(Path(xdg).glob("wayland-*")):
                if cand.name.endswith(".lock"):
                    continue
                if cand.is_socket():
                    sock_path = cand
                    break
        if sock_path is None:
            return False

        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(2.0)
            s.connect(str(sock_path))
            # Object 1 = wl_display; get_registry (opcode 1) -> id 2; sync (opcode 0) -> id 3
            s.sendall(_wl_msg(1, 1, struct.pack("<I", 2)) + _wl_msg(1, 0, struct.pack("<I", 3)))

            seat_global: tuple[int, int] | None = None
            idle_global: tuple[int, int] | None = None
            buf = bytearray()
            synced = False
            deadline = time.monotonic() + 2.0

            while not synced and time.monotonic() < deadline:
                chunk = s.recv(4096)
                if not chunk:
                    break
                buf.extend(chunk)
                while len(buf) >= 8:
                    oid, word2 = struct.unpack_from("<II", buf, 0)
                    sz = word2 >> 16
                    op = word2 & 0xFFFF
                    if sz < 8 or len(buf) < sz:
                        break
                    body = bytes(buf[8:sz])
                    del buf[:sz]
                    if oid == 2 and op == 0 and len(body) >= 8:
                        g_name, slen = struct.unpack_from("<II", body, 0)
                        padded = slen + ((4 - (slen % 4)) % 4)
                        if len(body) >= 8 + padded + 4:
                            iface_str = body[8 : 8 + slen - 1].decode("utf-8", errors="replace")
                            ver = struct.unpack_from("<I", body, 8 + padded)[0]
                            if iface_str == "wl_seat" and seat_global is None:
                                seat_global = (g_name, min(ver, 1))
                            elif iface_str == "ext_idle_notifier_v1":
                                idle_global = (g_name, min(ver, 1))
                    elif oid == 3 and op == 0:
                        synced = True

            if seat_global is None or idle_global is None:
                s.close()
                return False

            # wl_registry.bind (opcode 0): name:u32, interface:str, version:u32, new_id:u32
            bind_seat = _wl_msg(
                2,
                0,
                struct.pack("<I", seat_global[0]) + _wl_pack_str("wl_seat") + struct.pack("<II", seat_global[1], 4),
            )
            bind_idle = _wl_msg(
                2,
                0,
                struct.pack("<I", idle_global[0])
                + _wl_pack_str("ext_idle_notifier_v1")
                + struct.pack("<II", idle_global[1], 5),
            )
            # ext_idle_notifier_v1.get_idle_notification (opcode 1): id:new_id(6), timeout:u32, seat:obj(4)
            get_notif = _wl_msg(5, 1, struct.pack("<III", 6, self.timeout_ms, 4))
            s.sendall(bind_seat + bind_idle + get_notif)
            s.setblocking(False)
            self._sock = s
        except Exception:
            return False

        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, args=(buf,), name="luxpane-wl-idle", daemon=True)
        self._thread.start()
        return True

    def _loop(self, initial_buf: bytearray) -> None:
        buf = bytearray(initial_buf)
        sock = self._sock
        if sock is None:
            return
        while not self._stop.is_set():
            try:
                r, _, _ = select.select([sock], [], [], 0.5)
                if not r:
                    continue
                chunk = sock.recv(4096)
                if not chunk:
                    break
                buf.extend(chunk)
                while len(buf) >= 8:
                    oid, word2 = struct.unpack_from("<II", buf, 0)
                    sz = word2 >> 16
                    op = word2 & 0xFFFF
                    if sz < 8 or len(buf) < sz:
                        break
                    del buf[:sz]
                    if oid == 6:
                        if op == 0:  # ext_idle_notification_v1.idled
                            self._on_idle()
                        elif op == 1:  # ext_idle_notification_v1.resumed
                            self._on_resume()
            except BlockingIOError:
                continue
            except Exception:
                break

    def stop(self) -> None:
        self._stop.set()
        if self._sock is not None:
            try:
                # ext_idle_notification_v1.destroy (opcode 0), ext_idle_notifier_v1.destroy (opcode 0)
                self._sock.sendall(_wl_msg(6, 0) + _wl_msg(5, 0))
            except Exception:
                pass
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None


def query_fallback_idle_ms(session_bus: Any = None) -> int | None:
    """Query idle duration in milliseconds on Windows or GNOME Mutter when ext_idle_notifier_v1 is unavailable."""
    if os.name == "nt":
        try:
            import ctypes.wintypes as wt

            # Check if fullscreen video / presentation is inhibiting idle (QUNS_BUSY=2, D3D=3, PRESENTATION=4)
            try:
                quns = ctypes.c_int(0)
                if ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(quns)) == 0:
                    if quns.value in (3, 4):
                        return 0
            except Exception:
                pass

            class LASTINPUTINFO(ctypes.Structure):
                _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]

            lii = LASTINPUTINFO()
            lii.cbSize = ctypes.sizeof(LASTINPUTINFO)
            if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):
                now_tick = ctypes.windll.kernel32.GetTickCount() & 0xFFFFFFFF
                return int((now_tick - lii.dwTime) & 0xFFFFFFFF)
        except Exception:
            return None
        return None

    if session_bus is not None:
        try:
            import dbus

            obj = session_bus.get_object("org.gnome.Mutter.IdleMonitor", "/org/gnome/Mutter/IdleMonitor/Core")
            iface = dbus.Interface(obj, "org.gnome.Mutter.IdleMonitor")
            return int(iface.GetIdletime())
        except Exception:
            pass
    return None


class OledCareManager:
    """Manages OLED idle dimming/blackout and Smart TV wake/sleep synchronization."""

    def __init__(
        self,
        on_idle_changed: Callable[[bool, dict[str, Any]], None],
    ) -> None:
        self._on_idle_changed = on_idle_changed
        self.config: dict[str, Any] = merge_oled_care_config(None)
        self.is_idle: bool = False
        self._wl_client: WaylandExtIdleClient | None = None
        self._using_wayland = False

    def configure(
        self,
        raw: dict[str, Any] | None,
        dispatch_main: Callable[[Callable[[], None]], Any] | None = None,
    ) -> None:
        new_cfg = merge_oled_care_config(raw)
        need_restart = (
            new_cfg["idle_enabled"] != self.config.get("idle_enabled")
            or new_cfg["idle_minutes"] != self.config.get("idle_minutes")
        )
        self.config = new_cfg
        if not need_restart:
            return

        if self._wl_client is not None:
            self._wl_client.stop()
            self._wl_client = None
            self._using_wayland = False

        if self.is_idle and not self.config["idle_enabled"]:
            self.is_idle = False
            self._on_idle_changed(False, self.config)

        if self.config["idle_enabled"] and os.name != "nt":
            timeout_ms = int(self.config["idle_minutes"]) * 60 * 1000

            def handle_idle() -> None:
                def fire() -> None:
                    if not self.is_idle and self.config.get("idle_enabled"):
                        self.is_idle = True
                        self._on_idle_changed(True, self.config)

                if dispatch_main is not None:
                    dispatch_main(fire)
                else:
                    fire()

            def handle_resume() -> None:
                def fire() -> None:
                    if self.is_idle:
                        self.is_idle = False
                        self._on_idle_changed(False, self.config)

                if dispatch_main is not None:
                    dispatch_main(fire)
                else:
                    fire()

            wl = WaylandExtIdleClient(timeout_ms, handle_idle, handle_resume)
            if wl.start():
                self._wl_client = wl
                self._using_wayland = True

    def poll_fallback_tick(self, session_bus: Any = None) -> None:
        """Fallback 3s poll used on Windows or GNOME when Wayland ext_idle_notifier_v1 isn't active."""
        if not self.config.get("idle_enabled") or self._using_wayland:
            return
        idle_ms = query_fallback_idle_ms(session_bus)
        if idle_ms is None:
            return
        thresh_ms = int(self.config["idle_minutes"]) * 60 * 1000
        if idle_ms >= thresh_ms and not self.is_idle:
            self.is_idle = True
            self._on_idle_changed(True, self.config)
        elif idle_ms < thresh_ms and self.is_idle:
            self.is_idle = False
            self._on_idle_changed(False, self.config)
