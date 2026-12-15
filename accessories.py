#!/usr/bin/env python3
"""
Network lighting accessory backends for LuxPane (zero external dependencies).

Supports:
1. WLED (ESP8266 / ESP32) via HTTP JSON API (`POST http://<host>/json/state`).
2. Home Assistant Light Entities via REST API (`/api/services/light/turn_on|turn_off`).
3. Home Assistant / ESPHome MQTT JSON Lights via a lightweight stdlib MQTT 3.1.1 client.

All network I/O is dispatched asynchronously on a background worker thread with
latest-value coalescing and rate limiting so slow or unreachable Wi-Fi devices
never stall desktop UI sliders or local USB HID updates.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import luxpane_paths
import philips_hue
import tv_control

CONFIG_FILE = luxpane_paths.get_config_dir() / "accessories.json"

EXAMPLE_CONFIG = {
    "accessories": [
        {
            "id": "wled_desk",
            "name": "Desk WLED Strip",
            "type": "wled",
            "enabled": False,
            "host": "192.168.1.50",
            "segment": 0,
            "sync": True,
            "power": True,
            "brightness": 0.8,
            "min_interval_ms": 90,
        },
        {
            "id": "ha_desk_lamp",
            "name": "Home Assistant Desk Lamp",
            "type": "homeassistant_rest",
            "enabled": False,
            "url": "http://homeassistant.local:8123",
            "token": "PASTE_LONG_LIVED_ACCESS_TOKEN",
            "entity_id": "light.desk_lamp",
            "sync": True,
            "power": True,
            "brightness": 0.8,
            "transition": 0.2,
            "min_interval_ms": 150,
        },
        {
            "id": "ha_mqtt_strip",
            "name": "HA MQTT Bias Light",
            "type": "homeassistant_mqtt",
            "enabled": False,
            "host": "192.168.1.10",
            "port": 1883,
            "username": "",
            "password": "",
            "topic": "homeassistant/light/desk_bias/set",
            "sync": True,
            "power": True,
            "brightness": 0.8,
            "min_interval_ms": 100,
        },
    ]
}


def _mqtt_encode_remaining_length(length: int) -> bytes:
    out = bytearray()
    while True:
        byte = length % 128
        length //= 128
        if length > 0:
            byte |= 0x80
        out.append(byte)
        if length == 0:
            break
    return bytes(out)


def _mqtt_encode_str(s: str) -> bytes:
    raw = s.encode("utf-8")
    return struct.pack("!H", len(raw)) + raw


def mqtt_publish_once(
    host: str,
    port: int,
    topic: str,
    payload: bytes,
    username: str = "",
    password: str = "",
    timeout: float = 2.0,
) -> None:
    """Publish a single QoS 0 MQTT 3.1.1 message using only Python stdlib sockets."""
    client_id = f"luxpane-{int(time.time() * 1000) % 100000}"
    flags = 0x02  # Clean session
    payload_parts = [_mqtt_encode_str(client_id)]
    if username:
        flags |= 0x80
        payload_parts.append(_mqtt_encode_str(username))
        if password:
            flags |= 0x40
            payload_parts.append(_mqtt_encode_str(password))

    var_header = _mqtt_encode_str("MQTT") + bytes([0x04, flags]) + struct.pack("!H", 15)
    connect_body = var_header + b"".join(payload_parts)
    connect_pkt = bytes([0x10]) + _mqtt_encode_remaining_length(len(connect_body)) + connect_body

    pub_body = _mqtt_encode_str(topic) + payload
    pub_pkt = bytes([0x30]) + _mqtt_encode_remaining_length(len(pub_body)) + pub_body
    disconnect_pkt = bytes([0xE0, 0x00])

    with socket.create_connection((host, int(port)), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(connect_pkt)
        connack = sock.recv(4)
        if len(connack) < 4 or connack[0] != 0x20 or connack[3] != 0x00:
            code = connack[3] if len(connack) >= 4 else -1
            raise RuntimeError(f"MQTT CONNACK rejected (code {code})")
        sock.sendall(pub_pkt)
        sock.sendall(disconnect_pkt)


def _unescape_avahi_name(raw: str) -> str:
    """Decode Avahi `-p` decimal escapes such as `Home\\032Assistant` -> `Home Assistant`."""
    return re.sub(r"\\(\d{3})", lambda m: chr(int(m.group(1))) if 32 <= int(m.group(1)) <= 126 else m.group(0), str(raw or ""))


class AccessoryTarget:
    """Base class for a network-connected RGB light accessory."""

    def __init__(self, cfg: dict[str, Any]):
        self.id = str(cfg.get("id") or "accessory")
        self.name = _unescape_avahi_name(str(cfg.get("name") or self.id))
        self.type = str(cfg.get("type") or "unknown")
        self.enabled = bool(cfg.get("enabled", True))
        self.sync = bool(cfg.get("sync", True))
        self.power = bool(cfg.get("power", True))
        self.brightness = max(0.0, min(1.0, float(cfg.get("brightness", 0.8))))
        self.hue = float(cfg.get("hue", 190.0)) % 360.0
        self.saturation = max(0.0, min(1.0, float(cfg.get("saturation", 1.0))))
        self.fading = bool(cfg.get("fading", False))
        self.min_interval = max(0.04, float(cfg.get("min_interval_ms", 100)) / 1000.0)
        self.last_error = ""
        self.last_sent_ts = 0.0
        self.last_rgb = (0, 217, 255)
        self.cfg = dict(cfg)

    def send_state(self, power: bool, r: int, g: int, b: int, brightness: float) -> None:
        raise NotImplementedError

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "type": self.type,
            "enabled": self.enabled,
            "sync": self.sync,
            "power": self.power,
            "brightness": round(self.brightness, 3),
            "hue": round(self.hue, 1),
            "saturation": round(self.saturation, 3),
            "fading": self.fading,
            "last_error": self.last_error,
        }


class WLEDTarget(AccessoryTarget):
    """WLED JSON API target (`POST http://<host>/json/state`)."""

    def send_state(self, power: bool, r: int, g: int, b: int, brightness: float) -> None:
        host = str(self.cfg.get("host", "")).strip()
        if not host:
            raise ValueError("WLED host is not configured")
        url = host if host.startswith("http://") or host.startswith("https://") else f"http://{host}"
        endpoint = f"{url.rstrip('/')}/json/state"
        seg_id = int(self.cfg.get("segment", 0))
        bri_255 = max(1, min(255, int(round(brightness * 255))))
        body: dict[str, Any] = {"on": bool(power), "transition": 2}
        if power:
            body["bri"] = bri_255
            body["seg"] = [{"id": seg_id, "on": True, "fx": 0, "col": [[int(r), int(g), int(b)]]}]

        req = urllib.request.Request(
            endpoint,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            resp.read()


class HomeAssistantRestTarget(AccessoryTarget):
    """Home Assistant REST API light target."""

    def send_state(self, power: bool, r: int, g: int, b: int, brightness: float) -> None:
        base_url = str(self.cfg.get("url", "")).strip().rstrip("/")
        token = str(self.cfg.get("token", "")).strip()
        entity_id = str(self.cfg.get("entity_id", "")).strip()
        if not base_url or not token or not entity_id:
            raise ValueError("Home Assistant url, token, and entity_id are required")

        service = "turn_on" if power else "turn_off"
        endpoint = f"{base_url}/api/services/light/{service}"
        body: dict[str, Any] = {"entity_id": entity_id}
        transition = self.cfg.get("transition")
        if transition is not None:
            body["transition"] = float(transition)
        if power:
            body["rgb_color"] = [int(r), int(g), int(b)]
            body["brightness"] = max(1, min(255, int(round(brightness * 255))))

        req = urllib.request.Request(
            endpoint,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=2.5) as resp:
            resp.read()


class HomeAssistantMqttTarget(AccessoryTarget):
    """Home Assistant / ESPHome MQTT JSON light schema target with persistent TCP session."""

    def __init__(self, cfg: dict[str, Any]):
        super().__init__(cfg)
        self._sock: socket.socket | None = None
        self._last_ping = 0.0

    def _connect(self, host: str, port: int, username: str, password: str, timeout: float = 2.0) -> socket.socket:
        client_id = f"luxpane-{self.id[:12]}-{int(time.time()) % 10000}"
        flags = 0x02  # Clean session
        payload_parts = [_mqtt_encode_str(client_id)]
        if username:
            flags |= 0x80
            payload_parts.append(_mqtt_encode_str(username))
            if password:
                flags |= 0x40
                payload_parts.append(_mqtt_encode_str(password))

        var_header = _mqtt_encode_str("MQTT") + bytes([0x04, flags]) + struct.pack("!H", 60)
        connect_body = var_header + b"".join(payload_parts)
        connect_pkt = bytes([0x10]) + _mqtt_encode_remaining_length(len(connect_body)) + connect_body

        sock = socket.create_connection((host, int(port)), timeout=timeout)
        sock.settimeout(timeout)
        sock.sendall(connect_pkt)
        connack = sock.recv(4)
        if len(connack) < 4 or connack[0] != 0x20 or connack[3] != 0x00:
            sock.close()
            code = connack[3] if len(connack) >= 4 else -1
            raise RuntimeError(f"MQTT CONNACK rejected (code {code})")
        self._last_ping = time.monotonic()
        return sock

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.sendall(bytes([0xE0, 0x00]))
            except OSError:
                pass
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def send_state(self, power: bool, r: int, g: int, b: int, brightness: float) -> None:
        host = str(self.cfg.get("host", "")).strip()
        port = int(self.cfg.get("port", 1883))
        topic = str(self.cfg.get("topic", "")).strip()
        username = str(self.cfg.get("username", ""))
        password = str(self.cfg.get("password", ""))
        if not host or not topic:
            raise ValueError("MQTT host and topic are required")

        payload: dict[str, Any] = {"state": "ON" if power else "OFF"}
        if power:
            payload["brightness"] = max(1, min(255, int(round(brightness * 255))))
            payload["color"] = {"r": int(r), "g": int(g), "b": int(b)}
        pub_body = _mqtt_encode_str(topic) + json.dumps(payload).encode("utf-8")
        pub_pkt = bytes([0x30]) + _mqtt_encode_remaining_length(len(pub_body)) + pub_body

        for attempt in range(2):
            try:
                if self._sock is None:
                    self._sock = self._connect(host, port, username, password)
                elif (time.monotonic() - self._last_ping) > 40.0:
                    self._sock.sendall(bytes([0xC0, 0x00]))  # PINGREQ keepalive
                    self._last_ping = time.monotonic()
                self._sock.sendall(pub_pkt)
                return
            except OSError:
                self.close()
                if attempt == 1:
                    raise


class HyperionTarget(AccessoryTarget):
    """HyperHDR / Hyperion.NG / HyperK JSON-RPC HTTP light target (`POST /json-rpc`)."""

    def send_state(self, power: bool, r: int, g: int, b: int, brightness: float) -> None:
        host = str(self.cfg.get("host", "127.0.0.1")).strip()
        port = int(self.cfg.get("port", 8090))
        priority = int(self.cfg.get("priority", 50))
        token = str(self.cfg.get("token", "")).strip()
        if not host:
            raise ValueError("HyperHDR / Hyperion host is required")

        base = host if host.startswith(("http://", "https://")) else f"http://{host}:{port}"
        endpoint = f"{base.rstrip('/')}/json-rpc"
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"token {token}"

        def post_rpc(body: dict[str, Any]) -> None:
            req = urllib.request.Request(
                endpoint,
                data=json.dumps(body).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=2.0) as resp:
                resp.read()

        if not power:
            # Release LuxPane priority so HyperHDR/Hyperion returns to capture or idle
            post_rpc({"command": "clear", "priority": priority})
            return

        bri_pct = max(0, min(100, int(round(brightness * 100))))
        post_rpc(
            {
                "command": "color",
                "color": [int(r), int(g), int(b)],
                "priority": priority,
                "origin": "LuxPane",
            }
        )
        post_rpc({"command": "adjustment", "adjustment": {"brightness": bri_pct}})


class PhilipsHueTarget(AccessoryTarget):
    """Philips Hue Bridge CLIP v2 Zone / Room grouped_light target."""

    def __init__(self, cfg: dict[str, Any]):
        cfg_copy = dict(cfg)
        # Respect Hue Bridge grouped_light rate limit (~6-10 updates/sec)
        cfg_copy.setdefault("min_interval_ms", 150)
        super().__init__(cfg_copy)
        self._bridge: philips_hue.PhilipsHueBridge | None = None

    def send_state(self, power: bool, r: int, g: int, b: int, brightness: float) -> None:
        bridge_ip = str(self.cfg.get("host") or self.cfg.get("bridge_ip") or "").strip()
        grouped_id = str(self.cfg.get("grouped_light_id") or "").strip()
        app_key = str(self.cfg.get("app_key") or self.cfg.get("token") or "").strip()
        if not bridge_ip or not grouped_id:
            raise ValueError("Philips Hue bridge_ip and grouped_light_id are required")
        if self._bridge is None or self._bridge.bridge_ip != bridge_ip:
            self._bridge = philips_hue.PhilipsHueBridge(bridge_ip, app_key=app_key)
        self._bridge.set_grouped_light(grouped_id, power, r, g, b, brightness)


_VOBOT_TELEMETRY: dict[str, Any] = {"scene": "", "disp_bri": -1, "rport": 19521}


class VobotMiniDockTarget(AccessoryTarget):
    """Vobot Mini Dock two-way ambient RGB & LVGL telemetry target (UDP port 19520)."""

    def __init__(self, cfg: dict[str, Any]):
        cfg_copy = dict(cfg)
        cfg_copy.setdefault("min_interval_ms", 50)
        super().__init__(cfg_copy)
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    def send_state(self, power: bool, r: int, g: int, b: int, brightness: float) -> None:
        host = str(self.cfg.get("host", "")).strip()
        port = int(self.cfg.get("port", 19520))
        if not host:
            raise ValueError("Vobot Mini Dock IP address is required")
        payload: dict[str, Any] = {
            "on": bool(power),
            "r": int(r),
            "g": int(g),
            "b": int(b),
            "bri": max(0, min(100, int(round(brightness * 100)))),
            "rport": int(_VOBOT_TELEMETRY.get("rport", 19521)),
        }
        sc = str(_VOBOT_TELEMETRY.get("scene", ""))
        payload["scene"] = sc
        db = int(_VOBOT_TELEMETRY.get("disp_bri", -1))
        if db >= 0:
            payload["disp_bri"] = db
        self._sock.sendto(json.dumps(payload).encode("utf-8"), (host, port))

    def close(self) -> None:
        try:
            self._sock.close()
        except OSError:
            pass


def _build_target(cfg: dict[str, Any]) -> AccessoryTarget | None:
    kind = str(cfg.get("type", "")).lower().strip()
    if kind == "wled":
        return WLEDTarget(cfg)
    if kind in ("homeassistant_rest", "homeassistant", "ha_rest"):
        return HomeAssistantRestTarget(cfg)
    if kind in ("homeassistant_mqtt", "mqtt", "ha_mqtt"):
        return HomeAssistantMqttTarget(cfg)
    if kind in ("hyperhdr", "hyperion", "hyperk"):
        return HyperionTarget(cfg)
    if kind in ("philips_hue", "hue", "hue_zone"):
        return PhilipsHueTarget(cfg)
    if kind in ("vobot", "vobot_mini_dock"):
        return VobotMiniDockTarget(cfg)
    return None


def _probe_hyperion_endpoint(host: str, port: int) -> dict[str, Any] | None:
    try:
        req = urllib.request.Request(
            f"http://{host}:{port}/json-rpc",
            data=json.dumps({"command": "serverinfo"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=0.6) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        if isinstance(data, dict) and data.get("command") == "serverinfo":
            info = data.get("info", {})
            sw = "HyperHDR" if "hyperhdr" in json.dumps(info).lower() else "Hyperion"
            return {
                "id": f"hyperion_{host.replace('.', '_')}_{port}",
                "name": f"{sw} ({host}:{port})",
                "type": "hyperhdr",
                "host": host,
                "port": port,
                "detail": "Local/LAN JSON-RPC",
            }
    except Exception:
        pass
    return None


def discover_lan_devices() -> list[dict[str, Any]]:
    """
    Auto-discover HyperHDR / Hyperion / HyperK, WLED, Home Assistant, LG webOS TVs,
    and Samsung Smart TVs locally and on the LAN.
    """
    found: dict[str, dict[str, Any]] = {}

    # 1. Probe localhost HyperHDR / Hyperion / HyperK JSON-RPC ports
    for port in (8090, 8092):
        hit = _probe_hyperion_endpoint("127.0.0.1", port)
        if hit:
            found[hit["id"]] = hit

    # 2. Avahi mDNS discovery for HyperHDR, Hyperion, HyperK, WLED, and Home Assistant
    if shutil.which("avahi-browse"):
        service_map = {
            "_hyperhdr-json._tcp": ("hyperhdr", "HyperHDR"),
            "_hyperiond-json._tcp": ("hyperhdr", "Hyperion"),
            "_hyperk._tcp": ("hyperhdr", "HyperK"),
            "_wled._tcp": ("wled", "WLED"),
            "_home-assistant._tcp": ("homeassistant_rest", "Home Assistant"),
            "_hue._tcp": ("philips_hue", "Philips Hue Bridge"),
        }
        try:
            proc = subprocess.run(
                ["avahi-browse", "-a", "-t", "-r", "-p"],
                capture_output=True,
                text=True,
                timeout=3.0,
            )
            for line in proc.stdout.splitlines():
                if not line.startswith("="):
                    continue
                parts = line.split(";")
                if len(parts) < 9:
                    continue
                svc_name = _unescape_avahi_name(parts[3])
                svc_type = parts[4]
                addr = parts[7]
                port_str = parts[8]
                if svc_type not in service_map or ":" in addr:
                    continue
                kind, label = service_map[svc_type]
                port = int(port_str) if port_str.isdigit() else 80
                key = f"{kind}_{addr.replace('.', '_')}_{port}"
                if key in found:
                    continue
                item: dict[str, Any] = {
                    "id": key,
                    "name": f"{svc_name} ({addr})",
                    "type": kind,
                    "host": addr,
                    "port": port,
                    "detail": f"mDNS {label}",
                }
                if kind == "homeassistant_rest":
                    item["url"] = f"http://{addr}:{port}"
                found[key] = item
        except Exception:
            pass

    # 3. SSDP discovery for LG webOS and Samsung Smart TVs
    try:
        for tv in tv_control.discover_tvs_ssdp(timeout=1.4):
            found[tv["id"]] = tv
    except Exception:
        pass

    # 4. Philips Hue Bridge discovery fallback
    try:
        for hb in philips_hue.discover_hue_bridges(timeout=2.0):
            if hb["id"] not in found:
                found[hb["id"]] = hb
    except Exception:
        pass

    return list(found.values())


def fetch_homeassistant_lights(base_url: str, token: str, timeout: float = 3.5) -> list[dict[str, str]]:
    """
    Query Home Assistant `/api/states` and return all `light.*` entities with
    their `entity_id`, `friendly_name`, and current `state` for 1-click UI setup.
    """
    url = str(base_url).strip().rstrip("/")
    tok = str(token).strip()
    if not url or not tok:
        raise ValueError("Home Assistant URL and Long-Lived Access Token are required")
    if not url.startswith(("http://", "https://")):
        url = f"http://{url}:8123"
    req = urllib.request.Request(
        f"{url}/api/states",
        headers={
            "Authorization": f"Bearer {tok}",
            "Content-Type": "application/json",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        items = json.loads(resp.read().decode("utf-8", errors="replace"))
    lights: list[dict[str, str]] = []
    if isinstance(items, list):
        for it in items:
            eid = str(it.get("entity_id", ""))
            if not eid.startswith("light."):
                continue
            attrs = it.get("attributes") or {}
            fname = str(attrs.get("friendly_name") or eid)
            lights.append(
                {
                    "entity_id": eid,
                    "name": fname,
                    "state": str(it.get("state", "")),
                    "url": url,
                }
            )
    lights.sort(key=lambda x: x["name"].lower())
    return lights


def load_raw_config(config_path: Path = CONFIG_FILE) -> list[dict[str, Any]]:
    try:
        if config_path.exists():
            raw = json.loads(config_path.read_text(encoding="utf-8"))
            items = raw.get("accessories", []) if isinstance(raw, dict) else []
            return [x for x in items if isinstance(x, dict)]
    except Exception:
        pass
    return []


def save_raw_config(items: list[dict[str, Any]], config_path: Path = CONFIG_FILE) -> None:
    config_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = config_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"accessories": items}, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, config_path)


class AccessoryManager:
    """Manages enabled WLED / Home Assistant targets with non-blocking coalesced dispatch."""

    def __init__(self, config_path: Path = CONFIG_FILE):
        self.config_path = config_path
        self._lock = threading.Lock()
        self._event = threading.Event()
        self._stop = False
        self._targets: dict[str, AccessoryTarget] = {}
        self._pending: dict[str, tuple[bool, int, int, int, float]] = {}
        self._vobot_rev_started = False
        self.reload()
        self._worker = threading.Thread(target=self._worker_loop, name="luxpane-accessories", daemon=True)
        self._worker.start()

    def set_vobot_telemetry(self, scene: str, disp_bri: int, display_power: bool = True, push_now: bool = False) -> None:
        changed = (_VOBOT_TELEMETRY.get("scene") != scene) or (_VOBOT_TELEMETRY.get("disp_bri") != disp_bri)
        _VOBOT_TELEMETRY["scene"] = str(scene or "")
        _VOBOT_TELEMETRY["disp_bri"] = int(disp_bri)
        if push_now and changed:
            with self._lock:
                queued = False
                for acc_id, t in self._targets.items():
                    if isinstance(t, VobotMiniDockTarget):
                        r, g, b = t.last_rgb
                        eff_p = bool(t.power and display_power) if t.sync else bool(t.power)
                        self._pending[acc_id] = (eff_p, r, g, b, t.brightness)
                        queued = True
                if queued:
                    self._event.set()

    def start_vobot_reverse_listener(self, on_command: Any, port: int = 19521) -> None:
        """Listen on UDP :19521 for rotary encoder & click actions from Vobot Mini Dock."""
        if self._vobot_rev_started:
            return
        self._vobot_rev_started = True
        _VOBOT_TELEMETRY["rport"] = int(port)

        def rev_loop() -> None:
            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind(("0.0.0.0", int(port)))
                sock.settimeout(2.0)
            except Exception:
                return
            while not self._stop:
                try:
                    data, _addr = sock.recvfrom(512)
                    if not data:
                        continue
                    msg = json.loads(data.decode("utf-8", errors="replace"))
                    if isinstance(msg, dict) and msg.get("cmd"):
                        on_command(msg)
                except socket.timeout:
                    continue
                except Exception:
                    continue

        threading.Thread(target=rev_loop, name="luxpane-vobot-reverse", daemon=True).start()

    def reload(self) -> list[dict[str, Any]]:
        targets: dict[str, AccessoryTarget] = {}
        if self.config_path.exists():
            try:
                raw = json.loads(self.config_path.read_text(encoding="utf-8"))
                for item in raw.get("accessories", []):
                    if not isinstance(item, dict) or not item.get("enabled", True):
                        continue
                    target = _build_target(item)
                    if target is not None:
                        targets[target.id] = target
            except Exception:
                pass
        with self._lock:
            self._targets = targets
        return self.list_accessories()

    def list_accessories(self) -> list[dict[str, Any]]:
        with self._lock:
            return [t.to_dict() for t in self._targets.values()]

    def has_accessories(self) -> bool:
        with self._lock:
            return bool(self._targets)

    def sync_all_rgb(self, display_power: bool, r: int, g: int, b: int) -> None:
        """Queue synced RGB color for every enabled accessory whose sync flag is True."""
        with self._lock:
            changed = False
            for acc_id, t in self._targets.items():
                if not t.sync:
                    continue
                t.last_rgb = (r, g, b)
                eff_power = bool(t.power and display_power)
                self._pending[acc_id] = (eff_power, r, g, b, t.brightness)
                changed = True
            if changed:
                self._event.set()

    def set_accessory_power(self, acc_id: str, power: bool) -> bool:
        with self._lock:
            t = self._targets.get(acc_id)
            if t is None:
                return False
            t.power = bool(power)
            r, g, b = t.last_rgb
            self._pending[acc_id] = (t.power, r, g, b, t.brightness)
            self._event.set()
            return True

    def set_accessory_sync(self, acc_id: str, sync: bool, current_rgb: tuple[int, int, int], display_power: bool) -> bool:
        with self._lock:
            t = self._targets.get(acc_id)
            if t is None:
                return False
            t.sync = bool(sync)
            if t.sync:
                t.last_rgb = current_rgb
                self._pending[acc_id] = (bool(t.power and display_power), *current_rgb, t.brightness)
                self._event.set()
            return True

    def set_accessory_brightness(self, acc_id: str, brightness: float, display_power: bool) -> bool:
        with self._lock:
            t = self._targets.get(acc_id)
            if t is None:
                return False
            t.brightness = max(0.0, min(1.0, float(brightness)))
            r, g, b = t.last_rgb
            eff_power = bool(t.power and (display_power if t.sync else True))
            self._pending[acc_id] = (eff_power, r, g, b, t.brightness)
            self._event.set()
            return True

    def set_accessory_hsv(self, acc_id: str, hue: float, saturation: float, brightness: float, rgb: tuple[int, int, int]) -> bool:
        """Set manual color for an accessory (automatically disables sync and independent fade)."""
        with self._lock:
            t = self._targets.get(acc_id)
            if t is None:
                return False
            t.sync = False
            t.fading = False
            t.power = True
            t.hue = float(hue) % 360.0
            t.saturation = max(0.0, min(1.0, float(saturation)))
            t.brightness = max(0.0, min(1.0, float(brightness)))
            t.last_rgb = rgb
            self._pending[acc_id] = (True, rgb[0], rgb[1], rgb[2], t.brightness)
            self._event.set()
            return True

    def set_accessory_fade(self, acc_id: str, enabled: bool) -> bool:
        """Toggle independent spectrum fade for an accessory (disables sync when enabled)."""
        with self._lock:
            t = self._targets.get(acc_id)
            if t is None:
                return False
            t.fading = bool(enabled)
            if t.fading:
                t.sync = False
                t.power = True
            return True

    def tick_independent_fades(self, dt_sec: float, hsv_to_rgb_fn) -> bool:
        """Advance hue for any enabled, unsynced accessory with fading=True. Returns True if any active."""
        any_active = False
        with self._lock:
            for acc_id, t in self._targets.items():
                if not t.power or t.sync or not t.fading:
                    continue
                any_active = True
                t.hue = (t.hue + (360.0 / 18.0) * dt_sec) % 360.0
                rgb = hsv_to_rgb_fn(t.hue, t.saturation, 1.0)
                t.last_rgb = rgb
                self._pending[acc_id] = (True, rgb[0], rgb[1], rgb[2], t.brightness)
            if any_active:
                self._event.set()
        return any_active

    def suspend_all(self) -> None:
        """Temporarily turn off all managed accessories (e.g., on screen lock)."""
        with self._lock:
            changed = False
            for acc_id, t in self._targets.items():
                if t.power:
                    r, g, b = t.last_rgb
                    self._pending[acc_id] = (False, r, g, b, t.brightness)
                    changed = True
            if changed:
                self._event.set()

    def restore_all(self, display_power: bool, current_rgb: tuple[int, int, int]) -> None:
        """Restore managed accessories after screen unlock."""
        with self._lock:
            changed = False
            for acc_id, t in self._targets.items():
                if not t.power:
                    continue
                rgb = current_rgb if t.sync else t.last_rgb
                eff_power = bool(t.power and (display_power if t.sync else True))
                self._pending[acc_id] = (eff_power, *rgb, t.brightness)
                changed = True
            if changed:
                self._event.set()

    def _worker_loop(self) -> None:
        while not self._stop:
            self._event.wait(timeout=0.5)
            self._event.clear()
            while not self._stop:
                now = time.monotonic()
                ready: list[tuple[AccessoryTarget, tuple[bool, int, int, int, float]]] = []
                next_wait: float | None = None
                with self._lock:
                    for acc_id in list(self._pending.keys()):
                        t = self._targets.get(acc_id)
                        if t is None:
                            self._pending.pop(acc_id, None)
                            continue
                        elapsed = now - t.last_sent_ts
                        if elapsed >= t.min_interval:
                            ready.append((t, self._pending.pop(acc_id)))
                        else:
                            rem = t.min_interval - elapsed
                            next_wait = rem if next_wait is None else min(next_wait, rem)
                for t, (power, r, g, b, bri) in ready:
                    try:
                        t.send_state(power, r, g, b, bri)
                        t.last_error = ""
                    except Exception as exc:
                        t.last_error = str(exc)
                    t.last_sent_ts = time.monotonic()
                if next_wait is not None:
                    time.sleep(min(next_wait, 0.1))
                else:
                    break

    def close(self) -> None:
        self._stop = True
        self._event.set()
        with self._lock:
            for t in self._targets.values():
                if hasattr(t, "close"):
                    t.close()

    def export_overrides(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {
                acc_id: {
                    "power": t.power,
                    "sync": t.sync,
                    "brightness": round(t.brightness, 3),
                    "hue": round(t.hue, 1),
                    "saturation": round(t.saturation, 3),
                    "fading": t.fading,
                }
                for acc_id, t in self._targets.items()
            }

    def apply_overrides(self, overrides: dict[str, Any]) -> None:
        if not isinstance(overrides, dict):
            return
        with self._lock:
            for acc_id, ov in overrides.items():
                t = self._targets.get(str(acc_id))
                if t is None or not isinstance(ov, dict):
                    continue
                if "power" in ov:
                    t.power = bool(ov["power"])
                if "sync" in ov:
                    t.sync = bool(ov["sync"])
                if "brightness" in ov:
                    t.brightness = max(0.0, min(1.0, float(ov["brightness"])))
                if "hue" in ov:
                    t.hue = float(ov["hue"]) % 360.0
                if "saturation" in ov:
                    t.saturation = max(0.0, min(1.0, float(ov["saturation"])))
                if "fading" in ov:
                    t.fading = bool(ov["fading"])


def main() -> int:
    parser = argparse.ArgumentParser(description="LuxPane WLED & Home Assistant accessory CLI.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init-config", help="Write example ~/.config/luxpane/accessories.json if missing")
    sub.add_parser("list", help="List enabled accessories from ~/.config/luxpane/accessories.json")
    p_test = sub.add_parser("test", help="Send a test color to all enabled accessories")
    p_test.add_argument("hex_color", nargs="?", default="00d9ff", help="RRGGBB hex color")
    p_test.add_argument("--brightness", type=float, default=0.8)
    args = parser.parse_args()

    if args.cmd == "init-config":
        if CONFIG_FILE.exists():
            print(f"Config already exists: {CONFIG_FILE}")
            return 0
        CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_FILE.write_text(json.dumps(EXAMPLE_CONFIG, indent=2) + "\n", encoding="utf-8")
        print(f"Wrote example config to {CONFIG_FILE}")
        return 0

    mgr = AccessoryManager()
    if args.cmd == "list":
        print(json.dumps(mgr.list_accessories(), indent=2))
        mgr.close()
        return 0

    if args.cmd == "test":
        hx = args.hex_color.lstrip("#")
        if len(hx) != 6 or any(c not in "0123456789abcdefABCDEF" for c in hx):
            print(f"Invalid RRGGBB hex color: {args.hex_color}")
            mgr.close()
            return 2
        r, g, b = int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16)
        with mgr._lock:
            targets = list(mgr._targets.values())
        if not targets:
            print(f"No enabled accessories found in {CONFIG_FILE}")
            mgr.close()
            return 1
        for t in targets:
            try:
                t.send_state(True, r, g, b, args.brightness)
                print(f"OK: {t.name} ({t.type}) -> #{hx.upper()}")
            except Exception as exc:
                print(f"ERROR: {t.name} ({t.type}) -> {exc}")
        mgr.close()
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
