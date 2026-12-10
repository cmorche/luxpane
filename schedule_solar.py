#!/usr/bin/env python3
"""
Pure-Python NOAA sunrise/sunset and custom-time display brightness scheduler for LuxPane.

Computes local sunrise and sunset times from latitude/longitude without any external
packages or network calls, or uses custom HH:MM day/night transition times, and
smoothly interpolates target display brightness across a configurable ramp window.
"""

from __future__ import annotations

import datetime
import math
from typing import Any

DEFAULT_SCHEDULE: dict[str, Any] = {
    "enabled": False,
    "mode": "solar",           # "solar" (sunrise/sunset) or "custom" (HH:MM)
    "latitude": 40.7128,
    "longitude": -74.0060,
    "day_time": "07:00",
    "night_time": "21:00",
    "day_brightness": 75,
    "night_brightness": 30,
    "transition_minutes": 30,
    "warm_rgb_at_night": False,
}


def _parse_hhmm(text: str, fallback_minutes: int) -> int:
    try:
        parts = str(text).strip().split(":")
        h = max(0, min(23, int(parts[0])))
        m = max(0, min(59, int(parts[1])))
        return h * 60 + m
    except Exception:
        return fallback_minutes


def _fmt_minutes(total_min: float) -> str:
    m = int(round(total_min)) % (24 * 60)
    return f"{m // 60:02d}:{m % 60:02d}"


def compute_solar_times(
    lat: float,
    lon: float,
    date_local: datetime.datetime | None = None,
) -> tuple[float, float]:
    """
    Return (sunrise_minutes, sunset_minutes) in local wall-clock minutes since midnight
    using the NOAA solar zenith (90.833 deg) approximation.
    """
    now = date_local or datetime.datetime.now().astimezone()
    tz_offset_hours = (now.utcoffset().total_seconds() / 3600.0) if now.utcoffset() else 0.0
    day_of_year = now.timetuple().tm_yday

    def calc_event(is_sunrise: bool) -> float:
        lng_hour = lon / 15.0
        t = day_of_year + ((6.0 if is_sunrise else 18.0) - lng_hour) / 24.0
        m = (0.9856 * t) - 3.289
        l_sun = m + (1.916 * math.sin(math.radians(m))) + (0.020 * math.sin(math.radians(2.0 * m))) + 282.634
        l_sun %= 360.0

        ra = math.degrees(math.atan(0.91764 * math.tan(math.radians(l_sun)))) % 360.0
        l_quad = (math.floor(l_sun / 90.0)) * 90.0
        ra_quad = (math.floor(ra / 90.0)) * 90.0
        ra = (ra + (l_quad - ra_quad)) / 15.0

        sin_dec = 0.39782 * math.sin(math.radians(l_sun))
        cos_dec = math.cos(math.asin(sin_dec))
        cos_h = (math.cos(math.radians(90.833)) - (sin_dec * math.sin(math.radians(lat)))) / (
            cos_dec * math.cos(math.radians(lat))
        )
        # Clamp for polar day/night edge cases
        if cos_h > 1.0:
            return 7 * 60.0 if is_sunrise else 17 * 60.0
        if cos_h < -1.0:
            return 4 * 60.0 if is_sunrise else 22 * 60.0

        h_deg = 360.0 - math.degrees(math.acos(cos_h)) if is_sunrise else math.degrees(math.acos(cos_h))
        h_hrs = h_deg / 15.0
        t_local = h_hrs + ra - (0.06571 * t) - 6.622
        ut = (t_local - lng_hour) % 24.0
        local_hrs = (ut + tz_offset_hours) % 24.0
        return local_hrs * 60.0

    return calc_event(True), calc_event(False)


def evaluate_schedule(cfg: dict[str, Any], now: datetime.datetime | None = None) -> dict[str, Any]:
    """
    Evaluate the current schedule and return:
      {
        "target_brightness": int (0..100),
        "phase": "day" | "night" | "sunrise" | "sunset",
        "day_start": "HH:MM",
        "night_start": "HH:MM",
        "summary": "Day 07:04 - Night 16:48 (target 30%)",
      }
    """
    now_dt = now or datetime.datetime.now().astimezone()
    cur_min = now_dt.hour * 60.0 + now_dt.minute + now_dt.second / 60.0

    mode = str(cfg.get("mode", "solar")).lower().strip()
    if mode == "custom":
        day_start = float(_parse_hhmm(cfg.get("day_time", "07:00"), 7 * 60))
        night_start = float(_parse_hhmm(cfg.get("night_time", "21:00"), 21 * 60))
    else:
        lat = float(cfg.get("latitude", 40.7128))
        lon = float(cfg.get("longitude", -74.0060))
        day_start, night_start = compute_solar_times(lat, lon, now_dt)

    day_bri = max(0, min(100, int(cfg.get("day_brightness", 75))))
    night_bri = max(0, min(100, int(cfg.get("night_brightness", 30))))
    ramp = max(1.0, min(180.0, float(cfg.get("transition_minutes", 30))))

    if day_start <= cur_min < day_start + ramp:
        frac = (cur_min - day_start) / ramp
        bri = int(round(night_bri + (day_bri - night_bri) * frac))
        phase = "sunrise"
    elif day_start + ramp <= cur_min < night_start:
        bri = day_bri
        phase = "day"
    elif night_start <= cur_min < night_start + ramp:
        frac = (cur_min - night_start) / ramp
        bri = int(round(day_bri + (night_bri - day_bri) * frac))
        phase = "sunset"
    else:
        bri = night_bri
        phase = "night"

    ds_str = _fmt_minutes(day_start)
    ns_str = _fmt_minutes(night_start)
    return {
        "target_brightness": bri,
        "phase": phase,
        "day_start": ds_str,
        "night_start": ns_str,
        "summary": f"{mode.title()}: Day {ds_str}, Night {ns_str} -> {bri}% ({phase})",
    }
