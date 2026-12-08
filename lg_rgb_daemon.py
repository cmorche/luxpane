#!/usr/bin/env python3
"""
Session D-Bus daemon for unified monitor controls, LG UltraGear RGB lighting, and QMK keyboards.

Exposes bus name `com.local.LGUltraGearRGB` at `/com/local/LGUltraGearRGB`.

Key optimizations implemented:
- Persistent HID file descriptors for both LG RGB (`LGRGBDevice`) and QMK Raw HID
  (`QMKKeyboardController`), eliminating per-frame sysfs scans and open/close syscalls.
- Debounced atomic state persistence (500 ms timer writing via temporary file + os.replace)
  to prevent disk write amplification during high-rate slider drags.
- Asynchronous monitor discovery and DDC/CI polling on a worker thread so slow I2C/ddcutil
  queries never block the GLib main loop or cause Spectrum Fade animation stutter.
"""

from __future__ import annotations

import colorsys
import json
import os
import threading
import time
from pathlib import Path

import dbus
import dbus.mainloop.glib
import dbus.service
from gi.repository import GLib

import lg_rgb
import monitor_control
import qmk_srgb

BUS_NAME = "com.local.LGUltraGearRGB"
OBJ_PATH = "/com/local/LGUltraGearRGB"
IFACE_NAME = "com.local.LGUltraGearRGB"
STATE_FILE = Path.home() / ".config" / "lg-ultragear-rgb" / "state.json"


class LGRGBService(dbus.service.Object):
    def __init__(self, bus_name: dbus.service.BusName):
        super().__init__(bus_name, OBJ_PATH)

        # Persisted user lighting state
        self.power = True
        self.hue = 190.0            # Degrees 0.0..360.0
        self.saturation = 1.0       # Linear slider position 0.0..1.0 (mapped via log curve)
        self.brightness = 1.0       # Monitor RGB brightness 0.0..1.0
        self.fading = False
        self.period = 15.0          # Seconds per full spectrum cycle
        self.slot = 1
        self.sync_keyboard = False
        self.kbd_brightness = 0.7   # Independent keyboard brightness 0.0..1.0
        self.kbd_effect = 1         # Standalone QMK effect ID when sync_keyboard is False
        self.kbd_speed = 0.5        # Standalone QMK effect speed 0.0..1.0

        # Runtime state and persistent HID handles
        self.hex_color = "00d9ff"
        self.last_error = ""
        self.kbd_error = ""
        self._lg_dev = lg_rgb.LGRGBDevice()
        self._kbd_dev = qmk_srgb.QMKKeyboardController()
        self._kbd_solid_active = False
        self._fade_source_id: int | None = None
        self._save_source_id: int | None = None
        self._fade_start = 0.0
        self._mode_active = False
        self._last_tx_time = 0.0
        self._last_rgb_tuple: tuple[int, int, int] | None = None

        # Cached multi-monitor state populated asynchronously
        self._monitors_lock = threading.Lock()
        self._monitors_cache: list[dict] = []
        self._monitors_refreshing = False

        self._load_state()
        if self.power:
            if self.fading:
                self._start_fade_timer()
            else:
                self._apply_hsv(force=True)

        # Trigger initial non-blocking monitor discovery
        self._trigger_monitors_refresh()

    # ------------------------------------------------------------------
    # State persistence (debounced & atomic)
    # ------------------------------------------------------------------

    def _load_state(self) -> None:
        try:
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            self.power = bool(data.get("power", True))
            self.hue = float(data.get("hue", 190.0)) % 360.0
            self.saturation = max(0.0, min(1.0, float(data.get("saturation", 1.0))))
            self.brightness = max(0.0, min(1.0, float(data.get("brightness", 1.0))))
            self.fading = bool(data.get("fading", False))
            self.period = max(1.0, float(data.get("period", 15.0)))
            self.sync_keyboard = bool(data.get("sync_keyboard", False))
            self.kbd_brightness = max(0.0, min(1.0, float(data.get("kbd_brightness", self.brightness))))
            self.kbd_effect = int(data.get("kbd_effect", 1))
            self.kbd_speed = max(0.0, min(1.0, float(data.get("kbd_speed", 0.5))))
        except Exception:
            pass

    def _schedule_save_state(self) -> None:
        """Coalesce rapid slider updates into a single disk write after 500 ms of inactivity."""
        if self._save_source_id is not None:
            GLib.source_remove(self._save_source_id)
        self._save_source_id = GLib.timeout_add(500, self._flush_save_state)

    def _flush_save_state(self) -> bool:
        self._save_source_id = None
        try:
            STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = STATE_FILE.with_suffix(".json.tmp")
            payload = {
                "power": self.power,
                "hue": round(self.hue, 2),
                "saturation": round(self.saturation, 3),
                "brightness": round(self.brightness, 3),
                "fading": self.fading,
                "period": round(self.period, 2),
                "sync_keyboard": self.sync_keyboard,
                "kbd_brightness": round(self.kbd_brightness, 3),
                "kbd_effect": self.kbd_effect,
                "kbd_speed": round(self.kbd_speed, 3),
            }
            tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            os.replace(tmp_path, STATE_FILE)
        except Exception:
            pass
        return False

    # ------------------------------------------------------------------
    # Hardware RGB helpers (LG UltraGear + QMK Keyboard)
    # ------------------------------------------------------------------

    def _hsv_to_rgb_tuple(self, hue_deg: float, sat_slider: float, val: float) -> tuple[int, int, int]:
        eff_sat = lg_rgb.log_saturation(sat_slider)
        rf, gf, bf = colorsys.hsv_to_rgb((hue_deg % 360.0) / 360.0, eff_sat, val)
        return int(round(rf * 255)), int(round(gf * 255)), int(round(bf * 255))

    def _send_lg_cmd(self, cmd_hex: str) -> bool:
        try:
            self._lg_dev.send_cmd(cmd_hex)
            self.last_error = ""
            return True
        except FileNotFoundError:
            # Allow keyboard-only setups to run without flagging a fatal error.
            self.last_error = ""
            return False
        except PermissionError as e:
            self.last_error = f"Permission denied ({e.filename}). Install udev/70-monitor-rgb.rules."
            return False
        except Exception as e:
            self.last_error = str(e)
            return False

    def _send_lg_rgb(self, r: int, g: int, b: int) -> bool:
        try:
            self._lg_dev.set_slot_rgb(self.slot, r, g, b)
            self.last_error = ""
            return True
        except FileNotFoundError:
            self.last_error = ""
            return False
        except PermissionError as e:
            self.last_error = f"Permission denied ({e.filename}). Install udev/70-monitor-rgb.rules."
            return False
        except Exception as e:
            self.last_error = str(e)
            return False

    def _apply_keyboard_synced(self, power_on: bool = True) -> None:
        if not self.sync_keyboard:
            return
        try:
            self._kbd_dev.open()
            self._kbd_dev.save_snapshot()
            if not power_on:
                self._kbd_dev.set_off()
                self._kbd_solid_active = False
            else:
                self._kbd_dev.set_hsv(
                    self.hue,
                    lg_rgb.log_saturation(self.saturation),
                    self.kbd_brightness,
                    ensure_solid=not self._kbd_solid_active,
                )
                self._kbd_solid_active = True
            self.kbd_error = ""
        except PermissionError as e:
            self.kbd_error = f"Keyboard permission denied ({e.filename}). Install udev/70-monitor-rgb.rules."
            self._kbd_solid_active = False
        except FileNotFoundError:
            self.kbd_error = ""
            self._kbd_solid_active = False
        except Exception as e:
            self.kbd_error = f"Keyboard: {e}"
            self._kbd_solid_active = False

    def _release_keyboard(self) -> None:
        try:
            self._kbd_dev.restore_snapshot()
            st = self._kbd_dev.get_state()
            self.kbd_effect = int(st.get("effect", 1))
            self.kbd_speed = round(int(st.get("speed", 128)) / 255.0, 3)
            self.kbd_error = ""
        except FileNotFoundError:
            self.kbd_error = ""
        except Exception as e:
            self.kbd_error = f"Keyboard: {e}"
        self._kbd_solid_active = False

    def _apply_hsv(self, force: bool = False) -> None:
        rgb = self._hsv_to_rgb_tuple(self.hue, self.saturation, self.brightness)
        self.hex_color = f"{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"
        now = time.monotonic()

        # Re-assert static slot mode after >2 s idle to recover from monitor sleep or external CLI tools.
        if force or not self._mode_active or (now - self._last_tx_time) > 2.0:
            if self._send_lg_cmd(lg_rgb.CONTROL_COMMANDS[f"color{self.slot}"]):
                self._mode_active = True
                self._last_rgb_tuple = None

        if self._mode_active and (force or rgb != self._last_rgb_tuple):
            if self._send_lg_rgb(*rgb):
                self._last_tx_time = now
                self._last_rgb_tuple = rgb

        self._apply_keyboard_synced(power_on=True)

    def _stop_fade_timer(self) -> None:
        if self._fade_source_id is not None:
            GLib.source_remove(self._fade_source_id)
            self._fade_source_id = None

    def _start_fade_timer(self) -> None:
        self._stop_fade_timer()
        self._fade_start = time.monotonic() - (self.hue / 360.0) * self.period
        self._mode_active = False
        self._last_rgb_tuple = None
        self._fade_source_id = GLib.timeout_add(66, self._fade_tick)

    def _fade_tick(self) -> bool:
        if not self.fading or not self.power:
            self._fade_source_id = None
            return False
        elapsed = time.monotonic() - self._fade_start
        self.hue = ((elapsed % self.period) / self.period) * 360.0
        rgb = self._hsv_to_rgb_tuple(self.hue, self.saturation, self.brightness)
        if rgb != self._last_rgb_tuple or not self._mode_active:
            self.hex_color = f"{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"
            if not self._mode_active:
                if self._send_lg_cmd(lg_rgb.CONTROL_COMMANDS[f"color{self.slot}"]):
                    self._mode_active = True
            if self._mode_active:
                if self._send_lg_rgb(*rgb):
                    self._last_tx_time = time.monotonic()
                    self._last_rgb_tuple = rgb
            self._apply_keyboard_synced(power_on=True)
        return True

    def _combined_error(self) -> str:
        parts = [e for e in (self.last_error, self.kbd_error) if e]
        return " | ".join(parts)

    # ------------------------------------------------------------------
    # D-Bus Methods: RGB & QMK Keyboard Lighting
    # ------------------------------------------------------------------

    @dbus.service.method(IFACE_NAME, in_signature="b", out_signature="s")
    def SetPower(self, enabled: bool) -> str:
        self.power = bool(enabled)
        if not self.power:
            self._stop_fade_timer()
            self._mode_active = False
            self._send_lg_cmd(lg_rgb.CONTROL_COMMANDS["off"])
            if self.sync_keyboard:
                self._apply_keyboard_synced(power_on=False)
        else:
            self._send_lg_cmd(lg_rgb.CONTROL_COMMANDS["on"])
            self._mode_active = False
            if self.fading:
                self._start_fade_timer()
            else:
                self._apply_hsv(force=True)
        self._schedule_save_state()
        return self._combined_error()

    @dbus.service.method(IFACE_NAME, in_signature="ddd", out_signature="s")
    def SetHSV(self, hue: float, saturation: float, brightness: float) -> str:
        self.hue = float(hue) % 360.0
        self.saturation = max(0.0, min(1.0, float(saturation)))
        self.brightness = max(0.0, min(1.0, float(brightness)))
        self.fading = False
        self._stop_fade_timer()
        if not self.power:
            self.power = True
            self._mode_active = False
        self._apply_hsv()
        self._schedule_save_state()
        return self._combined_error()

    @dbus.service.method(IFACE_NAME, in_signature="bdd", out_signature="s")
    def SetFade(self, enabled: bool, period: float, brightness: float) -> str:
        self.fading = bool(enabled)
        self.period = max(1.0, float(period))
        self.brightness = max(0.0, min(1.0, float(brightness)))
        if self.fading:
            self.power = True
            self._start_fade_timer()
        else:
            self._stop_fade_timer()
            if self.power:
                self._apply_hsv(force=True)
        self._schedule_save_state()
        return self._combined_error()

    @dbus.service.method(IFACE_NAME, in_signature="b", out_signature="s")
    def SetKeyboardSync(self, enabled: bool) -> str:
        self.sync_keyboard = bool(enabled)
        if self.sync_keyboard:
            self._kbd_solid_active = False
            self._apply_keyboard_synced(power_on=self.power)
        else:
            self._release_keyboard()
        self._schedule_save_state()
        return self._combined_error()

    @dbus.service.method(IFACE_NAME, in_signature="d", out_signature="s")
    def SetKeyboardBrightness(self, brightness: float) -> str:
        self.kbd_brightness = max(0.0, min(1.0, float(brightness)))
        if self.sync_keyboard and self.power:
            self._apply_keyboard_synced(power_on=True)
        else:
            try:
                self._kbd_dev.open()
                st = self._kbd_dev.get_state()
                self._kbd_dev.set_hsv(
                    (st["hue"] / 255.0) * 360.0,
                    st["sat"] / 255.0,
                    self.kbd_brightness,
                    ensure_solid=False,
                )
                self.kbd_error = ""
            except Exception as e:
                self.kbd_error = f"Keyboard: {e}"
        self._schedule_save_state()
        return self._combined_error()

    @dbus.service.method(IFACE_NAME, in_signature="id", out_signature="s")
    def SetKeyboardEffect(self, effect_id: int, speed: float) -> str:
        """Set a standalone built-in QMK lighting effect and speed when not synced to monitor."""
        self.kbd_effect = int(effect_id)
        self.kbd_speed = max(0.0, min(1.0, float(speed)))
        self.sync_keyboard = False
        self._kbd_solid_active = False
        try:
            self._kbd_dev.set_effect(self.kbd_effect, speed_0_1=self.kbd_speed)
            self.kbd_error = ""
        except Exception as e:
            self.kbd_error = f"Keyboard: {e}"
        self._schedule_save_state()
        return self._combined_error()

    @dbus.service.method(IFACE_NAME, in_signature="", out_signature="s")
    def SaveKeyboardEEPROM(self) -> str:
        try:
            self._kbd_dev.save_eeprom()
            self.kbd_error = ""
        except Exception as e:
            self.kbd_error = f"Keyboard: {e}"
        return self._combined_error()

    @dbus.service.method(IFACE_NAME, in_signature="", out_signature="s")
    def GetStateJson(self) -> str:
        try:
            lg_path = lg_rgb.find_lg_hidraw()
        except Exception:
            lg_path = ""

        kbds = qmk_srgb.discover_qmk_devices()
        kbd_present = len(kbds) > 0
        kbd_name = kbds[0]["name"] if kbd_present else ""
        kbd_proto = self._kbd_dev.protocol if self._kbd_dev.protocol else ""

        return json.dumps(
            {
                "power": self.power,
                "hue": round(self.hue, 1),
                "saturation": round(self.saturation, 3),
                "brightness": round(self.brightness, 3),
                "fading": self.fading,
                "period": round(self.period, 1),
                "sync_keyboard": self.sync_keyboard,
                "kbd_present": kbd_present,
                "kbd_name": kbd_name,
                "kbd_protocol": kbd_proto,
                "kbd_brightness": round(self.kbd_brightness, 3),
                "kbd_effect": self.kbd_effect,
                "kbd_speed": round(self.kbd_speed, 3),
                "hex": self.hex_color,
                "has_lg_rgb": bool(lg_path),
                "device": lg_path,
                "error": self._combined_error(),
            }
        )

    # ------------------------------------------------------------------
    # D-Bus Methods: Unified Generic Monitor Control (async-cached)
    # ------------------------------------------------------------------

    def _trigger_monitors_refresh(self) -> None:
        with self._monitors_lock:
            if self._monitors_refreshing:
                return
            self._monitors_refreshing = True

        def worker() -> None:
            try:
                fresh = monitor_control.get_all_monitors_state(include_internal=False, brightness_only=True)
                with self._monitors_lock:
                    self._monitors_cache = fresh
            finally:
                with self._monitors_lock:
                    self._monitors_refreshing = False

        threading.Thread(target=worker, daemon=True).start()

    @dbus.service.method(IFACE_NAME, in_signature="b", out_signature="s")
    def GetAllMonitorsJson(self, force_refresh: bool) -> str:
        """
        Return cached list of all controllable monitors immediately and optionally trigger
        a background refresh so slow DDC/CI buses never freeze the UI or RGB fade loop.
        """
        with self._monitors_lock:
            empty = len(self._monitors_cache) == 0
        if empty:
            # First call on cold start: populate synchronously once.
            fresh = monitor_control.get_all_monitors_state(include_internal=False, brightness_only=True)
            with self._monitors_lock:
                self._monitors_cache = fresh
        elif force_refresh:
            self._trigger_monitors_refresh()

        with self._monitors_lock:
            return json.dumps(self._monitors_cache)

    @dbus.service.method(IFACE_NAME, in_signature="ssi", out_signature="s")
    def SetMonitorProperty(self, monitor_id: str, prop: str, val: int) -> str:
        mid = str(monitor_id)
        pname = str(prop)
        ival = int(val)

        # Optimistically update in-memory cache so subsequent reads reflect the user's change.
        with self._monitors_lock:
            for m in self._monitors_cache:
                if m.get("id") == mid:
                    if pname in ("brightness", "contrast", "volume", "input", "color_preset"):
                        m[pname] = ival
                    elif pname == "mute":
                        m["muted"] = bool(ival)

        return monitor_control.set_monitor_property(mid, pname, ival)


def main() -> None:
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    session_bus = dbus.SessionBus()
    bus_name = dbus.service.BusName(BUS_NAME, session_bus)
    LGRGBService(bus_name)
    loop = GLib.MainLoop()
    loop.run()


if __name__ == "__main__":
    main()
