#!/usr/bin/env python3
"""
Bi-Directional Home Assistant MQTT Discovery Bridge for LuxPane (zero external dependencies).

Exposes the local Linux or Windows PC inside Home Assistant as a native MQTT device
(`LuxPane (<hostname>)`) with retained Discovery configs, LWT availability, live state
publishing, and real-time command subscriptions for:
- Desk / Monitor Hexagon RGB (`light`, JSON schema with RGB, brightness, and effects:
  `Solid`, `Spectrum Fade`, `Ambient Mode`)
- QMK / Laptop Keyboard Lighting (`light`, JSON schema with RGB and brightness)
- Active LuxPane Scene (`select`: `day`, `night`, `dark`, `focus`, plus custom scenes)
- All Displays Brightness (`number`, 0..100%)
- Individual Display Brightness sliders (`number`, 0..100% per active monitor)
"""

from __future__ import annotations

import json
import platform
import re
import select
import socket
import struct
import threading
import time
from typing import Any, Callable

DEFAULT_HA_BRIDGE: dict[str, Any] = {
    "enabled": False,
    "host": "",
    "port": 1883,
    "username": "",
    "password": "",
    "discovery_prefix": "homeassistant",
    "node_id": "",
}


def _default_node_id() -> str:
    raw = platform.node() or "desktop"
    slug = re.sub(r"[^a-z0-9]+", "_", raw.lower()).strip("_")
    return slug or "desktop"


def merge_ha_bridge_config(raw: dict[str, Any] | None) -> dict[str, Any]:
    out = dict(DEFAULT_HA_BRIDGE)
    if isinstance(raw, dict):
        if "enabled" in raw:
            out["enabled"] = bool(raw["enabled"])
        if "host" in raw:
            out["host"] = str(raw["host"]).strip()
        if "port" in raw:
            out["port"] = max(1, min(65535, int(raw["port"])))
        if "username" in raw:
            out["username"] = str(raw["username"]).strip()
        if "password" in raw:
            out["password"] = str(raw["password"])
        if "discovery_prefix" in raw:
            out["discovery_prefix"] = str(raw["discovery_prefix"]).strip().strip("/") or "homeassistant"
        if "node_id" in raw:
            slug = re.sub(r"[^a-z0-9_]+", "_", str(raw["node_id"]).lower()).strip("_")
            out["node_id"] = slug
    if not out["node_id"]:
        out["node_id"] = _default_node_id()
    return out


# ----------------------------------------------------------------------
# Minimal Pure-Python MQTT 3.1.1 Wire Framing (CONNECT/LWT/PUB/SUB/PING)
# ----------------------------------------------------------------------

def _enc_varlen(n: int) -> bytes:
    out = bytearray()
    while True:
        digit = n % 128
        n //= 128
        if n > 0:
            digit |= 0x80
        out.append(digit)
        if n == 0:
            break
    return bytes(out)


def _enc_utf8(s: str) -> bytes:
    b = s.encode("utf-8")
    return struct.pack("!H", len(b)) + b


def _build_connect_lwt(
    client_id: str,
    will_topic: str,
    will_payload: str,
    username: str = "",
    password: str = "",
    keepalive: int = 45,
) -> bytes:
    vh = bytearray(b"\x00\x04MQTT\x04")
    # Clean Session (0x02) | Will Flag (0x04) | Will Retain (0x20) = 0x26 (QoS 0 will)
    flags = 0x26
    pl = bytearray(_enc_utf8(client_id))
    pl.extend(_enc_utf8(will_topic))
    pl.extend(_enc_utf8(will_payload))
    if username:
        flags |= 0x80
        pl.extend(_enc_utf8(username))
        if password:
            flags |= 0x40
            pl.extend(_enc_utf8(password))
    vh.append(flags)
    vh.extend(struct.pack("!H", keepalive))
    body = bytes(vh) + bytes(pl)
    return b"\x10" + _enc_varlen(len(body)) + body


def _build_publish(topic: str, payload: str, retain: bool = False) -> bytes:
    hdr = 0x31 if retain else 0x30  # QoS 0
    body = _enc_utf8(topic) + payload.encode("utf-8")
    return bytes([hdr]) + _enc_varlen(len(body)) + body


def _build_subscribe(packet_id: int, topic_filter: str) -> bytes:
    body = struct.pack("!H", packet_id & 0xFFFF) + _enc_utf8(topic_filter) + b"\x00"  # QoS 0
    return b"\x82" + _enc_varlen(len(body)) + body


def _slugify(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", str(name).lower()).strip("_")
    return s or "display"


class HomeAssistantMqttBridge:
    """Bi-directional MQTT Discovery client exposing LuxPane to Home Assistant."""

    def __init__(self, on_command: Callable[[str, str], None]) -> None:
        """
        `on_command(target_key, payload_str)` is invoked when Home Assistant sends a command:
        - target_key == "rgb": JSON light command `{"state": "ON"|"OFF", "brightness": 0..255, "color": {"r","g","b"}, "effect": ...}`
        - target_key == "kbd": JSON light command for keyboard
        - target_key == "scene": scene id string
        - target_key == "all_displays": brightness percentage string ("0".."100")
        - target_key == "display:<monitor_id>": brightness percentage string ("0".."100")
        """
        self._on_command = on_command
        self.config: dict[str, Any] = merge_ha_bridge_config(None)
        self._lock = threading.Lock()
        self._stop_evt = threading.Event()
        self._wake_evt = threading.Event()
        self._thread: threading.Thread | None = None
        self._sock: socket.socket | None = None
        self.connected: bool = False
        self.last_error: str = ""

        self._latest_state: dict[str, Any] = {}
        self._latest_monitors: list[dict[str, Any]] = []
        self._latest_scenes: list[str] = ["day", "night", "dark", "focus"]
        self._monitor_slug_to_id: dict[str, str] = {}
        self._announced_monitors: set[str] = set()
        self._dirty_discovery = True
        self._dirty_state = True

    def configure(self, raw: dict[str, Any] | None) -> None:
        new_cfg = merge_ha_bridge_config(raw)
        restart = new_cfg != self.config
        self.config = new_cfg
        if not restart:
            return
        self.stop()
        if self.config.get("enabled") and self.config.get("host"):
            self.start()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_evt.clear()
        self._dirty_discovery = True
        self._dirty_state = True
        self._thread = threading.Thread(target=self._run_loop, name="luxpane-ha-bridge", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_evt.set()
        self._wake_evt.set()
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None
        self._close_socket(publish_offline=True)

    def update_state(
        self,
        rgb_state: dict[str, Any],
        monitors: list[dict[str, Any]] | None = None,
        scenes: list[str] | None = None,
    ) -> None:
        with self._lock:
            self._latest_state = dict(rgb_state)
            if monitors is not None:
                self._latest_monitors = [dict(m) for m in monitors if int(m.get("brightness", -1)) >= 0]
                cur_ids = {str(m.get("id", "")) for m in self._latest_monitors}
                if not cur_ids.issubset(self._announced_monitors):
                    self._dirty_discovery = True
            if scenes is not None and scenes != self._latest_scenes:
                self._latest_scenes = list(scenes)
                self._dirty_discovery = True
            self._dirty_state = True
        self._wake_evt.set()

    def _close_socket(self, publish_offline: bool = False) -> None:
        sock = self._sock
        self._sock = None
        self.connected = False
        if sock is not None:
            if publish_offline:
                try:
                    node = self.config["node_id"]
                    sock.sendall(_build_publish(f"luxpane/{node}/availability", "offline", retain=True))
                except Exception:
                    pass
            try:
                sock.sendall(b"\xe0\x00")
            except Exception:
                pass
            try:
                sock.close()
            except Exception:
                pass

    def _connect(self) -> bool:
        host = str(self.config.get("host", "")).strip()
        port = int(self.config.get("port", 1883))
        node = str(self.config.get("node_id", "desktop"))
        if not host:
            return False
        try:
            s = socket.create_connection((host, port), timeout=4.0)
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            cid = f"luxpane-{node}-{int(time.time()) & 0xFFFF:04x}"
            avail_topic = f"luxpane/{node}/availability"
            pkt = _build_connect_lwt(
                cid,
                avail_topic,
                "offline",
                username=str(self.config.get("username", "")),
                password=str(self.config.get("password", "")),
                keepalive=45,
            )
            s.sendall(pkt)
            ack = s.recv(4)
            if len(ack) < 4 or ack[0] != 0x20 or ack[3] != 0x00:
                rc = ack[3] if len(ack) >= 4 else -1
                s.close()
                self.last_error = f"MQTT broker rejected connection (code {rc})"
                return False

            # Subscribe to all commands under luxpane/<node>/cmd/#
            s.sendall(_build_subscribe(1, f"luxpane/{node}/cmd/#"))
            s.sendall(_build_publish(avail_topic, "online", retain=True))
            s.setblocking(False)
            self._sock = s
            self.connected = True
            self.last_error = ""
            self._announced_monitors.clear()
            self._dirty_discovery = True
            self._dirty_state = True
            return True
        except Exception as exc:
            self.last_error = str(exc)
            self.connected = False
            return False

    def _publish_discovery_and_state(self) -> None:
        sock = self._sock
        if sock is None:
            return
        with self._lock:
            do_disc = self._dirty_discovery
            do_state = self._dirty_state
            self._dirty_discovery = False
            self._dirty_state = False
            st = dict(self._latest_state)
            mons = list(self._latest_monitors)
            scenes = list(self._latest_scenes) or ["day", "night", "dark", "focus"]

        node = self.config["node_id"]
        pref = self.config["discovery_prefix"]
        base = f"luxpane/{node}"
        avail = f"{base}/availability"
        dev_block = {
            "identifiers": [f"luxpane_{node}"],
            "name": f"LuxPane ({platform.node() or node})",
            "manufacturer": "LuxPane",
            "model": "Unified Display & Desk RGB Controller",
            "sw_version": "1.3.0",
        }

        out_buf = bytearray()

        if do_disc:
            # 1. Desk / Hexagon RGB Light
            rgb_cfg = {
                "name": "Desk RGB",
                "unique_id": f"luxpane_{node}_desk_rgb",
                "schema": "json",
                "state_topic": f"{base}/state/rgb",
                "command_topic": f"{base}/cmd/rgb",
                "availability_topic": avail,
                "brightness": True,
                "supported_color_modes": ["rgb"],
                "effect": True,
                "effect_list": ["Solid", "Spectrum Fade", "Ambient Mode"],
                "icon": "mdi:hexagon-outline",
                "device": dev_block,
            }
            out_buf.extend(_build_publish(f"{pref}/light/luxpane_{node}/desk_rgb/config", json.dumps(rgb_cfg), retain=True))

            # 2. Keyboard Light
            kbd_cfg = {
                "name": "Keyboard RGB",
                "unique_id": f"luxpane_{node}_keyboard",
                "schema": "json",
                "state_topic": f"{base}/state/kbd",
                "command_topic": f"{base}/cmd/kbd",
                "availability_topic": avail,
                "brightness": True,
                "supported_color_modes": ["rgb"],
                "icon": "mdi:keyboard-outline",
                "device": dev_block,
            }
            out_buf.extend(_build_publish(f"{pref}/light/luxpane_{node}/keyboard/config", json.dumps(kbd_cfg), retain=True))

            # 3. Scene Select
            sc_cfg = {
                "name": "Active Scene",
                "unique_id": f"luxpane_{node}_scene",
                "state_topic": f"{base}/state/scene",
                "command_topic": f"{base}/cmd/scene",
                "availability_topic": avail,
                "options": scenes,
                "icon": "mdi:palette-outline",
                "device": dev_block,
            }
            out_buf.extend(_build_publish(f"{pref}/select/luxpane_{node}/scene/config", json.dumps(sc_cfg), retain=True))

            # 4. All Displays Brightness Number
            all_bri_cfg = {
                "name": "All Displays Brightness",
                "unique_id": f"luxpane_{node}_all_displays",
                "state_topic": f"{base}/state/all_displays",
                "command_topic": f"{base}/cmd/all_displays",
                "availability_topic": avail,
                "min": 0,
                "max": 100,
                "step": 1,
                "unit_of_measurement": "%",
                "icon": "mdi:brightness-6",
                "device": dev_block,
            }
            out_buf.extend(_build_publish(f"{pref}/number/luxpane_{node}/all_displays/config", json.dumps(all_bri_cfg), retain=True))

            # 5. Per-Display Brightness Numbers
            slug_map: dict[str, str] = {}
            for idx, m in enumerate(mons):
                mid = str(m.get("id", f"disp_{idx}"))
                mname = str(m.get("name", f"Display {idx + 1}"))
                slug = f"d{idx + 1}_{_slugify(mname)[:24]}"
                slug_map[slug] = mid
                self._announced_monitors.add(mid)
                d_cfg = {
                    "name": f"{mname} Brightness",
                    "unique_id": f"luxpane_{node}_{slug}",
                    "state_topic": f"{base}/state/display/{slug}",
                    "command_topic": f"{base}/cmd/display/{slug}",
                    "availability_topic": avail,
                    "min": 0,
                    "max": 100,
                    "step": 1,
                    "unit_of_measurement": "%",
                    "icon": "mdi:monitor-shimmer",
                    "device": dev_block,
                }
                out_buf.extend(_build_publish(f"{pref}/number/luxpane_{node}/{slug}/config", json.dumps(d_cfg), retain=True))
            with self._lock:
                self._monitor_slug_to_id.update(slug_map)

        if do_state and st:
            hx = str(st.get("hex", "00d9ff")).lstrip("#")
            if len(hx) == 6:
                r, g, b = int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16)
            else:
                r, g, b = 0, 217, 255
            eff = "Ambient Mode" if st.get("ambient") else ("Spectrum Fade" if st.get("fading") else "Solid")
            rgb_state_msg = {
                "state": "ON" if st.get("power", True) else "OFF",
                "brightness": max(0, min(255, int(round(float(st.get("brightness", 1.0)) * 255)))),
                "color_mode": "rgb",
                "color": {"r": r, "g": g, "b": b},
                "effect": eff,
            }
            out_buf.extend(_build_publish(f"{base}/state/rgb", json.dumps(rgb_state_msg), retain=True))

            khx = str(st.get("kbd_hex", hx)).lstrip("#")
            if len(khx) == 6:
                kr, kg, kb = int(khx[0:2], 16), int(khx[2:4], 16), int(khx[4:6], 16)
            else:
                kr, kg, kb = r, g, b
            kbd_state_msg = {
                "state": "ON" if st.get("kbd_power", True) else "OFF",
                "brightness": max(0, min(255, int(round(float(st.get("kbd_brightness", 0.7)) * 255)))),
                "color_mode": "rgb",
                "color": {"r": kr, "g": kg, "b": kb},
            }
            out_buf.extend(_build_publish(f"{base}/state/kbd", json.dumps(kbd_state_msg), retain=True))

            act_sc = str(st.get("active_scene", ""))
            if act_sc in scenes:
                out_buf.extend(_build_publish(f"{base}/state/scene", act_sc, retain=True))

            if mons:
                vals = [int(m.get("brightness", 50)) for m in mons if int(m.get("brightness", -1)) >= 0]
                if vals:
                    avg = int(round(sum(vals) / len(vals)))
                    out_buf.extend(_build_publish(f"{base}/state/all_displays", str(avg), retain=True))
                with self._lock:
                    id_to_slug = {v: k for k, v in self._monitor_slug_to_id.items()}
                for m in mons:
                    mid = str(m.get("id", ""))
                    slug = id_to_slug.get(mid)
                    if slug:
                        out_buf.extend(_build_publish(f"{base}/state/display/{slug}", str(int(m.get("brightness", 50))), retain=True))

        if out_buf:
            sock.sendall(bytes(out_buf))

    def _consume_incoming(self, rx_buf: bytearray) -> None:
        node = self.config["node_id"]
        cmd_prefix = f"luxpane/{node}/cmd/"

        while len(rx_buf) >= 2:
            b0 = rx_buf[0]
            # Decode MQTT remaining length
            mult = 1
            rem_len = 0
            idx = 1
            complete_len = False
            while idx < len(rx_buf) and idx <= 4:
                enc = rx_buf[idx]
                rem_len += (enc & 0x7F) * mult
                mult *= 128
                idx += 1
                if (enc & 0x80) == 0:
                    complete_len = True
                    break
            if not complete_len or len(rx_buf) < idx + rem_len:
                break

            pkt_body = bytes(rx_buf[idx : idx + rem_len])
            del rx_buf[: idx + rem_len]

            pkt_type = (b0 >> 4) & 0x0F
            if pkt_type == 3 and len(pkt_body) >= 2:  # PUBLISH
                qos = (b0 >> 1) & 0x03
                tlen = struct.unpack_from("!H", pkt_body, 0)[0]
                pos = 2 + tlen
                if len(pkt_body) < pos:
                    continue
                topic = pkt_body[2:pos].decode("utf-8", errors="replace")
                if qos > 0:
                    if len(pkt_body) < pos + 2:
                        continue
                    pkt_id = struct.unpack_from("!H", pkt_body, pos)[0]
                    pos += 2
                    if qos == 1 and self._sock is not None:
                        try:
                            self._sock.sendall(struct.pack("!BBH", 0x40, 2, pkt_id))  # PUBACK
                        except Exception:
                            pass
                payload_str = pkt_body[pos:].decode("utf-8", errors="replace").strip()
                if topic.startswith(cmd_prefix):
                    sub_key = topic[len(cmd_prefix) :]
                    if sub_key.startswith("display/"):
                        slug = sub_key.split("/", 1)[1]
                        with self._lock:
                            mid = self._monitor_slug_to_id.get(slug, "")
                        if mid:
                            self._on_command(f"display:{mid}", payload_str)
                    else:
                        self._on_command(sub_key, payload_str)

    def _run_loop(self) -> None:
        rx_buf = bytearray()
        last_ping = time.monotonic()

        while not self._stop_evt.is_set():
            if self._sock is None:
                rx_buf.clear()
                if not self._connect():
                    self._stop_evt.wait(5.0)
                    continue
                last_ping = time.monotonic()

            try:
                if self._dirty_discovery or self._dirty_state:
                    self._publish_discovery_and_state()

                now = time.monotonic()
                if now - last_ping >= 30.0 and self._sock is not None:
                    self._sock.sendall(b"\xc0\x00")  # PINGREQ
                    last_ping = now

                sock = self._sock
                if sock is None:
                    continue
                r, _, _ = select.select([sock], [], [], 0.4)
                if r:
                    chunk = sock.recv(4096)
                    if not chunk:
                        raise ConnectionError("MQTT broker closed socket")
                    rx_buf.extend(chunk)
                    self._consume_incoming(rx_buf)
                elif self._wake_evt.is_set():
                    self._wake_evt.clear()
            except BlockingIOError:
                continue
            except Exception as exc:
                self.last_error = str(exc)
                self._close_socket(publish_offline=False)
                self._stop_evt.wait(3.0)
