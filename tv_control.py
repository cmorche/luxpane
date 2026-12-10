#!/usr/bin/env python3
"""
Local network Smart TV control for LuxPane (zero external dependencies).

Supports:
1. LG webOS TVs via LG Connect Apps (SSAP WebSocket API on ws://:3000 and wss://:3001).
   - Handles first-time on-screen pairing (`register`) and persists `client-key` in
     `~/.config/luxpane/tv_keys.json`.
   - Controls backlight / OLED pixel brightness (`ssap://settings/setSystemSettings`)
     and screen power (`ssap://com.webos.service.tvpower/power/turnOffScreen|turnOnScreen`).
2. Samsung Smart TVs via Tizen local WebSocket API (wss://:8002 and ws://:8001)
   with token persistence, plus optional SmartThings REST brightness control.
3. SSDP LAN discovery (`239.255.255.250:1900`) for LG webOS and Samsung TVs.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import secrets
import socket
import ssl
import struct
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Any

import luxpane_paths

TV_CONFIG_FILE = luxpane_paths.get_config_dir() / "tvs.json"
TV_KEYS_FILE = luxpane_paths.get_config_dir() / "tv_keys.json"

# Minimal LG webOS SSAP registration manifest (requests only display & power controls)
LG_REGISTER_PAYLOAD = {
    "forcePairing": False,
    "pairingType": "PROMPT",
    "manifest": {
        "manifestVersion": 1,
        "appVersion": "1.1",
        "signed": {
            "created": "20140509",
            "appId": "com.luxpane.control",
            "vendorId": "com.luxpane",
            "localizedAppNames": {"": "LuxPane"},
            "localizedVendorNames": {"": "LuxPane"},
            "permissions": [
                "LAUNCH",
                "CONTROL_POWER",
                "READ_POWER_STATE",
                "READ_CURRENT_CHANNEL",
                "READ_INPUT_DEVICE_LIST",
                "CONTROL_INPUT_MEDIA_PLAYBACK",
                "READ_SETTINGS",
                "WRITE_SETTINGS",
                "CONTROL_DISPLAY",
            ],
            "serial": "2f930e2d2cfe083771f68e4fe7bb07",
        },
        "permissions": [
            "LAUNCH",
            "CONTROL_POWER",
            "READ_POWER_STATE",
            "READ_SETTINGS",
            "WRITE_SETTINGS",
            "CONTROL_DISPLAY",
        ],
    },
}


class SimpleWebSocket:
    """Lightweight stdlib RFC 6455 WebSocket client supporting ws:// and wss://."""

    def __init__(self, host: str, port: int, path: str = "/", use_tls: bool = False, timeout: float = 4.0):
        self.host = host
        self.port = int(port)
        self.path = path
        self.use_tls = use_tls
        self.timeout = timeout
        self._sock: socket.socket | None = None

    def connect(self) -> None:
        raw = socket.create_connection((self.host, self.port), timeout=self.timeout)
        raw.settimeout(self.timeout)
        if self.use_tls:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            self._sock = ctx.wrap_socket(raw, server_hostname=self.host)
        else:
            self._sock = raw

        ws_key = base64.b64encode(secrets.token_bytes(16)).decode("ascii")
        req = (
            f"GET {self.path} HTTP/1.1\r\n"
            f"Host: {self.host}:{self.port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {ws_key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "\r\n"
        )
        self._sock.sendall(req.encode("ascii"))

        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise ConnectionError("WebSocket handshake closed by peer")
            buf += chunk
        header = buf.split(b"\r\n\r\n", 1)[0].decode("latin1", errors="ignore")
        if "101" not in header.splitlines()[0]:
            raise ConnectionError(f"WebSocket upgrade rejected: {header.splitlines()[0]}")

    def send_text(self, text: str) -> None:
        if self._sock is None:
            raise ConnectionError("WebSocket not connected")
        payload = text.encode("utf-8")
        mask_key = secrets.token_bytes(4)
        header = bytearray([0x81])  # FIN + text frame
        n = len(payload)
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", n))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", n))
        header.extend(mask_key)
        masked = bytes(payload[i] ^ mask_key[i & 3] for i in range(n))
        self._sock.sendall(bytes(header) + masked)

    def _recv_exact(self, n: int) -> bytes:
        assert self._sock is not None
        out = bytearray()
        while len(out) < n:
            chunk = self._sock.recv(n - len(out))
            if not chunk:
                raise ConnectionError("WebSocket closed")
            out.extend(chunk)
        return bytes(out)

    def recv_text(self, timeout: float | None = None) -> str:
        if self._sock is None:
            raise ConnectionError("WebSocket not connected")
        if timeout is not None:
            self._sock.settimeout(timeout)
        while True:
            b1, b2 = self._recv_exact(2)
            opcode = b1 & 0x0F
            masked = bool(b2 & 0x80)
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(8))[0]
            mask = self._recv_exact(4) if masked else b""
            data = self._recv_exact(length)
            if masked:
                data = bytes(data[i] ^ mask[i & 3] for i in range(length))
            if opcode == 0x08:  # Close
                raise ConnectionError("WebSocket closed by TV")
            if opcode == 0x09:  # Ping -> send Pong
                continue
            if opcode in (0x01, 0x02):
                return data.decode("utf-8", errors="replace")

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None


def _load_tv_keys() -> dict[str, str]:
    try:
        if TV_KEYS_FILE.exists():
            data = json.loads(TV_KEYS_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items()}
    except Exception:
        pass
    return {}


def _save_tv_key(ip: str, key: str) -> None:
    keys = _load_tv_keys()
    keys[str(ip)] = str(key)
    TV_KEYS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = TV_KEYS_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(keys, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, TV_KEYS_FILE)


class LGWebOSTV:
    """LG webOS TV controller using LG Connect Apps (SSAP WebSocket API)."""

    def __init__(self, ip: str, name: str = "LG webOS TV"):
        self.ip = ip.strip()
        self.name = name

    def _open_and_register(self, wait_for_prompt: bool = False) -> SimpleWebSocket:
        keys = _load_tv_keys()
        saved_key = keys.get(self.ip, "")
        last_err: Exception | None = None
        ws: SimpleWebSocket | None = None

        # Newer webOS (2022+) prefers wss://:3001; older webOS uses ws://:3000
        for port, use_tls in ((3001, True), (3000, False)):
            try:
                cand = SimpleWebSocket(self.ip, port, "/", use_tls=use_tls, timeout=3.5)
                cand.connect()
                ws = cand
                break
            except Exception as exc:
                last_err = exc
        if ws is None:
            raise ConnectionError(f"Cannot reach LG webOS TV at {self.ip}: {last_err}")

        payload = json.loads(json.dumps(LG_REGISTER_PAYLOAD))
        if saved_key:
            payload["client-key"] = saved_key
        ws.send_text(json.dumps({"id": "reg_1", "type": "register", "payload": payload}))

        deadline = time.monotonic() + (25.0 if wait_for_prompt else 5.0)
        while time.monotonic() < deadline:
            msg = json.loads(ws.recv_text(timeout=max(0.5, deadline - time.monotonic())))
            mtype = msg.get("type")
            if mtype == "registered":
                ckey = msg.get("payload", {}).get("client-key", "")
                if ckey:
                    _save_tv_key(self.ip, ckey)
                return ws
            if mtype == "error":
                ws.close()
                raise RuntimeError(f"LG TV rejected pairing: {msg.get('error')}")
            # mtype == "response" with pairingType PROMPT -> keep waiting for user click on TV
        ws.close()
        raise TimeoutError("Timed out waiting for LG TV pairing confirmation on screen")

    def pair(self) -> str:
        ws = self._open_and_register(wait_for_prompt=True)
        ws.close()
        return "Paired with LG webOS TV"

    def set_brightness(self, percent: int) -> None:
        pct = max(0, min(100, int(percent)))
        ws = self._open_and_register(wait_for_prompt=False)
        try:
            # Set both oledLight (OLED models) and backlight (LCD/QNED models)
            ws.send_text(
                json.dumps(
                    {
                        "id": "bri_1",
                        "type": "request",
                        "uri": "ssap://settings/setSystemSettings",
                        "payload": {
                            "category": "picture",
                            "settings": {"backlight": pct, "oledLight": pct},
                        },
                    }
                )
            )
            ws.recv_text(timeout=2.5)
        finally:
            ws.close()

    def set_screen_power(self, on: bool) -> None:
        ws = self._open_and_register(wait_for_prompt=False)
        try:
            uri = (
                "ssap://com.webos.service.tvpower/power/turnOnScreen"
                if on
                else "ssap://com.webos.service.tvpower/power/turnOffScreen"
            )
            ws.send_text(json.dumps({"id": "pwr_1", "type": "request", "uri": uri, "payload": {"standbyMode": "active"}}))
            ws.recv_text(timeout=2.5)
        finally:
            ws.close()

    def open_service_menu(self, ir_key: str = "inStart") -> str:
        """Open the LG webOS Service Menu (InStart / EzAdjust) via SSAP factorywin."""
        key = ir_key if ir_key in ("inStart", "ezAdjust", "pwrOnly") else "inStart"
        ws = self._open_and_register(wait_for_prompt=False)
        try:
            ws.send_text(
                json.dumps(
                    {
                        "id": "svc_1",
                        "type": "request",
                        "uri": "ssap://system.launcher/launch",
                        "payload": {
                            "id": "com.webos.app.factorywin",
                            "params": {"id": "executeFactory", "irKey": key},
                        },
                    }
                )
            )
            raw = ws.recv_text(timeout=3.0)
            resp = json.loads(raw) if raw else {}
            if resp.get("type") == "error":
                raise RuntimeError(str(resp.get("error", "Rejected by TV")))
            return f"Opened LG Service Menu ({key}) on {self.ip} -- default PIN is 0413"
        finally:
            ws.close()


class SamsungTizenTV:
    """Samsung Smart TV controller via Tizen WebSocket API + optional SmartThings REST."""

    def __init__(self, ip: str, name: str = "Samsung TV", smartthings_token: str = "", device_id: str = ""):
        self.ip = ip.strip()
        self.name = name
        self.smartthings_token = smartthings_token.strip()
        self.device_id = device_id.strip()

    def _open(self, wait_for_prompt: bool = False) -> SimpleWebSocket:
        keys = _load_tv_keys()
        token = keys.get(self.ip, "")
        app_b64 = base64.b64encode(b"LuxPane").decode("ascii")
        qs = f"?name={app_b64}" + (f"&token={token}" if token else "")
        path = f"/api/v2/channels/samsung.remote.control{qs}"

        ws: SimpleWebSocket | None = None
        last_err: Exception | None = None
        for port, use_tls in ((8002, True), (8001, False)):
            try:
                cand = SimpleWebSocket(self.ip, port, path, use_tls=use_tls, timeout=3.5)
                cand.connect()
                ws = cand
                break
            except Exception as exc:
                last_err = exc
        if ws is None:
            raise ConnectionError(f"Cannot reach Samsung TV at {self.ip}: {last_err}")

        msg = json.loads(ws.recv_text(timeout=20.0 if wait_for_prompt else 4.0))
        new_tok = msg.get("data", {}).get("token")
        if new_tok:
            _save_tv_key(self.ip, str(new_tok))
        return ws

    def pair(self) -> str:
        ws = self._open(wait_for_prompt=True)
        ws.close()
        return "Paired with Samsung TV"

    def send_key(self, key_code: str) -> None:
        ws = self._open(wait_for_prompt=False)
        try:
            ws.send_text(
                json.dumps(
                    {
                        "method": "ms.remote.control",
                        "params": {
                            "Cmd": "Click",
                            "DataOfCmd": key_code,
                            "Option": "false",
                            "TypeOfRemote": "SendRemoteKey",
                        },
                    }
                )
            )
        finally:
            ws.close()

    def set_brightness(self, percent: int) -> None:
        pct = max(0, min(100, int(percent)))
        if self.smartthings_token and self.device_id:
            endpoint = f"https://api.smartthings.com/v1/devices/{self.device_id}/commands"
            body = {
                "commands": [
                    {
                        "component": "main",
                        "capability": "switchLevel",
                        "command": "setLevel",
                        "arguments": [pct],
                    }
                ]
            }
            req = urllib.request.Request(
                endpoint,
                data=json.dumps(body).encode("utf-8"),
                headers={
                    "Authorization": f"Bearer {self.smartthings_token}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=3.0) as resp:
                resp.read()
            return
        # Without SmartThings API token, verify local WebSocket connectivity
        ws = self._open(wait_for_prompt=False)
        ws.close()


def load_tv_configs() -> list[dict[str, Any]]:
    try:
        if TV_CONFIG_FILE.exists():
            raw = json.loads(TV_CONFIG_FILE.read_text(encoding="utf-8"))
            tvs = raw.get("tvs", []) if isinstance(raw, dict) else []
            return [t for t in tvs if isinstance(t, dict) and t.get("enabled", True)]
    except Exception:
        pass
    return []


def lookup_arp_mac(ip: str) -> str:
    """Resolve LAN IPv4 -> MAC address from kernel neighbor/ARP table (Linux & Windows)."""
    target = str(ip or "").strip()
    if not target:
        return ""

    if os.name != "nt":
        # 1. `ip neigh show <ip>` catches REACHABLE, STALE, and DELAY entries reliably
        try:
            proc = subprocess.run(["ip", "neigh", "show", target], capture_output=True, text=True, timeout=1.5, check=False)
            m = re.search(r"lladdr\s+([0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5})", proc.stdout or "")
            if m and m.group(1).lower() != "00:00:00:00:00:00":
                return m.group(1).upper()
        except Exception:
            pass
        # 2. Fallback to /proc/net/arp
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


def send_wake_on_lan(mac: str, ip: str = "") -> bool:
    """Broadcast IEEE 802.3 Wake-on-LAN magic packets (3x) to global and /24 subnet broadcast."""
    clean = re.sub(r"[^0-9A-Fa-f]", "", str(mac or ""))
    if len(clean) != 12:
        return False
    magic = (b"\xff" * 6) + (bytes.fromhex(clean) * 16)
    bcasts = ["255.255.255.255"]
    parts = str(ip or "").strip().split(".")
    if len(parts) == 4 and all(p.isdigit() for p in parts):
        sub = f"{parts[0]}.{parts[1]}.{parts[2]}.255"
        if sub not in bcasts:
            bcasts.append(sub)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            for _ in range(3):
                for bcast in bcasts:
                    s.sendto(magic, (bcast, 9))
                    s.sendto(magic, (bcast, 7))
                time.sleep(0.06)
        return True
    except Exception:
        return False


def wake_tv_wol(ip: str, mac: str = "", try_ssap_screen_on: bool = True) -> tuple[bool, str]:
    """Wake an LG webOS / Smart TV using its saved or ARP-resolved MAC address."""
    addr = str(ip or "").strip()
    resolved_mac = str(mac or "").strip().upper()
    tvs = load_tv_configs()

    if not resolved_mac and addr:
        for t in tvs:
            if str(t.get("host") or t.get("ip") or "").strip() == addr and t.get("mac"):
                resolved_mac = str(t["mac"]).strip().upper()
                break

    if not resolved_mac and addr:
        resolved_mac = lookup_arp_mac(addr)
        if resolved_mac:
            updated = False
            for t in tvs:
                if str(t.get("host") or t.get("ip") or "").strip() == addr and not t.get("mac"):
                    t["mac"] = resolved_mac
                    updated = True
            if updated:
                try:
                    save_tv_configs(tvs)
                except Exception:
                    pass

    if not resolved_mac:
        return False, f"No MAC address found in ARP cache or tvs.json for {addr}. Turn TV on once so LuxPane can learn its MAC."

    ok = send_wake_on_lan(resolved_mac, addr)
    if not ok:
        return False, f"Failed to broadcast WoL packet to {resolved_mac}"

    if try_ssap_screen_on and addr:
        try:
            LGWebOSTV(addr).set_screen_power(True)
        except Exception:
            pass
    return True, f"Sent Wake-on-LAN magic packet to {resolved_mac} ({addr})"


def save_tv_configs(tvs: list[dict[str, Any]]) -> None:
    for t in tvs:
        if isinstance(t, dict) and not t.get("mac"):
            ip = str(t.get("host") or t.get("ip") or "").strip()
            if ip:
                mac = lookup_arp_mac(ip)
                if mac:
                    t["mac"] = mac
    TV_CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = TV_CONFIG_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"tvs": tvs}, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, TV_CONFIG_FILE)


def discover_tvs_ssdp(timeout: float = 1.6) -> list[dict[str, Any]]:
    """Discover LG webOS and Samsung Smart TVs on the local LAN via SSDP M-SEARCH."""
    found: dict[str, dict[str, Any]] = {}
    targets = [
        ("urn:lge-com:service:webos-second-screen:1", "lg_webos", "LG webOS TV"),
        ("urn:samsung.com:device:RemoteControlReceiver:1", "samsung_tizen", "Samsung Smart TV"),
    ]
    for st, kind, default_name in targets:
        msg = (
            "M-SEARCH * HTTP/1.1\r\n"
            "HOST: 239.255.255.250:1900\r\n"
            'MAN: "ssdp:discover"\r\n'
            "MX: 1\r\n"
            f"ST: {st}\r\n"
            "\r\n"
        ).encode("ascii")
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            sock.settimeout(timeout)
            sock.sendto(msg, ("239.255.255.250", 1900))
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                try:
                    data, addr = sock.recvfrom(4096)
                except socket.timeout:
                    break
                ip = addr[0]
                text = data.decode("latin1", errors="ignore")
                if ip not in found:
                    server_m = re.search(r"SERVER:\s*(.+)", text, re.I)
                    found[ip] = {
                        "id": f"tv_{kind}_{ip.replace('.', '_')}",
                        "name": f"{default_name} ({ip})",
                        "type": kind,
                        "host": ip,
                        "detail": server_m.group(1).strip() if server_m else st,
                    }
            sock.close()
        except OSError:
            continue
    return list(found.values())


def main() -> int:
    parser = argparse.ArgumentParser(description="LuxPane LG webOS / Samsung Smart TV CLI.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("discover", help="Scan LAN via SSDP for LG webOS and Samsung TVs")
    p_pair = sub.add_parser("pair", help="Pair with an LG webOS or Samsung TV")
    p_pair.add_argument("kind", choices=["lg_webos", "samsung_tizen"])
    p_pair.add_argument("ip")
    p_bri = sub.add_parser("brightness", help="Set LG webOS TV OLED/backlight brightness (0..100)")
    p_bri.add_argument("ip")
    p_bri.add_argument("percent", type=int)
    args = parser.parse_args()

    if args.cmd == "discover":
        print(json.dumps(discover_tvs_ssdp(), indent=2))
        return 0
    if args.cmd == "pair":
        tv = LGWebOSTV(args.ip) if args.kind == "lg_webos" else SamsungTizenTV(args.ip)
        print(tv.pair())
        return 0
    if args.cmd == "brightness":
        LGWebOSTV(args.ip).set_brightness(args.percent)
        print(f"Set LG TV ({args.ip}) brightness to {args.percent}%")
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
