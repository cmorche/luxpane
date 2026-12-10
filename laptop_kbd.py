#!/usr/bin/env python3
"""
Internal laptop keyboard backlight controller with ACPI/UPower lid-state gating.

Uses `org.freedesktop.UPower.KbdBacklight` on the system D-Bus (rootless, works
out-of-the-box on Framework, ThinkPad, Dell, HP, ASUS, and Apple laptops) with a
sysfs `/sys/class/leds/*kbd_backlight*` fallback. Refuses to modify brightness
whenever the laptop lid is closed so backlight adjustments never wake or drain
power inside a closed lid.
"""

from __future__ import annotations

import argparse
import glob
from pathlib import Path

import dbus

UPOWER_BUS = "org.freedesktop.UPower"
UPOWER_PATH = "/org/freedesktop/UPower"
UPOWER_IFACE = "org.freedesktop.UPower"
KBD_PATH = "/org/freedesktop/UPower/KbdBacklight"
KBD_IFACE = "org.freedesktop.UPower.KbdBacklight"


def is_lid_open() -> bool:
    """Return True if the laptop lid is open (or if no lid switch exists)."""
    # 1. Prefer UPower LidIsClosed property on system bus
    try:
        sys_bus = dbus.SystemBus()
        obj = sys_bus.get_object(UPOWER_BUS, UPOWER_PATH)
        props = dbus.Interface(obj, "org.freedesktop.DBus.Properties")
        if bool(props.Get(UPOWER_IFACE, "LidIsPresent")):
            return not bool(props.Get(UPOWER_IFACE, "LidIsClosed"))
    except Exception:
        pass

    # 2. Fallback to /proc/acpi/button/lid/*/state
    for state_path in glob.glob("/proc/acpi/button/lid/*/state"):
        try:
            text = Path(state_path).read_text(encoding="utf-8").lower()
            if "closed" in text:
                return False
            if "open" in text:
                return True
        except OSError:
            continue
    return True


def _find_sysfs_kbd_led() -> Path | None:
    leds_dir = Path("/sys/class/leds")
    if not leds_dir.exists():
        return None
    for entry in sorted(leds_dir.iterdir()):
        if "kbd_backlight" in entry.name.lower():
            return entry
    return None


class LaptopKeyboardBacklight:
    """Controls the built-in laptop keyboard backlight via UPower D-Bus or sysfs."""

    def __init__(self) -> None:
        self._sysfs_path = _find_sysfs_kbd_led()
        self._max_bri: int | None = None

    def is_available(self) -> bool:
        return self.get_max_brightness() > 0

    def get_max_brightness(self) -> int:
        if self._max_bri is not None and self._max_bri > 0:
            return self._max_bri
        try:
            sys_bus = dbus.SystemBus()
            obj = sys_bus.get_object(UPOWER_BUS, KBD_PATH)
            iface = dbus.Interface(obj, KBD_IFACE)
            val = int(iface.GetMaxBrightness())
            if val > 0:
                self._max_bri = val
                return val
        except Exception:
            pass

        if self._sysfs_path is not None:
            try:
                val = int((self._sysfs_path / "max_brightness").read_text(encoding="utf-8").strip())
                if val > 0:
                    self._max_bri = val
                    return val
            except Exception:
                pass
        return 0

    def get_brightness(self) -> float:
        """Return normalized brightness 0.0..1.0."""
        max_b = self.get_max_brightness()
        if max_b <= 0:
            return 0.0
        try:
            sys_bus = dbus.SystemBus()
            obj = sys_bus.get_object(UPOWER_BUS, KBD_PATH)
            iface = dbus.Interface(obj, KBD_IFACE)
            cur = int(iface.GetBrightness())
            return max(0.0, min(1.0, cur / float(max_b)))
        except Exception:
            pass

        if self._sysfs_path is not None:
            try:
                cur = int((self._sysfs_path / "brightness").read_text(encoding="utf-8").strip())
                return max(0.0, min(1.0, cur / float(max_b)))
            except Exception:
                pass
        return 0.0

    def set_brightness(self, ratio: float, require_lid_open: bool = True) -> tuple[bool, str]:
        """Set normalized brightness 0.0..1.0. Skips safely if lid is closed."""
        if require_lid_open and not is_lid_open():
            return False, "Laptop lid is closed (skipping internal keyboard backlight)"

        max_b = self.get_max_brightness()
        if max_b <= 0:
            return False, "No internal laptop keyboard backlight detected"

        clamped = max(0.0, min(1.0, float(ratio)))
        raw = int(round(clamped * max_b))

        try:
            sys_bus = dbus.SystemBus()
            obj = sys_bus.get_object(UPOWER_BUS, KBD_PATH)
            iface = dbus.Interface(obj, KBD_IFACE)
            iface.SetBrightness(dbus.Int32(raw))
            return True, ""
        except Exception as dbus_err:
            if self._sysfs_path is not None:
                try:
                    (self._sysfs_path / "brightness").write_text(f"{raw}\n", encoding="utf-8")
                    return True, ""
                except Exception as sysfs_err:
                    return False, f"Internal keyboard backlight failed: {sysfs_err}"
            return False, f"Internal keyboard backlight failed: {dbus_err}"


def main() -> int:
    parser = argparse.ArgumentParser(description="LuxPane internal laptop keyboard backlight CLI.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="Show internal keyboard backlight and lid status")
    p_set = sub.add_parser("set", help="Set brightness percentage (0..100) if lid is open")
    p_set.add_argument("percent", type=int)
    args = parser.parse_args()

    ctrl = LaptopKeyboardBacklight()
    if args.cmd == "status":
        print(f"Available: {ctrl.is_available()}")
        print(f"Lid open:  {is_lid_open()}")
        print(f"Max level: {ctrl.get_max_brightness()}")
        print(f"Current:   {int(round(ctrl.get_brightness() * 100))}%")
        return 0

    if args.cmd == "set":
        ok, err = ctrl.set_brightness(args.percent / 100.0, require_lid_open=True)
        if not ok:
            print(err)
            return 1
        print(f"Set internal laptop keyboard backlight to {args.percent}%")
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
