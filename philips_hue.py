#!/usr/bin/env python3
"""
Philips Hue Bridge discovery, link-button pairing, and Zone/Room RGB control for LuxPane.

Zero external dependencies (uses Python stdlib `urllib.request`, `ssl`, `json`).
- Pairing uses Hue v1 `POST https://<bridge_ip>/api` (press physical Bridge link button once)
  and persists the `hue-application-key` in `~/.config/luxpane/hue_keys.json`.
- Zone/Room discovery and real-time color/brightness control use the modern Hue CLIP v2 API:
  - `GET /clip/v2/resource/zone` and `GET /clip/v2/resource/room`
  - `PUT /clip/v2/resource/grouped_light/<rid>` with accurate sRGB -> CIE 1931 xy conversion.
"""

from __future__ import annotations

import argparse
import json
import os
import ssl
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import luxpane_paths

HUE_KEYS_FILE = luxpane_paths.get_config_dir() / "hue_keys.json"


def _unverified_ssl_ctx() -> ssl.SSLContext:
    """Hue Bridges use a local self-signed TLS certificate on LAN IPs."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def rgb_to_cie_xy(r: int, g: int, b: int) -> tuple[float, float]:
    """
    Convert 8-bit sRGB (0..255) to CIE 1931 (x, y) chromaticity coordinates
    using the Wide RGB D65 matrix recommended by Philips Hue CLIP v2.
    """
    def gamma(v: float) -> float:
        return ((v + 0.055) / 1.055) ** 2.4 if v > 0.04045 else (v / 12.92)

    rf = gamma(max(0.0, min(1.0, r / 255.0)))
    gf = gamma(max(0.0, min(1.0, g / 255.0)))
    bf = gamma(max(0.0, min(1.0, b / 255.0)))

    x_tr = rf * 0.664511 + gf * 0.154324 + bf * 0.162028
    y_tr = rf * 0.283881 + gf * 0.668433 + bf * 0.047685
    z_tr = rf * 0.000088 + gf * 0.072310 + bf * 0.986039
    total = x_tr + y_tr + z_tr
    if total <= 1e-6:
        # Neutral D65 white point fallback
        return (0.3127, 0.3290)
    return (round(x_tr / total, 4), round(y_tr / total, 4))


def load_hue_keys() -> dict[str, str]:
    try:
        if HUE_KEYS_FILE.exists():
            data = json.loads(HUE_KEYS_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items()}
    except Exception:
        pass
    return {}


def save_hue_key(bridge_ip: str, app_key: str) -> None:
    keys = load_hue_keys()
    keys[str(bridge_ip).strip()] = str(app_key).strip()
    HUE_KEYS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = HUE_KEYS_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(keys, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, HUE_KEYS_FILE)


def discover_hue_bridges(timeout: float = 2.5) -> list[dict[str, Any]]:
    """Discover Hue Bridges via Philips mDNS/cloud discovery endpoint (optional LAN helper)."""
    found: list[dict[str, Any]] = []
    try:
        req = urllib.request.Request(
            "https://discovery.meethue.com/",
            headers={"User-Agent": "LuxPane/1.0"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            items = json.loads(resp.read().decode("utf-8", errors="replace"))
        if isinstance(items, list):
            for it in items:
                ip = str(it.get("internalipaddress", "")).strip()
                bid = str(it.get("id", ip)).strip()
                if ip:
                    found.append(
                        {
                            "id": f"hue_bridge_{ip.replace('.', '_')}",
                            "name": f"Philips Hue Bridge ({ip})",
                            "type": "philips_hue",
                            "host": ip,
                            "bridge_id": bid,
                            "detail": "Hue Bridge",
                        }
                    )
    except Exception:
        pass
    return found


class PhilipsHueBridge:
    """Client for a local Philips Hue Bridge (v1 pairing + CLIP v2 Zones/Rooms)."""

    def __init__(self, bridge_ip: str, app_key: str = ""):
        self.bridge_ip = bridge_ip.strip()
        self.app_key = app_key.strip() or load_hue_keys().get(self.bridge_ip, "")
        self._ctx = _unverified_ssl_ctx()

    def pair(self, device_name: str = "luxpane#desktop") -> tuple[bool, str]:
        """
        Attempt to pair with the Hue Bridge. The user must press the physical link
        button on top of the Hue Bridge within 30 seconds before calling pair().
        """
        if not self.bridge_ip:
            return False, "Hue Bridge IP is required"
        body = json.dumps({"devicetype": device_name[:40], "generateclientkey": True}).encode("utf-8")
        last_err = ""
        for scheme in ("https", "http"):
            url = f"{scheme}://{self.bridge_ip}/api"
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
            try:
                ctx = self._ctx if scheme == "https" else None
                with urllib.request.urlopen(req, timeout=4.0, context=ctx) as resp:
                    reply = json.loads(resp.read().decode("utf-8", errors="replace"))
                if isinstance(reply, list) and reply:
                    first = reply[0]
                    if "success" in first and "username" in first["success"]:
                        key = str(first["success"]["username"])
                        self.app_key = key
                        save_hue_key(self.bridge_ip, key)
                        return True, f"Paired with Hue Bridge ({self.bridge_ip})"
                    if "error" in first:
                        desc = str(first["error"].get("description", "Bridge error"))
                        if "link button not pressed" in desc.lower():
                            return False, "Press the physical link button on your Hue Bridge, then click Pair again."
                        return False, f"Hue Bridge error: {desc}"
            except Exception as exc:
                last_err = str(exc)
        return False, f"Cannot reach Hue Bridge at {self.bridge_ip}: {last_err}"

    def _clip_v2_request(self, method: str, path: str, payload: dict[str, Any] | None = None, timeout: float = 2.5) -> dict[str, Any]:
        if not self.app_key:
            raise RuntimeError("Hue Bridge is not paired yet (missing hue-application-key)")
        url = f"https://{self.bridge_ip}/clip/v2/{path.lstrip('/')}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(
            url,
            data=data,
            headers={
                "hue-application-key": self.app_key,
                "Content-Type": "application/json",
            },
            method=method,
        )
        with urllib.request.urlopen(req, timeout=timeout, context=self._ctx) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {}

    def list_zones(self) -> list[dict[str, Any]]:
        """
        Return all Hue Zones and Rooms with their `grouped_light` resource IDs
        so LuxPane can control an entire Zone in a single API call.
        """
        results: list[dict[str, Any]] = []
        for resource_kind in ("zone", "room"):
            try:
                resp = self._clip_v2_request("GET", f"resource/{resource_kind}", timeout=3.0)
            except Exception:
                continue
            for item in resp.get("data", []):
                name = str(item.get("metadata", {}).get("name") or item.get("id", "Hue Zone"))
                grouped_rid = ""
                for svc in item.get("services", []):
                    if svc.get("rtype") == "grouped_light" and svc.get("rid"):
                        grouped_rid = str(svc["rid"])
                        break
                if grouped_rid:
                    results.append(
                        {
                            "id": f"hue_{resource_kind}_{grouped_rid[:8]}",
                            "name": f"{name} ({resource_kind.title()})",
                            "kind": resource_kind,
                            "zone_id": str(item.get("id", "")),
                            "grouped_light_id": grouped_rid,
                            "bridge_ip": self.bridge_ip,
                        }
                    )
        return results

    def set_grouped_light(
        self,
        grouped_light_id: str,
        power: bool,
        r: int,
        g: int,
        b: int,
        brightness: float,
        transition_ms: int = 150,
    ) -> None:
        """Update power, brightness (0..100%), and CIE xy color on a Hue Zone/Room grouped_light."""
        body: dict[str, Any] = {
            "on": {"on": bool(power)},
            "dynamics": {"duration": max(0, int(transition_ms))},
        }
        if power:
            x, y = rgb_to_cie_xy(r, g, b)
            body["dimming"] = {"brightness": round(max(1.0, min(100.0, float(brightness) * 100.0)), 1)}
            body["color"] = {"xy": {"x": x, "y": y}}
        self._clip_v2_request("PUT", f"resource/grouped_light/{grouped_light_id}", payload=body, timeout=2.5)


def main() -> int:
    parser = argparse.ArgumentParser(description="LuxPane Philips Hue Bridge & Zone CLI.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("discover", help="Discover Philips Hue Bridges on the LAN")
    p_pair = sub.add_parser("pair", help="Pair with a Hue Bridge (press physical Bridge button first)")
    p_pair.add_argument("bridge_ip")
    p_zones = sub.add_parser("zones", help="List Zones and Rooms on a paired Hue Bridge")
    p_zones.add_argument("bridge_ip")
    p_color = sub.add_parser("color", help="Set a Zone grouped_light to RRGGBB hex color")
    p_color.add_argument("bridge_ip")
    p_color.add_argument("grouped_light_id")
    p_color.add_argument("hex_color")
    p_color.add_argument("--brightness", type=float, default=0.8)
    args = parser.parse_args()

    if args.cmd == "discover":
        print(json.dumps(discover_hue_bridges(), indent=2))
        return 0
    if args.cmd == "pair":
        ok, msg = PhilipsHueBridge(args.bridge_ip).pair()
        print(msg)
        return 0 if ok else 1
    if args.cmd == "zones":
        print(json.dumps(PhilipsHueBridge(args.bridge_ip).list_zones(), indent=2))
        return 0
    if args.cmd == "color":
        hx = args.hex_color.lstrip("#")
        if len(hx) != 6:
            print("Expected RRGGBB hex color")
            return 2
        r, g, b = int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16)
        PhilipsHueBridge(args.bridge_ip).set_grouped_light(args.grouped_light_id, True, r, g, b, args.brightness)
        print(f"Updated Hue Zone {args.grouped_light_id} -> #{hx.upper()}")
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
