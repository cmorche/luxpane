#!/usr/bin/env python3
"""
Backwards-compatible RayNeo CLI/API shim delegating to the device-agnostic `xr_glasses` module.
"""

from __future__ import annotations

import xr_glasses
from xr_glasses import (
    RAYNEO_BRI_MAX_STEP as BRIGHTNESS_MAX_STEP,
    RAYNEO_BRI_MIN_STEP as BRIGHTNESS_MIN_STEP,
    RayNeoHID,
    kscreen_set_brightness,
    kscreen_set_mode,
    kscreen_set_power,
    rayneo_pct_to_step as pct_to_hw_step,
)


def discover_rayneo_hid():
    return [d for d in xr_glasses.discover_xr_glasses() if d.get("xr_vendor") == "rayneo"]


def find_kscreen_output():
    devs = discover_rayneo_hid()
    conn = devs[0].get("connector", "") if devs else ""
    return xr_glasses.find_kscreen_output_for_connector(conn, ("SMARTGLASSES", "RAYNEO"))


if __name__ == "__main__":
    raise SystemExit(xr_glasses.main())
