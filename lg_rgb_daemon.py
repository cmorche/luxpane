#!/usr/bin/env python3
"""
Session D-Bus daemon for unified monitor brightness, LG UltraGear RGB, and QMK keyboard lighting.

Exposes bus name `com.local.LGUltraGearRGB` at `/com/local/LGUltraGearRGB`.

Key capabilities:
- Completely independent enable/disable and configuration for Display RGB (LG UltraGear)
  and Keyboard/Accessory RGB (QMK/VIA/Vial/SignalRGB), with an optional Color Sync toggle.
- Persistent HID file descriptors (`LGRGBDevice` and `QMKKeyboardController`) to avoid
  per-frame sysfs scanning and open/close syscalls.
- Debounced atomic state persistence (500 ms timer writing via `.tmp` + `os.replace`).
- Automatic suspend/resume recovery via systemd-logind `PrepareForSleep` on the system bus
  (re-initializes QMK RGB Matrix after s2idle USB resets so keyboard backlighting recovers
  without physically toggling the keyboard power switch).
- Asynchronous monitor brightness polling and RayNeo XR display controls (native hardware
  brightness, 3D SBS, 60/120 Hz refresh, wear auto-sleep, and KScreen DP power).
"""

from __future__ import annotations

import colorsys
import http.server
import json
import os
import secrets
import shutil
import subprocess
import threading
import time
from pathlib import Path

import dbus
import dbus.mainloop.glib
import dbus.service
from gi.repository import GLib

import accessories
import ambient_wayland
import auto_profiles
import ha_mqtt_bridge
import laptop_kbd
import lg_rgb
import monitor_control
import oled_care
import openrgb_sdk
import philips_hue
import qmk_srgb
import schedule_solar
import tv_control
import xr_wear

BUS_NAME = "com.local.LGUltraGearRGB"
OBJ_PATH = "/com/local/LGUltraGearRGB"
IFACE_NAME = "com.local.LGUltraGearRGB"
STATE_FILE = Path.home() / ".config" / "luxpane" / "state.json"
LEGACY_STATE_FILE = Path.home() / ".config" / "lg-ultragear-rgb" / "state.json"
LOCAL_BRIDGE_FILE = Path.home() / ".config" / "luxpane" / "local_bridge.json"

DEFAULT_SCENES = {
    "day": {
        "label": "Day",
        "power": True,
        "hue": 195.0,
        "saturation": 0.45,
        "brightness": 0.9,
        "fading": False,
        "ambient": False,
        "kbd_power": True,
        "sync_keyboard": True,
        "kbd_brightness": 0.75,
        "display_brightness": 80,
    },
    "night": {
        "label": "Night",
        "power": True,
        "hue": 24.0,
        "saturation": 0.85,
        "brightness": 0.45,
        "fading": False,
        "ambient": False,
        "kbd_power": True,
        "sync_keyboard": True,
        "kbd_brightness": 0.45,
        "display_brightness": 35,
    },
    "dark": {
        "label": "Dark",
        "power": False,
        "hue": 24.0,
        "saturation": 0.9,
        "brightness": 0.25,
        "fading": False,
        "ambient": False,
        "kbd_power": False,
        "sync_keyboard": False,
        "kbd_brightness": 0.2,
        "display_brightness": 15,
    },
    "focus": {
        "label": "Focus",
        "power": True,
        "hue": 215.0,
        "saturation": 0.75,
        "brightness": 0.65,
        "fading": False,
        "ambient": False,
        "kbd_power": True,
        "sync_keyboard": False,
        "kbd_hue": 190.0,
        "kbd_saturation": 0.25,
        "kbd_brightness": 0.6,
        "display_brightness": 65,
    },
}


class LGRGBService(dbus.service.Object):
    def __init__(self, bus_name: dbus.service.BusName):
        super().__init__(bus_name, OBJ_PATH)

        # Display RGB state (LG UltraGear rear Hexagon LEDs)
        self.power = True
        self.hue = 190.0            # Degrees 0.0..360.0
        self.saturation = 1.0       # Linear slider position 0.0..1.0 (mapped via log curve)
        self.brightness = 1.0       # Display RGB brightness 0.0..1.0
        self.fading = False
        self.period = 15.0          # Seconds per full spectrum cycle
        self.slot = 1

        # Independent Keyboard / Accessory RGB state (QMK / VIA / Vial / SignalRGB + Internal Laptop)
        self.kbd_target = "external"  # "external" | "internal" | "both"
        self.kbd_power = True
        self.sync_keyboard = False  # When True, mirrors Display RGB hue/sat/fade (keeps own power & brightness)
        self.kbd_hue = 190.0        # Independent keyboard hue when sync_keyboard is False
        self.kbd_saturation = 1.0   # Independent keyboard saturation when sync_keyboard is False
        self.kbd_brightness = 0.7   # Independent keyboard brightness 0.0..1.0
        self.kbd_effect = 1         # Standalone QMK effect ID (1 = Solid Color)
        self.kbd_speed = 0.5        # Standalone QMK effect speed 0.0..1.0
        self._laptop_kbd = laptop_kbd.LaptopKeyboardBacklight()

        # Runtime state and persistent HID handles
        self.hex_color = "00d9ff"
        self.kbd_hex_color = "00d9ff"
        self.last_error = ""
        self.kbd_error = ""
        self._lg_dev = lg_rgb.LGRGBDevice()
        self._kbd_dev = qmk_srgb.QMKKeyboardController()
        self._kbd_solid_active = False
        self._fade_source_id: int | None = None
        self._save_source_id: int | None = None
        self._resume_source_id: int | None = None
        self._fade_start = 0.0
        self._mode_active = False
        self._last_tx_time = 0.0
        self._last_rgb_tuple: tuple[int, int, int] | None = None

        # Ambient Mode, Lock Auto-Off, Scenes, Schedule, and Network Accessories (WLED / Home Assistant / HyperHDR)
        self.ambient = False
        self.ambient_error = ""
        self.ambient_fps = 12
        self.resume_delay_ms = 1800
        self.auto_off_on_lock = True
        self.scroll_reverse = False
        self.scroll_target = "all"  # "all" or "widget_screen"
        self._screen_locked = False
        self.active_scene = ""
        self.scenes: dict[str, dict] = {k: dict(v) for k, v in DEFAULT_SCENES.items()}
        self.schedule: dict = dict(schedule_solar.DEFAULT_SCHEDULE)
        self._schedule_last_phase = ""
        self._schedule_last_bri: int | None = None
        self._schedule_manual_override = False
        self._accessories = accessories.AccessoryManager()
        self._ambient_sampler = ambient_wayland.WaylandAmbientSampler(
            bus=bus_name.get_bus(),
            on_color=self._on_ambient_color,
            on_state=self._on_ambient_state,
            fps=self.ambient_fps,
        )

        # Event push state for D-Bus StateChanged / MonitorsChanged signals & /events long-poll
        self._event_cond = threading.Condition()
        self._state_seq = 1
        self._monitors_seq = 1
        self._notify_source_id: int | None = None
        self._pending_notify_kind = ""

        # Cached multi-monitor brightness state populated asynchronously
        self._monitors_lock = threading.Lock()
        self._monitors_cache: list[dict] = []
        self._monitors_refreshing = False
        self._pending_bri_targets: dict[str, int] = {}
        self._last_mon_write_ts: dict[str, float] = {}
        self._bri_flush_event = threading.Event()
        self._session_bus = bus_name.get_bus()
        self._bri_flush_thread = threading.Thread(target=self._bri_flush_loop, daemon=True)
        self._bri_flush_thread.start()

        # Auto-Profiles (#1), Two-Way Vobot (#2), OLED Care & TV Sync (#4), and HA Two-Way MQTT (#6)
        self._profile_snapshot: dict | None = None
        self._idle_saved_bri: dict[str, int] = {}
        self._idle_saved_rgb_power: bool | None = None
        self._auto_profiles = auto_profiles.AutoProfileController(
            on_apply_action=self._on_auto_profile_apply,
            on_restore=self._on_auto_profile_restore,
        )
        self._oled_care = oled_care.OledCareManager(on_idle_changed=self._on_oled_idle_changed)
        self._ha_bridge = ha_mqtt_bridge.HomeAssistantMqttBridge(on_command=self._on_ha_bridge_command_threadsafe)
        self._pc_rgb = openrgb_sdk.OpenRGBHardwareSync()
        self._fs_query_lock = threading.Lock()
        self._fs_query_event = threading.Event()
        self._fs_query_result: list[dict] = []
        self._xr_wear = xr_wear.XRWearMonitor(
            on_wear_changed=self._on_xr_wear_changed,
            on_persist_sink=self._on_xr_persist_sink_threadsafe,
            get_fullscreen_windows=self._get_live_fullscreen_windows,
            set_glasses_power=self._set_xr_glasses_power_threadsafe,
        )

        self._load_state()
        self._apply_all_initial()
        self._auto_profiles.configure(self._auto_profiles.config, self._session_bus)
        self._oled_care.configure(self._oled_care.config, dispatch_main=GLib.idle_add)
        self._ha_bridge.configure(self._ha_bridge.config)
        self._pc_rgb.configure(self._pc_rgb.config)
        self._xr_wear.configure(self._xr_wear.config, dispatch_main=GLib.idle_add)
        self._accessories.start_vobot_reverse_listener(self._on_vobot_command_threadsafe)
        self._subscribe_sleep_signals()
        self._subscribe_lock_signals(bus_name.get_bus())
        self._subscribe_display_signals(bus_name.get_bus())
        self._trigger_monitors_refresh()
        GLib.timeout_add_seconds(60, self._schedule_tick)
        GLib.timeout_add_seconds(4, self._schedule_tick_once)
        GLib.timeout_add_seconds(4, self._automation_periodic_tick)
        self._acc_fade_last = time.monotonic()
        GLib.timeout_add(80, self._accessory_fade_tick)
        self._start_local_rpc_bridge()

    def _start_local_rpc_bridge(self) -> None:
        """
        Loopback-only authenticated JSON RPC bridge (127.0.0.1 ephemeral port, 0600 token file)
        so QML/desktop widgets can call hot-path methods via native XMLHttpRequest (<0.5 ms)
        without spawning busctl/shell subprocesses.
        """
        allowed_methods = {
            "GetStateJson",
            "SetPower",
            "SetHSV",
            "SetFade",
            "SetAmbient",
            "SetAutoOffOnLock",
            "ApplyScene",
            "SetKeyboardPower",
            "SetKeyboardSync",
            "SetKeyboardHSV",
            "SetKeyboardBrightness",
            "SetKeyboardEffect",
            "SetKeyboardTarget",
            "SaveKeyboardEEPROM",
            "GetAccessoriesJson",
            "SetAccessoryPower",
            "SetAccessorySync",
            "SetAccessoryBrightness",
            "SetAccessoryHSV",
            "SetAccessoryFade",
            "GetAllMonitorsJson",
            "SetMonitorProperty",
            "AdjustMonitorsBrightness",
            "AdjustAllMonitorsBrightness",
            "SetAllMonitorsBrightness",
        }
        token = secrets.token_hex(24)
        service = self

        class RpcHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, _fmt: str, *_args: object) -> None:
                return

            def do_GET(self) -> None:
                if not self.path.startswith("/events") or self.headers.get("X-LuxPane-Token") != token:
                    self.send_response(403)
                    self.end_headers()
                    return
                try:
                    since_seq = 0
                    since_mon = 0
                    if "?" in self.path:
                        qs = self.path.split("?", 1)[1]
                        for pair in qs.split("&"):
                            if "=" not in pair:
                                continue
                            k, v = pair.split("=", 1)
                            if k == "since" and v.isdigit():
                                since_seq = int(v)
                            elif k == "mon" and v.isdigit():
                                since_mon = int(v)

                    with service._event_cond:
                        changed = (service._state_seq > since_seq) or (service._monitors_seq > since_mon)
                        if not changed:
                            service._event_cond.wait(timeout=25.0)
                        cur_seq = service._state_seq
                        cur_mon = service._monitors_seq
                        state_dirty = cur_seq > since_seq
                        mon_dirty = cur_mon > since_mon

                    out: dict[str, object] = {"seq": cur_seq, "mon_seq": cur_mon, "changed": bool(state_dirty or mon_dirty)}
                    if state_dirty or mon_dirty:
                        done = threading.Event()

                        def fetch_snap() -> bool:
                            try:
                                if state_dirty:
                                    out["state"] = service.GetStateJson()
                                if mon_dirty:
                                    with service._monitors_lock:
                                        out["monitors"] = json.dumps(service._monitors_cache)
                            except Exception:
                                pass
                            finally:
                                done.set()
                            return False

                        GLib.idle_add(fetch_snap)
                        done.wait(timeout=2.0)

                    body = json.dumps(out).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except Exception:
                    try:
                        self.send_response(500)
                        self.end_headers()
                    except Exception:
                        pass

            def do_POST(self) -> None:
                if self.path != "/rpc" or self.headers.get("X-LuxPane-Token") != token:
                    self.send_response(403)
                    self.end_headers()
                    return
                try:
                    clen = int(self.headers.get("Content-Length", "0"))
                    raw = self.rfile.read(clen) if clen > 0 else b"{}"
                    req = json.loads(raw.decode("utf-8"))
                    method = str(req.get("method", ""))
                    args = req.get("args") or []
                    if method not in allowed_methods or not isinstance(args, list):
                        self.send_response(400)
                        self.end_headers()
                        return

                    done = threading.Event()
                    box: dict[str, object] = {"res": "", "err": ""}

                    def run_main() -> bool:
                        try:
                            fn = getattr(service, method)
                            box["res"] = str(fn(*args))
                        except Exception as exc:
                            box["err"] = str(exc)
                        finally:
                            done.set()
                        return False

                    GLib.idle_add(run_main)
                    if not done.wait(timeout=4.0):
                        self.send_response(504)
                        self.end_headers()
                        return

                    body = json.dumps({"data": box["res"], "error": box["err"]}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except Exception as exc:
                    body = json.dumps({"data": "", "error": str(exc)}).encode("utf-8")
                    self.send_response(500)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

        try:
            srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), RpcHandler)
            srv.daemon_threads = True
            port = srv.server_address[1]
            LOCAL_BRIDGE_FILE.parent.mkdir(parents=True, exist_ok=True)
            tmp = LOCAL_BRIDGE_FILE.with_suffix(".json.tmp")
            tmp.write_text(json.dumps({"url": f"http://127.0.0.1:{port}/rpc", "token": token}) + "\n", encoding="utf-8")
            os.chmod(tmp, 0o600)
            os.replace(tmp, LOCAL_BRIDGE_FILE)
            self._rpc_server = srv
            threading.Thread(target=srv.serve_forever, name="luxpane-local-rpc", daemon=True).start()
        except Exception:
            self._rpc_server = None

    # ------------------------------------------------------------------
    # State persistence (debounced & atomic)
    # ------------------------------------------------------------------

    def _load_state(self) -> None:
        try:
            src = STATE_FILE if STATE_FILE.exists() else LEGACY_STATE_FILE
            data = json.loads(src.read_text(encoding="utf-8"))
            self.power = bool(data.get("power", True))
            self.hue = float(data.get("hue", 190.0)) % 360.0
            self.saturation = max(0.0, min(1.0, float(data.get("saturation", 1.0))))
            self.brightness = max(0.0, min(1.0, float(data.get("brightness", 1.0))))
            self.fading = bool(data.get("fading", False))
            self.period = max(1.0, float(data.get("period", 15.0)))

            self.kbd_target = str(data.get("kbd_target", "external"))
            if self.kbd_target not in ("external", "internal", "both"):
                self.kbd_target = "external"
            self.kbd_power = bool(data.get("kbd_power", True))
            self.sync_keyboard = bool(data.get("sync_keyboard", False))
            self.kbd_hue = float(data.get("kbd_hue", self.hue)) % 360.0
            self.kbd_saturation = max(0.0, min(1.0, float(data.get("kbd_saturation", self.saturation))))
            self.kbd_brightness = max(0.0, min(1.0, float(data.get("kbd_brightness", self.brightness))))
            self.kbd_effect = int(data.get("kbd_effect", 1))
            self.kbd_speed = max(0.0, min(1.0, float(data.get("kbd_speed", 0.5))))
            self.auto_off_on_lock = bool(data.get("auto_off_on_lock", True))
            self.scroll_reverse = bool(data.get("scroll_reverse", False))
            st = str(data.get("scroll_target", "all")).strip().lower()
            self.scroll_target = st if st in ("all", "widget_screen") else "all"
            self.ambient_fps = max(4, min(30, int(data.get("ambient_fps", 12))))
            self.resume_delay_ms = max(300, min(10000, int(data.get("resume_delay_ms", 1800))))
            if isinstance(data.get("schedule"), dict):
                merged_sched = dict(schedule_solar.DEFAULT_SCHEDULE)
                merged_sched.update(data["schedule"])
                self.schedule = merged_sched
            if isinstance(data.get("scenes"), dict):
                merged = {k: dict(v) for k, v in DEFAULT_SCENES.items()}
                for sid, sc in data["scenes"].items():
                    if isinstance(sc, dict):
                        merged[str(sid)] = dict(sc)
                self.scenes = merged
            if isinstance(data.get("accessory_overrides"), dict):
                self._accessories.apply_overrides(data["accessory_overrides"])
            if isinstance(data.get("auto_profiles"), dict):
                self._auto_profiles.config = auto_profiles.merge_auto_profiles_config(data["auto_profiles"])
            if isinstance(data.get("oled_care"), dict):
                self._oled_care.config = oled_care.merge_oled_care_config(data["oled_care"])
            if isinstance(data.get("ha_bridge"), dict):
                self._ha_bridge.config = ha_mqtt_bridge.merge_ha_bridge_config(data["ha_bridge"])
            if isinstance(data.get("pc_rgb"), dict):
                self._pc_rgb.config = openrgb_sdk.merge_pc_rgb_config(data["pc_rgb"])
            if isinstance(data.get("xr_wear"), dict):
                self._xr_wear.config = xr_wear.merge_xr_wear_config(data["xr_wear"])
        except Exception:
            pass

    @dbus.service.signal(IFACE_NAME, signature="t")
    def StateChanged(self, seq: int) -> None:
        pass

    @dbus.service.signal(IFACE_NAME, signature="")
    def MonitorsChanged(self) -> None:
        pass

    def _broadcast_change(self, state: bool = False, monitors: bool = False) -> None:
        """Coalesce rapid mutations (~40 ms) and push StateChanged/MonitorsChanged to all UIs."""
        if state:
            if self._pending_notify_kind == "monitors":
                self._pending_notify_kind = "both"
            elif self._pending_notify_kind != "both":
                self._pending_notify_kind = "state"
        if monitors:
            if self._pending_notify_kind == "state":
                self._pending_notify_kind = "both"
            elif self._pending_notify_kind != "both":
                self._pending_notify_kind = "monitors"
        if self._notify_source_id is None and self._pending_notify_kind:
            self._notify_source_id = GLib.timeout_add(40, self._flush_broadcast_change)

    def _flush_broadcast_change(self) -> bool:
        self._notify_source_id = None
        kind = self._pending_notify_kind
        self._pending_notify_kind = ""
        emit_state = kind in ("state", "both")
        emit_mon = kind in ("monitors", "both")
        with self._event_cond:
            if emit_state:
                self._state_seq += 1
            if emit_mon:
                self._monitors_seq += 1
            seq = self._state_seq
            self._event_cond.notify_all()
        try:
            if emit_state:
                self.StateChanged(dbus.UInt64(seq))
            if emit_mon:
                self.MonitorsChanged()
        except Exception:
            pass
        return False

    def _schedule_save_state(self) -> None:
        """Coalesce rapid slider updates into a single disk write after 500 ms of inactivity."""
        self._broadcast_change(state=True)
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
                "kbd_target": self.kbd_target,
                "kbd_power": self.kbd_power,
                "sync_keyboard": self.sync_keyboard,
                "kbd_hue": round(self.kbd_hue, 2),
                "kbd_saturation": round(self.kbd_saturation, 3),
                "kbd_brightness": round(self.kbd_brightness, 3),
                "kbd_effect": self.kbd_effect,
                "kbd_speed": round(self.kbd_speed, 3),
                "auto_off_on_lock": self.auto_off_on_lock,
                "scroll_reverse": self.scroll_reverse,
                "scroll_target": self.scroll_target,
                "ambient_fps": self.ambient_fps,
                "resume_delay_ms": self.resume_delay_ms,
                "schedule": self.schedule,
                "scenes": self.scenes,
                "accessory_overrides": self._accessories.export_overrides(),
                "auto_profiles": self._auto_profiles.config,
                "oled_care": self._oled_care.config,
                "ha_bridge": self._ha_bridge.config,
                "pc_rgb": self._pc_rgb.config,
                "xr_wear": self._xr_wear.config,
            }
            tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            os.replace(tmp_path, STATE_FILE)
        except Exception:
            pass
        self._sync_telemetry_and_ha()
        return False

    # ------------------------------------------------------------------
    # Suspend / Resume recovery via systemd-logind PrepareForSleep
    # ------------------------------------------------------------------

    def _subscribe_sleep_signals(self) -> None:
        """Listen for systemd-logind PrepareForSleep so USB lighting recovers cleanly on wake."""
        try:
            sys_bus = dbus.SystemBus()
            sys_bus.add_signal_receiver(
                self._on_prepare_for_sleep,
                signal_name="PrepareForSleep",
                dbus_interface="org.freedesktop.login1.Manager",
                bus_name="org.freedesktop.login1",
            )
        except Exception:
            pass

    def _subscribe_lock_signals(self, session_bus: dbus.SessionBus) -> None:
        """Listen for screen lock / unlock across KDE, GNOME, and logind."""
        for iface in ("org.freedesktop.ScreenSaver", "org.gnome.ScreenSaver"):
            try:
                session_bus.add_signal_receiver(
                    self._on_screen_lock_changed,
                    signal_name="ActiveChanged",
                    dbus_interface=iface,
                )
            except Exception:
                pass
        try:
            sys_bus = dbus.SystemBus()
            sys_bus.add_signal_receiver(
                lambda: self._on_screen_lock_changed(True),
                signal_name="Lock",
                dbus_interface="org.freedesktop.login1.Session",
                bus_name="org.freedesktop.login1",
            )
            sys_bus.add_signal_receiver(
                lambda: self._on_screen_lock_changed(False),
                signal_name="Unlock",
                dbus_interface="org.freedesktop.login1.Session",
                bus_name="org.freedesktop.login1",
            )
        except Exception:
            pass

    def _on_screen_lock_changed(self, locked: bool) -> None:
        is_locked = bool(locked)
        if is_locked == self._screen_locked:
            return
        self._screen_locked = is_locked
        if self._oled_care.config.get("tv_power_sync", False):
            oled_care.sync_configured_tvs_power(not is_locked, full_standby=False)
        if not self.auto_off_on_lock:
            return

        if is_locked:
            self._stop_fade_timer()
            if self.ambient:
                self._ambient_sampler.stop()
            self._mode_active = False
            self._send_lg_cmd(lg_rgb.CONTROL_COMMANDS["off"])
            try:
                self._kbd_dev.open()
                self._kbd_dev.set_off()
                self._kbd_solid_active = False
            except Exception:
                pass
            self._accessories.suspend_all()
            self._pc_rgb.sync_rgb(False, 0, 0, 0)
        else:
            # Unlock: restore all lights cleanly
            if self.power:
                self._send_lg_cmd(lg_rgb.CONTROL_COMMANDS["on"])
                if self.ambient:
                    self._ambient_sampler.start()
                elif self.fading:
                    self._start_fade_timer()
                else:
                    self._apply_display_hsv(force=True)
            if self.kbd_power:
                self._kbd_solid_active = False
                self._apply_keyboard_state(force=True)
            rgb = self._hsv_to_rgb_tuple(self.hue, self.saturation, self.brightness)
            self._accessories.restore_all(self.power, rgb)
            self._pc_rgb.sync_rgb(self.power, *rgb)

    def _on_ambient_state(self, active: bool, error: str) -> bool:
        self.ambient = bool(active)
        self.ambient_error = str(error or "")
        return False

    def _on_ambient_color(self, hue_deg: float, sat_lin: float, _val: float) -> bool:
        if not self.ambient or self._screen_locked:
            return False
        self.hue = float(hue_deg) % 360.0
        self.saturation = max(0.0, min(1.0, float(sat_lin)))
        if self.power:
            self._apply_display_hsv(force=False)
        else:
            rgb = self._hsv_to_rgb_tuple(self.hue, self.saturation, self.brightness)
            self.hex_color = f"{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"
            self._accessories.sync_all_rgb(False, *rgb)
            self._pc_rgb.sync_rgb(False, *rgb)
        if self.sync_keyboard and self.kbd_power:
            self._apply_keyboard_state(force=False)
        return False

    def _subscribe_display_signals(self, session_bus: dbus.SessionBus) -> None:
        """
        Listen for KDE ScreenBrightness hot-plug/brightness signals so external DP-MST
        monitors (e.g., Gigabyte M27QA) appear immediately without manual intervention,
        and watch UPower LidIsClosed for internal laptop keyboard gating.
        """
        for sig in ("DisplayAdded", "DisplayRemoved"):
            try:
                session_bus.add_signal_receiver(
                    lambda *_args: self._trigger_monitors_refresh(),
                    signal_name=sig,
                    dbus_interface="org.kde.ScreenBrightness",
                    bus_name="org.kde.ScreenBrightness",
                )
            except Exception:
                pass
        try:
            session_bus.add_signal_receiver(
                self._on_kde_brightness_changed,
                signal_name="BrightnessChanged",
                dbus_interface="org.kde.ScreenBrightness",
                bus_name="org.kde.ScreenBrightness",
            )
        except Exception:
            pass
        try:
            sys_bus = dbus.SystemBus()
            sys_bus.add_signal_receiver(
                self._on_upower_props_changed,
                signal_name="PropertiesChanged",
                dbus_interface="org.freedesktop.DBus.Properties",
                bus_name="org.freedesktop.UPower",
                path="/org/freedesktop/UPower",
            )
        except Exception:
            pass

    def _on_kde_brightness_changed(self, display_name: str, _val: int, _src: str = "", _ctx: str = "") -> None:
        # Refresh if KDE reports a new display or an external brightness change (not our own echo).
        dname = str(display_name)
        now = time.monotonic()
        with self._monitors_lock:
            matched = next(
                (m for m in self._monitors_cache if m.get("kde_name") == dname or m.get("id") == f"kde:{dname}"),
                None,
            )
            recently_written = bool(matched and (now - self._last_mon_write_ts.get(str(matched.get("id", "")), 0.0)) < 1.5)
        if matched is None:
            self._trigger_monitors_refresh(invalidate=True)
        elif not recently_written:
            self._trigger_monitors_refresh(invalidate=False)

    def _on_upower_props_changed(self, _iface: str, changed: dict, _invalidated: list) -> None:
        if "LidIsClosed" in changed:
            lid_open = not bool(changed["LidIsClosed"])
            if lid_open and self.kbd_target in ("internal", "both") and self.kbd_power:
                self._apply_keyboard_state(force=True)

    def _schedule_tick_once(self) -> bool:
        self._schedule_tick()
        return False

    def _accessory_fade_tick(self) -> bool:
        now = time.monotonic()
        dt = min(0.25, max(0.01, now - self._acc_fade_last))
        self._acc_fade_last = now
        if not self._screen_locked:
            self._accessories.tick_independent_fades(dt, self._hsv_to_rgb_tuple)
        return True

    def _schedule_tick(self) -> bool:
        if not self.schedule.get("enabled", False) or self._screen_locked:
            return True
        try:
            ev = schedule_solar.evaluate_schedule(self.schedule)
        except Exception:
            return True
        phase = ev["phase"]
        target_bri = int(ev["target_brightness"])

        # Clear manual override automatically when crossing into a new phase (e.g., day -> sunset)
        if phase != self._schedule_last_phase:
            self._schedule_last_phase = phase
            self._schedule_manual_override = False

        if self._schedule_manual_override:
            return True

        if self._schedule_last_bri != target_bri:
            self._schedule_last_bri = target_bri

            def apply_sched() -> None:
                with self._monitors_lock:
                    mons = list(self._monitors_cache)
                if not mons:
                    mons = monitor_control.get_all_monitors_state(include_internal=False, brightness_only=True)
                    with self._monitors_lock:
                        self._monitors_cache = mons
                for m in mons:
                    mid = m.get("id")
                    if not mid:
                        continue
                    monitor_control.set_monitor_property(mid, "brightness", target_bri)
                    with self._monitors_lock:
                        for cm in self._monitors_cache:
                            if cm.get("id") == mid:
                                cm["brightness"] = target_bri

            threading.Thread(target=apply_sched, daemon=True).start()

            if self.schedule.get("warm_rgb_at_night") and phase in ("sunset", "night") and self.power and not self.fading and not self.ambient:
                self.hue = 24.0
                self.saturation = 0.85
                self._apply_display_hsv(force=False)
                if self.sync_keyboard and self.kbd_power:
                    self._apply_keyboard_state(force=False)
        return True

    def _on_prepare_for_sleep(self, sleeping: bool) -> None:
        if self._oled_care.config.get("tv_power_sync", False):
            oled_care.sync_configured_tvs_power(not bool(sleeping), full_standby=True)
        if bool(sleeping):
            # Entering sleep: pause fade/ambient timers and release HID fds before USB bus suspend.
            self._stop_fade_timer()
            if self.ambient:
                self._ambient_sampler.stop()
            self._lg_dev.close()
            self._kbd_dev.close()
            monitor_control.invalidate_monitor_cache()
            self._mode_active = False
            self._kbd_solid_active = False
        else:
            # Resumed from sleep: wait briefly for Thunderbolt/USB hubs to re-enumerate, then recover.
            if self._resume_source_id is not None:
                GLib.source_remove(self._resume_source_id)
            self._resume_source_id = GLib.timeout_add(self.resume_delay_ms, self._recover_after_resume)

    def _recover_after_resume(self) -> bool:
        self._resume_source_id = None
        self._lg_dev.close()
        self._kbd_dev.close()
        self._mode_active = False
        self._kbd_solid_active = False

        # Re-apply Display RGB
        if self.power:
            self._send_lg_cmd(lg_rgb.CONTROL_COMMANDS["on"])
            if self.ambient:
                self._ambient_sampler.start()
            elif self.fading:
                self._start_fade_timer()
            else:
                self._apply_display_hsv(force=True)
        else:
            self._send_lg_cmd(lg_rgb.CONTROL_COMMANDS["off"])

        # Re-initialize QMK keyboard backlight: cycle OFF -> target mode to wake STM32 LED driver
        # if s2idle USB port reset left RGB_DISABLE_WHEN_USB_SUSPENDED latched.
        if self.kbd_power:
            try:
                self._kbd_dev.open()
                self._kbd_dev.set_off()
                time.sleep(0.05)
            except Exception:
                pass
        self._apply_keyboard_state(force=True)
        self._trigger_monitors_refresh()
        return False

    # ------------------------------------------------------------------
    # Hardware RGB helpers (Display RGB & Independent QMK Keyboard)
    # ------------------------------------------------------------------

    def _apply_all_initial(self) -> None:
        if self.power:
            if self.fading:
                self._start_fade_timer()
            else:
                self._apply_display_hsv(force=True)
        else:
            self._send_lg_cmd(lg_rgb.CONTROL_COMMANDS["off"])

        if not self.fading or not self.sync_keyboard:
            self._apply_keyboard_state(force=True)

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

    def _apply_display_hsv(self, force: bool = False) -> None:
        rgb = self._hsv_to_rgb_tuple(self.hue, self.saturation, self.brightness)
        self.hex_color = f"{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"
        if not self.power:
            return
        now = time.monotonic()

        if force or not self._mode_active or (now - self._last_tx_time) > 2.0:
            if self._send_lg_cmd(lg_rgb.CONTROL_COMMANDS[f"color{self.slot}"]):
                self._mode_active = True
                self._last_rgb_tuple = None

        if self._mode_active and (force or rgb != self._last_rgb_tuple):
            if self._send_lg_rgb(*rgb):
                self._last_tx_time = now
                self._last_rgb_tuple = rgb
        self._accessories.sync_all_rgb(self.power, *rgb)
        self._pc_rgb.sync_rgb(self.power, *rgb)

    def _apply_keyboard_state(self, force: bool = False) -> None:
        """Apply current independent or synced lighting state to external QMK and/or internal laptop keyboard."""
        eff_hue = self.hue if self.sync_keyboard else self.kbd_hue
        eff_sat = self.saturation if self.sync_keyboard else self.kbd_saturation
        rgb = self._hsv_to_rgb_tuple(eff_hue, eff_sat, self.kbd_brightness)
        self.kbd_hex_color = f"{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"
        errors: list[str] = []

        # 1. External QMK / VIA / Vial / SignalRGB keyboard
        if self.kbd_target in ("external", "both"):
            try:
                self._kbd_dev.open()
                if not self.kbd_power:
                    self._kbd_dev.set_off()
                    self._kbd_solid_active = False
                elif self.sync_keyboard or self.kbd_effect == 1:
                    self._kbd_dev.set_hsv(
                        eff_hue,
                        lg_rgb.log_saturation(eff_sat),
                        self.kbd_brightness,
                        ensure_solid=(force or not self._kbd_solid_active),
                    )
                    self._kbd_solid_active = True
                else:
                    self._kbd_solid_active = False
                    self._kbd_dev.set_effect(self.kbd_effect, speed_0_1=self.kbd_speed)
                    self._kbd_dev.set_hsv(
                        eff_hue,
                        lg_rgb.log_saturation(eff_sat),
                        self.kbd_brightness,
                        ensure_solid=False,
                    )
            except PermissionError as e:
                errors.append(f"Keyboard permission denied ({e.filename}). Install udev/70-monitor-rgb.rules.")
                self._kbd_solid_active = False
            except FileNotFoundError:
                self._kbd_solid_active = False
            except Exception as e:
                errors.append(f"Keyboard: {e}")
                self._kbd_solid_active = False

        # 2. Internal laptop keyboard backlight (strictly gated on lid being open)
        if self.kbd_target in ("internal", "both"):
            if laptop_kbd.is_lid_open():
                target_ratio = self.kbd_brightness if self.kbd_power else 0.0
                ok, err = self._laptop_kbd.set_brightness(target_ratio, require_lid_open=True)
                if not ok and err and "Lid" not in err and "No internal" not in err:
                    errors.append(err)

        self.kbd_error = " | ".join(errors)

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
        if not self.fading or (not self.power and not (self.sync_keyboard and self.kbd_power)):
            self._fade_source_id = None
            return False
        elapsed = time.monotonic() - self._fade_start
        self.hue = ((elapsed % self.period) / self.period) * 360.0
        rgb = self._hsv_to_rgb_tuple(self.hue, self.saturation, self.brightness)
        if rgb != self._last_rgb_tuple or not self._mode_active:
            self.hex_color = f"{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"
            if self.power:
                if not self._mode_active:
                    if self._send_lg_cmd(lg_rgb.CONTROL_COMMANDS[f"color{self.slot}"]):
                        self._mode_active = True
                if self._mode_active:
                    if self._send_lg_rgb(*rgb):
                        self._last_tx_time = time.monotonic()
                        self._last_rgb_tuple = rgb
            if self.sync_keyboard and self.kbd_power:
                self._apply_keyboard_state(force=False)
            self._accessories.sync_all_rgb(self.power, *rgb)
        self._pc_rgb.sync_rgb(self.power, *rgb)
        return True

    def _combined_error(self) -> str:
        parts = [e for e in (self.last_error, self.kbd_error, self.ambient_error) if e]
        return " | ".join(parts)

    # ------------------------------------------------------------------
    # D-Bus Methods: Independent Display RGB Controls
    # ------------------------------------------------------------------

    @dbus.service.method(IFACE_NAME, in_signature="b", out_signature="s")
    def SetPower(self, enabled: bool) -> str:
        """Toggle Display RGB (LG Hexagon) power independently of keyboard lighting."""
        self.power = bool(enabled)
        self.active_scene = ""
        if not self.power:
            if not (self.sync_keyboard and self.kbd_power):
                self._stop_fade_timer()
                if self.ambient:
                    self.ambient = False
                    self._ambient_sampler.stop()
            self._mode_active = False
            self._send_lg_cmd(lg_rgb.CONTROL_COMMANDS["off"])
            rgb = self._hsv_to_rgb_tuple(self.hue, self.saturation, self.brightness)
            self._accessories.sync_all_rgb(False, *rgb)
            self._pc_rgb.sync_rgb(False, *rgb)
        else:
            self._send_lg_cmd(lg_rgb.CONTROL_COMMANDS["on"])
            self._mode_active = False
            if self.fading:
                self._start_fade_timer()
            else:
                self._apply_display_hsv(force=True)
        self._schedule_save_state()
        return self._combined_error()

    @dbus.service.method(IFACE_NAME, in_signature="ddd", out_signature="s")
    def SetHSV(self, hue: float, saturation: float, brightness: float) -> str:
        self.hue = float(hue) % 360.0
        self.saturation = max(0.0, min(1.0, float(saturation)))
        self.brightness = max(0.0, min(1.0, float(brightness)))
        self.fading = False
        self.active_scene = ""
        self._stop_fade_timer()
        if self.ambient:
            self.ambient = False
            self._ambient_sampler.stop()
        if not self.power:
            self.power = True
            self._mode_active = False
        self._apply_display_hsv()
        if self.sync_keyboard and self.kbd_power:
            self._apply_keyboard_state(force=False)
        self._schedule_save_state()
        return self._combined_error()

    @dbus.service.method(IFACE_NAME, in_signature="bdd", out_signature="s")
    def SetFade(self, enabled: bool, period: float, brightness: float) -> str:
        self.fading = bool(enabled)
        self.period = max(1.0, float(period))
        self.brightness = max(0.0, min(1.0, float(brightness)))
        self.active_scene = ""
        if self.fading:
            if self.ambient:
                self.ambient = False
                self._ambient_sampler.stop()
            if not self.power and not (self.sync_keyboard and self.kbd_power):
                self.power = True
            self._start_fade_timer()
        else:
            self._stop_fade_timer()
            if self.power:
                self._apply_display_hsv(force=True)
            if self.sync_keyboard and self.kbd_power:
                self._apply_keyboard_state(force=False)
        self._schedule_save_state()
        return self._combined_error()

    @dbus.service.method(IFACE_NAME, in_signature="b", out_signature="s")
    def SetAmbient(self, enabled: bool) -> str:
        """Toggle Wayland PipeWire Ambient Mode (single-zone screen color tracking)."""
        want = bool(enabled)
        self.active_scene = ""
        if want:
            self.fading = False
            self._stop_fade_timer()
            if not self.power and not (self.sync_keyboard and self.kbd_power):
                self.power = True
            ok, err = self._ambient_sampler.start()
            self.ambient = ok
            self.ambient_error = err
        else:
            self.ambient = False
            self.ambient_error = ""
            self._ambient_sampler.stop()
            if self.power:
                self._apply_display_hsv(force=True)
        self._schedule_save_state()
        return self._combined_error()

    @dbus.service.method(IFACE_NAME, in_signature="b", out_signature="s")
    def SetAutoOffOnLock(self, enabled: bool) -> str:
        """Enable or disable automatic LED shutoff on screen lock and restore on unlock."""
        self.auto_off_on_lock = bool(enabled)
        self._schedule_save_state()
        return ""

    # ------------------------------------------------------------------
    # D-Bus Methods: Independent QMK Keyboard / Accessory Controls
    # ------------------------------------------------------------------

    @dbus.service.method(IFACE_NAME, in_signature="b", out_signature="s")
    def SetKeyboardPower(self, enabled: bool) -> str:
        """Toggle keyboard backlight on/off independently of display RGB."""
        self.kbd_power = bool(enabled)
        self._kbd_solid_active = False
        self._apply_keyboard_state(force=True)
        if self.kbd_power and self.sync_keyboard and self.fading and self._fade_source_id is None:
            self._start_fade_timer()
        self._schedule_save_state()
        return self._combined_error()

    @dbus.service.method(IFACE_NAME, in_signature="b", out_signature="s")
    def SetKeyboardSync(self, enabled: bool) -> str:
        """Toggle color sync with display RGB (power and brightness remain independent)."""
        self.sync_keyboard = bool(enabled)
        self._kbd_solid_active = False
        self._apply_keyboard_state(force=True)
        if self.sync_keyboard and self.kbd_power and self.fading and self._fade_source_id is None:
            self._start_fade_timer()
        self._schedule_save_state()
        return self._combined_error()

    @dbus.service.method(IFACE_NAME, in_signature="ddd", out_signature="s")
    def SetKeyboardHSV(self, hue: float, saturation: float, brightness: float) -> str:
        """Set independent keyboard HSV color (disables sync_keyboard)."""
        self.kbd_hue = float(hue) % 360.0
        self.kbd_saturation = max(0.0, min(1.0, float(saturation)))
        self.kbd_brightness = max(0.0, min(1.0, float(brightness)))
        self.sync_keyboard = False
        self.kbd_power = True
        self._apply_keyboard_state(force=False)
        self._schedule_save_state()
        return self._combined_error()

    @dbus.service.method(IFACE_NAME, in_signature="d", out_signature="s")
    def SetKeyboardBrightness(self, brightness: float) -> str:
        self.kbd_brightness = max(0.0, min(1.0, float(brightness)))
        if self.kbd_power:
            self._apply_keyboard_state(force=False)
        self._schedule_save_state()
        return self._combined_error()

    @dbus.service.method(IFACE_NAME, in_signature="id", out_signature="s")
    def SetKeyboardEffect(self, effect_id: int, speed: float) -> str:
        self.kbd_effect = int(effect_id)
        self.kbd_speed = max(0.0, min(1.0, float(speed)))
        self.sync_keyboard = False
        self.kbd_power = self.kbd_effect != 0
        self._kbd_solid_active = False
        self._apply_keyboard_state(force=True)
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
        if len(kbds) == 1:
            kbd_name = kbds[0]["name"]
        elif len(kbds) == 2:
            kbd_name = f"{kbds[0]['name']} + {kbds[1]['name']}"
        elif len(kbds) > 2:
            kbd_name = f"{kbds[0]['name']} (+{len(kbds) - 1} more)"
        else:
            kbd_name = ""
        kbd_proto = self._kbd_dev.protocol if self._kbd_dev.protocol else ""

        return json.dumps(
            {
                "power": self.power,
                "hue": round(self.hue, 1),
                "saturation": round(self.saturation, 3),
                "brightness": round(self.brightness, 3),
                "fading": self.fading,
                "period": round(self.period, 1),
                "ambient": self.ambient,
                "ambient_available": self._ambient_sampler.available,
                "auto_off_on_lock": self.auto_off_on_lock,
                "active_scene": self.active_scene,
                "scenes": [
                    {"id": sid, "label": str(sc.get("label") or sid.title())}
                    for sid, sc in self.scenes.items()
                ],
                "accessories": self._accessories.list_accessories(),
                "kbd_target": self.kbd_target,
                "internal_kbd_present": self._laptop_kbd.is_available(),
                "lid_open": laptop_kbd.is_lid_open(),
                "schedule_enabled": bool(self.schedule.get("enabled", False)),
                "schedule_summary": schedule_solar.evaluate_schedule(self.schedule)["summary"] if self.schedule.get("enabled", False) else "",
                "kbd_power": self.kbd_power,
                "sync_keyboard": self.sync_keyboard,
                "kbd_present": kbd_present,
                "kbd_name": kbd_name,
                "kbd_protocol": kbd_proto,
                "kbd_hue": round(self.kbd_hue, 1),
                "kbd_saturation": round(self.kbd_saturation, 3),
                "kbd_brightness": round(self.kbd_brightness, 3),
                "kbd_effect": self.kbd_effect,
                "kbd_speed": round(self.kbd_speed, 3),
                "kbd_hex": self.kbd_hex_color,
                "hex": self.hex_color,
                "has_lg_rgb": bool(lg_path),
                "device": lg_path,
                "error": self._combined_error(),
            }
        )

    # ------------------------------------------------------------------
    # D-Bus Methods: Unified Display Brightness & RayNeo XR Controls
    # ------------------------------------------------------------------

    def _trigger_monitors_refresh(self, invalidate: bool = False) -> None:
        if invalidate:
            monitor_control.invalidate_monitor_cache()
        with self._monitors_lock:
            if self._monitors_refreshing:
                return
            self._monitors_refreshing = True

        def worker() -> None:
            try:
                fresh = monitor_control.get_all_monitors_state(include_internal=False, brightness_only=True, force_refresh=invalidate)
                now = time.monotonic()
                with self._monitors_lock:
                    prev_by_id = {str(m.get("id", "")): m for m in self._monitors_cache}
                    for m in fresh:
                        mid = str(m.get("id", ""))
                        if mid in self._pending_bri_targets:
                            m["brightness"] = self._pending_bri_targets[mid]
                        elif (now - self._last_mon_write_ts.get(mid, 0.0)) < 1.8 and mid in prev_by_id:
                            if int(prev_by_id[mid].get("brightness", -1)) >= 0:
                                m["brightness"] = prev_by_id[mid]["brightness"]
                            if "power" in prev_by_id[mid]:
                                m["power"] = prev_by_id[mid]["power"]
                    self._inject_xr_wear_fields(fresh)
                    self._monitors_cache = fresh
                GLib.idle_add(self._emit_monitors_changed_idle)
            finally:
                with self._monitors_lock:
                    self._monitors_refreshing = False

        threading.Thread(target=worker, daemon=True).start()

    @dbus.service.method(IFACE_NAME, in_signature="b", out_signature="s")
    def GetAllMonitorsJson(self, force_refresh: bool) -> str:
        with self._monitors_lock:
            empty = len(self._monitors_cache) == 0
        if empty:
            fresh = monitor_control.get_all_monitors_state(include_internal=False, brightness_only=True)
            with self._monitors_lock:
                self._inject_xr_wear_fields(fresh)
                self._monitors_cache = fresh
        elif force_refresh:
            self._trigger_monitors_refresh()

        with self._monitors_lock:
            self._inject_xr_wear_fields(self._monitors_cache)
            return json.dumps(self._monitors_cache)

    @dbus.service.method(IFACE_NAME, in_signature="ssi", out_signature="s")
    def SetMonitorProperty(self, monitor_id: str, prop: str, val: int) -> str:
        mid = str(monitor_id)
        pname = str(prop)
        ival = int(val)
        now = time.monotonic()

        with self._monitors_lock:
            self._last_mon_write_ts[mid] = now
            for m in self._monitors_cache:
                if m.get("id") == mid:
                    if pname == "brightness":
                        m["brightness"] = max(0, min(100, ival))
                    elif pname == "power":
                        m["power"] = bool(ival)
                    elif pname == "sbs":
                        m["sbs_enabled"] = bool(ival)
                        if bool(ival):
                            m["refresh_hz"] = 60
                    elif pname == "refresh_hz":
                        if not m.get("sbs_enabled"):
                            m["refresh_hz"] = ival
                    elif pname == "wear_sensor":
                        m["wear_sensor_enabled"] = bool(ival)
                    elif pname == "xr_smart_remove":
                        m["xr_smart_remove"] = bool(ival)
                    elif pname == "volume":
                        m["volume"] = ival
                    elif pname == "audio_mode":
                        m["xr_audio_mode"] = ival

        if pname == "xr_smart_remove":
            cfg = dict(self._xr_wear.config)
            cfg["enabled"] = bool(ival)
            self._xr_wear.configure(cfg, dispatch_main=GLib.idle_add)
            self._schedule_save_state()
            self._broadcast_change(monitors=True)
            return ""

        if pname == "brightness":
            clamped = max(0, min(100, ival))
            self._schedule_manual_override = True
            with self._monitors_lock:
                self._pending_bri_targets[mid] = clamped
            self._bri_flush_event.set()
            return ""

        # Non-blocking async dispatch for power, SBS, refresh_hz, wear_sensor, etc.
        # Prevents slow DDC/network/KScreen calls from freezing the GLib main loop.
        def _run_async() -> None:
            monitor_control.set_monitor_property(mid, pname, ival)
            if pname in ("sbs", "refresh_hz"):
                time.sleep(0.5)
                self._trigger_monitors_refresh()
            GLib.idle_add(self._emit_monitors_changed_idle)

        threading.Thread(target=_run_async, daemon=True).start()
        return ""

    def _bri_flush_loop(self) -> None:
        """Coalesces rapid slider and trackpad/wheel brightness updates into latest-value parallel writes."""
        while True:
            self._bri_flush_event.wait()
            time.sleep(0.025)
            self._bri_flush_event.clear()
            with self._monitors_lock:
                targets = dict(self._pending_bri_targets)
                self._pending_bri_targets.clear()
                backends = {str(m.get("id", "")): str(m.get("backend", "")) for m in self._monitors_cache}
            if not targets:
                continue
            local_workers: list[threading.Thread] = []
            for mid, val in targets.items():
                is_net_tv = backends.get(mid) == "smart_tv" or mid.startswith("tv_") or mid.startswith("tv:")
                t = threading.Thread(
                    target=monitor_control.set_monitor_property,
                    args=(mid, "brightness", val),
                    daemon=True,
                )
                t.start()
                if not is_net_tv:
                    local_workers.append(t)
            for t in local_workers:
                t.join(timeout=1.2)
            GLib.idle_add(self._emit_monitors_changed_idle)

    def _emit_monitors_changed_idle(self) -> bool:
        self._broadcast_change(monitors=True)
        self._sync_telemetry_and_ha()
        return False

    def _show_brightness_osd(self, avg_pct: int, summary_text: str) -> None:
        """Trigger native desktop Brightness OSD asynchronously without blocking scroll input."""
        pct = max(0, min(100, int(avg_pct)))

        def fallback_osd(*_args: object) -> None:
            def run_fallback() -> None:
                try:
                    if shutil.which("swayosd-client"):
                        subprocess.Popen(
                            [
                                "swayosd-client",
                                "--custom-icon",
                                "display-brightness-symbolic",
                                "--custom-progress",
                                f"{pct / 100.0:.2f}",
                            ],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                        )
                    elif shutil.which("notify-send"):
                        subprocess.Popen(
                            [
                                "notify-send",
                                "-u",
                                "low",
                                "-t",
                                "1100",
                                "-i",
                                "display-brightness-symbolic",
                                "-h",
                                f"int:value:{pct}",
                                "-h",
                                "string:x-canonical-private-synchronous:luxpane-brightness",
                                "Display Brightness",
                                summary_text,
                            ],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                        )
                except Exception:
                    pass

            threading.Thread(target=run_fallback, daemon=True).start()

        try:
            osd_obj = self._session_bus.get_object("org.kde.plasmashell", "/org/kde/osdService")
            osd_iface = dbus.Interface(osd_obj, "org.kde.osdService")
            osd_iface.brightnessChanged(
                dbus.Int32(pct),
                reply_handler=lambda *_: None,
                error_handler=fallback_osd,
            )
        except Exception:
            fallback_osd()

    def _match_monitor_for_screen_hint(self, screen_hint: str) -> str | None:
        """Match a widget's Screen hint ('model|connector|serial') to a monitor ID in cache."""
        tokens = [t.strip().lower() for t in str(screen_hint or "").split("|") if len(t.strip()) >= 2]
        if not tokens:
            return None
        for m in self._monitors_cache:
            if int(m.get("brightness", -1)) < 0:
                continue
            hay = " ".join(
                str(m.get(k, "") or "")
                for k in ("id", "name", "serial", "kde_name", "connector")
            ).lower()
            for tok in tokens:
                if tok in hay:
                    return str(m.get("id", ""))
        return None

    def _apply_all_monitors_brightness_locked(
        self,
        delta_pct: int | None,
        abs_pct: int | None,
        only_monitor_id: str | None = None,
    ) -> tuple[int, list[dict], str]:
        updated: list[dict] = []
        vals: list[int] = []
        parts: list[str] = []
        now = time.monotonic()
        for m in self._monitors_cache:
            cur = int(m.get("brightness", -1))
            if cur < 0:
                continue
            mid = str(m.get("id", ""))
            name = str(m.get("name", "Display"))
            # Skip offline/unreachable Smart TVs during tray scroll so they don't pollute OSD or stall writes
            if m.get("backend") == "smart_tv" and (m.get("reachable") is False or m.get("power") is False):
                continue
            if only_monitor_id and mid != only_monitor_id:
                updated.append({"id": mid, "name": name, "brightness": cur, "power": bool(m.get("power", True))})
                continue
            if abs_pct is not None:
                new_b = max(0, min(100, int(abs_pct)))
            else:
                new_b = max(0, min(100, cur + int(delta_pct or 0)))
            m["brightness"] = new_b
            if mid:
                self._pending_bri_targets[mid] = new_b
                self._last_mon_write_ts[mid] = now
            vals.append(new_b)
            parts.append(f"{name}: {new_b}%")
            updated.append({"id": mid, "name": name, "brightness": new_b, "power": bool(m.get("power", True))})
        avg_pct = int(round(sum(vals) / len(vals))) if vals else 0
        summary = " | ".join(parts) if parts else f"{avg_pct}%"
        return avg_pct, updated, summary

    @dbus.service.method(IFACE_NAME, in_signature="ibs", out_signature="s")
    def AdjustMonitorsBrightness(self, delta_pct: int, show_osd: bool, screen_hint: str) -> str:
        eff_delta = -int(delta_pct) if self.scroll_reverse else int(delta_pct)
        with self._monitors_lock:
            empty = len(self._monitors_cache) == 0
        if empty:
            fresh = monitor_control.get_all_monitors_state(include_internal=False, brightness_only=True)
            with self._monitors_lock:
                self._monitors_cache = fresh

        with self._monitors_lock:
            only_id = None
            if self.scroll_target == "widget_screen" and str(screen_hint or "").strip():
                only_id = self._match_monitor_for_screen_hint(str(screen_hint))
            avg_pct, updated, summary = self._apply_all_monitors_brightness_locked(eff_delta, None, only_monitor_id=only_id)
            has_targets = bool(self._pending_bri_targets)

        if has_targets:
            self._schedule_manual_override = True
            self._bri_flush_event.set()
            if bool(show_osd):
                self._show_brightness_osd(avg_pct, summary)
        return json.dumps({"average": avg_pct, "monitors": updated})

    @dbus.service.method(IFACE_NAME, in_signature="ib", out_signature="s")
    def AdjustAllMonitorsBrightness(self, delta_pct: int, show_osd: bool) -> str:
        return self.AdjustMonitorsBrightness(int(delta_pct), bool(show_osd), "")

    @dbus.service.method(IFACE_NAME, in_signature="ib", out_signature="s")
    def SetAllMonitorsBrightness(self, pct: int, show_osd: bool) -> str:
        with self._monitors_lock:
            empty = len(self._monitors_cache) == 0
        if empty:
            fresh = monitor_control.get_all_monitors_state(include_internal=False, brightness_only=True)
            with self._monitors_lock:
                self._monitors_cache = fresh

        with self._monitors_lock:
            avg_pct, updated, summary = self._apply_all_monitors_brightness_locked(None, int(pct))
            has_targets = bool(self._pending_bri_targets)

        if has_targets:
            self._schedule_manual_override = True
            self._bri_flush_event.set()
            if bool(show_osd):
                self._show_brightness_osd(avg_pct, summary)
        return json.dumps({"average": avg_pct, "monitors": updated})

    # ------------------------------------------------------------------
    # D-Bus Methods: Scene Presets
    # ------------------------------------------------------------------

    @dbus.service.method(IFACE_NAME, in_signature="", out_signature="s")
    def GetScenesJson(self) -> str:
        return json.dumps(self.scenes)

    @dbus.service.method(IFACE_NAME, in_signature="s", out_signature="s")
    def ApplyScene(self, scene_id: str) -> str:
        sid = str(scene_id).strip().lower()
        sc = self.scenes.get(sid)
        if not isinstance(sc, dict):
            return f"Unknown scene: {sid}"

        self.active_scene = sid
        self._stop_fade_timer()
        if self.ambient:
            self.ambient = False
            self._ambient_sampler.stop()

        self.power = bool(sc.get("power", True))
        self.hue = float(sc.get("hue", self.hue)) % 360.0
        self.saturation = max(0.0, min(1.0, float(sc.get("saturation", self.saturation))))
        self.brightness = max(0.0, min(1.0, float(sc.get("brightness", self.brightness))))
        self.fading = bool(sc.get("fading", False))

        self.kbd_power = bool(sc.get("kbd_power", self.kbd_power))
        self.sync_keyboard = bool(sc.get("sync_keyboard", self.sync_keyboard))
        if "kbd_hue" in sc:
            self.kbd_hue = float(sc["kbd_hue"]) % 360.0
        if "kbd_saturation" in sc:
            self.kbd_saturation = max(0.0, min(1.0, float(sc["kbd_saturation"])))
        if "kbd_brightness" in sc:
            self.kbd_brightness = max(0.0, min(1.0, float(sc["kbd_brightness"])))

        if self.power:
            self._send_lg_cmd(lg_rgb.CONTROL_COMMANDS["on"])
            self._mode_active = False
            if self.fading:
                self._start_fade_timer()
            else:
                self._apply_display_hsv(force=True)
        else:
            self._mode_active = False
            self._send_lg_cmd(lg_rgb.CONTROL_COMMANDS["off"])
            rgb = self._hsv_to_rgb_tuple(self.hue, self.saturation, self.brightness)
            self._accessories.sync_all_rgb(False, *rgb)
            self._pc_rgb.sync_rgb(False, *rgb)

        self._kbd_solid_active = False
        self._apply_keyboard_state(force=True)

        if bool(sc.get("ambient", False)):
            ok, err = self._ambient_sampler.start()
            self.ambient = ok
            self.ambient_error = err

        # Apply display brightness asynchronously so UI stays snappy
        disp_bri = sc.get("display_brightness")
        if disp_bri is not None:
            def apply_displays() -> None:
                with self._monitors_lock:
                    mons = list(self._monitors_cache)
                if not mons:
                    mons = monitor_control.get_all_monitors_state(include_internal=False, brightness_only=True)
                    with self._monitors_lock:
                        self._monitors_cache = mons
                for m in mons:
                    mid = m.get("id")
                    if not mid:
                        continue
                    target = disp_bri.get(mid) if isinstance(disp_bri, dict) else int(disp_bri)
                    if target is None:
                        continue
                    target = max(0, min(100, int(target)))
                    monitor_control.set_monitor_property(mid, "brightness", target)
                    with self._monitors_lock:
                        for cm in self._monitors_cache:
                            if cm.get("id") == mid:
                                cm["brightness"] = target

            threading.Thread(target=apply_displays, daemon=True).start()

        self._schedule_save_state()
        return self._combined_error()

    @dbus.service.method(IFACE_NAME, in_signature="ss", out_signature="s")
    def SaveScene(self, scene_id: str, label: str) -> str:
        sid = str(scene_id).strip().lower()
        if not sid:
            return "Scene id is required"
        with self._monitors_lock:
            disp_map = {
                m["id"]: int(m["brightness"])
                for m in self._monitors_cache
                if m.get("id") and int(m.get("brightness", -1)) >= 0
            }
        self.scenes[sid] = {
            "label": str(label).strip() or sid.title(),
            "power": self.power,
            "hue": round(self.hue, 1),
            "saturation": round(self.saturation, 3),
            "brightness": round(self.brightness, 3),
            "fading": self.fading,
            "ambient": self.ambient,
            "kbd_power": self.kbd_power,
            "sync_keyboard": self.sync_keyboard,
            "kbd_hue": round(self.kbd_hue, 1),
            "kbd_saturation": round(self.kbd_saturation, 3),
            "kbd_brightness": round(self.kbd_brightness, 3),
            "display_brightness": disp_map if disp_map else 60,
        }
        self.active_scene = sid
        self._schedule_save_state()
        return ""

    # ------------------------------------------------------------------
    # D-Bus Methods: Network Accessories (WLED & Home Assistant)
    # ------------------------------------------------------------------

    @dbus.service.method(IFACE_NAME, in_signature="", out_signature="s")
    def GetAccessoriesJson(self) -> str:
        return json.dumps(self._accessories.list_accessories())

    @dbus.service.method(IFACE_NAME, in_signature="", out_signature="s")
    def ReloadAccessories(self) -> str:
        return json.dumps(self._accessories.reload())

    @dbus.service.method(IFACE_NAME, in_signature="sb", out_signature="s")
    def SetAccessoryPower(self, acc_id: str, enabled: bool) -> str:
        ok = self._accessories.set_accessory_power(str(acc_id), bool(enabled))
        if ok:
            self._schedule_save_state()
        return "" if ok else f"Unknown accessory: {acc_id}"

    @dbus.service.method(IFACE_NAME, in_signature="sb", out_signature="s")
    def SetAccessorySync(self, acc_id: str, sync: bool) -> str:
        rgb = self._hsv_to_rgb_tuple(self.hue, self.saturation, self.brightness)
        ok = self._accessories.set_accessory_sync(str(acc_id), bool(sync), rgb, self.power)
        if ok:
            self._schedule_save_state()
        return "" if ok else f"Unknown accessory: {acc_id}"

    @dbus.service.method(IFACE_NAME, in_signature="sd", out_signature="s")
    def SetAccessoryBrightness(self, acc_id: str, brightness: float) -> str:
        ok = self._accessories.set_accessory_brightness(str(acc_id), float(brightness), self.power)
        if ok:
            self._schedule_save_state()
        return "" if ok else f"Unknown accessory: {acc_id}"

    @dbus.service.method(IFACE_NAME, in_signature="sddd", out_signature="s")
    def SetAccessoryHSV(self, acc_id: str, hue: float, saturation: float, brightness: float) -> str:
        rgb = self._hsv_to_rgb_tuple(float(hue), float(saturation), 1.0)
        ok = self._accessories.set_accessory_hsv(str(acc_id), float(hue), float(saturation), float(brightness), rgb)
        if ok:
            self._schedule_save_state()
        return "" if ok else f"Unknown accessory: {acc_id}"

    @dbus.service.method(IFACE_NAME, in_signature="sb", out_signature="s")
    def SetAccessoryFade(self, acc_id: str, enabled: bool) -> str:
        ok = self._accessories.set_accessory_fade(str(acc_id), bool(enabled))
        if ok:
            self._schedule_save_state()
        return "" if ok else f"Unknown accessory: {acc_id}"

    # ------------------------------------------------------------------
    # D-Bus Methods: Keyboard Target, Config GUI, LAN Discovery & TVs
    # ------------------------------------------------------------------

    @dbus.service.method(IFACE_NAME, in_signature="s", out_signature="s")
    def SetKeyboardTarget(self, target: str) -> str:
        t = str(target).strip().lower()
        if t not in ("external", "internal", "both"):
            return f"Invalid keyboard target: {t}"
        self.kbd_target = t
        self._apply_keyboard_state(force=True)
        self._schedule_save_state()
        return self._combined_error()

    @dbus.service.method(IFACE_NAME, in_signature="", out_signature="s")
    def GetConfigJson(self) -> str:
        ev = schedule_solar.evaluate_schedule(self.schedule)
        with self._monitors_lock:
            xr_devs = [dict(m) for m in self._monitors_cache if m.get("backend") == "xr_glasses"]
        return json.dumps(
            {
                "kbd_target": self.kbd_target,
                "internal_kbd_present": self._laptop_kbd.is_available(),
                "lid_open": laptop_kbd.is_lid_open(),
                "auto_off_on_lock": self.auto_off_on_lock,
                "scroll_reverse": self.scroll_reverse,
                "scroll_target": self.scroll_target,
                "ambient_fps": self.ambient_fps,
                "resume_delay_ms": self.resume_delay_ms,
                "schedule": self.schedule,
                "schedule_summary": ev["summary"],
                "accessories": accessories.load_raw_config(),
                "tvs": tv_control.load_tv_configs(),
                "auto_profiles": self._auto_profiles.config,
                "hdr_active": self._auto_profiles.hdr_active,
                "active_trigger": self._auto_profiles.active_trigger,
                "oled_care": self._oled_care.config,
                "ha_bridge": self._ha_bridge.config,
                "ha_bridge_connected": self._ha_bridge.connected,
                "ha_bridge_error": self._ha_bridge.last_error,
                "pc_rgb": self._pc_rgb.config,
                "pc_rgb_connected": self._pc_rgb.connected,
                "pc_rgb_devices": self._pc_rgb.list_devices(),
                "pc_rgb_error": self._pc_rgb.last_error,
                "xr_connected": bool(xr_devs),
                "xr_devices": xr_devs,
                "xr_wear": self._xr_wear.config,
                "xr_wear_worn": self._xr_wear.is_worn,
                "xr_wear_last_action": self._xr_wear.last_action_summary,
            }
        )

    @dbus.service.method(IFACE_NAME, in_signature="s", out_signature="s")
    def SaveConfigJson(self, config_json: str) -> str:
        try:
            cfg = json.loads(str(config_json))
            if not isinstance(cfg, dict):
                return "Config payload must be a JSON object"

            if "kbd_target" in cfg and str(cfg["kbd_target"]) in ("external", "internal", "both"):
                self.kbd_target = str(cfg["kbd_target"])
            if "auto_off_on_lock" in cfg:
                self.auto_off_on_lock = bool(cfg["auto_off_on_lock"])
            if "scroll_reverse" in cfg:
                self.scroll_reverse = bool(cfg["scroll_reverse"])
            if "scroll_target" in cfg and str(cfg["scroll_target"]) in ("all", "widget_screen"):
                self.scroll_target = str(cfg["scroll_target"])
            if "ambient_fps" in cfg:
                self.ambient_fps = max(4, min(30, int(cfg["ambient_fps"])))
                self._ambient_sampler._fps = self.ambient_fps
            if "resume_delay_ms" in cfg:
                self.resume_delay_ms = max(300, min(10000, int(cfg["resume_delay_ms"])))

            if isinstance(cfg.get("schedule"), dict):
                merged = dict(schedule_solar.DEFAULT_SCHEDULE)
                merged.update(cfg["schedule"])
                self.schedule = merged
                self._schedule_last_bri = None
                self._schedule_manual_override = False

            if isinstance(cfg.get("accessories"), list):
                accessories.save_raw_config(cfg["accessories"])
                self._accessories.reload()

            if isinstance(cfg.get("tvs"), list):
                tv_control.save_tv_configs(cfg["tvs"])
                self._trigger_monitors_refresh(invalidate=True)

            if isinstance(cfg.get("auto_profiles"), dict):
                self._auto_profiles.configure(cfg["auto_profiles"], self._session_bus)

            if isinstance(cfg.get("oled_care"), dict):
                self._oled_care.configure(cfg["oled_care"], dispatch_main=GLib.idle_add)

            if isinstance(cfg.get("ha_bridge"), dict):
                self._ha_bridge.configure(cfg["ha_bridge"])

            if isinstance(cfg.get("pc_rgb"), dict):
                self._pc_rgb.configure(cfg["pc_rgb"])
                rgb = self._hsv_to_rgb_tuple(self.hue, self.saturation, self.brightness)
                self._pc_rgb.sync_rgb(self.power, *rgb)

            if isinstance(cfg.get("xr_wear"), dict):
                merged_xr = dict(self._xr_wear.config)
                merged_xr.update(cfg["xr_wear"])
                self._xr_wear.configure(merged_xr, dispatch_main=GLib.idle_add)
                with self._monitors_lock:
                    self._inject_xr_wear_fields(self._monitors_cache)
                self._broadcast_change(monitors=True)

            self._apply_keyboard_state(force=True)
            self._schedule_save_state()
            if self.schedule.get("enabled", False):
                self._schedule_tick()
            return ""
        except Exception as exc:
            return str(exc)

    @dbus.service.method(IFACE_NAME, in_signature="ssb", out_signature="")
    def NotifyActiveWindow(self, app_class: str, title: str, is_fullscreen: bool) -> None:
        self._auto_profiles.update_window(str(app_class), str(title), bool(is_fullscreen))

    @dbus.service.method(IFACE_NAME, in_signature="b", out_signature="")
    def NotifyXRWearState(self, worn: bool) -> None:
        """Accept wear state updates pushed by standalone rayneo_companion.py."""
        self._xr_wear.handle_external_wear_state(bool(worn))

    @dbus.service.method(IFACE_NAME, in_signature="s", out_signature="")
    def ReportFullscreenWindows(self, windows_json: str) -> None:
        """Callback invoked by one-shot KWin 6 script with current fullscreen window list."""
        try:
            parsed = json.loads(str(windows_json))
            if isinstance(parsed, list):
                self._fs_query_result = parsed
        except Exception:
            self._fs_query_result = []
        self._fs_query_event.set()

    @dbus.service.method(IFACE_NAME, in_signature="", out_signature="s")
    def GetFullscreenWindowsJson(self) -> str:
        """Return live fullscreen windows (with Wayland output names & PIDs) as JSON."""
        return json.dumps(self._get_live_fullscreen_windows(pump_glib=True))

    def _inject_xr_wear_fields(self, mon_list: list[dict]) -> None:
        worn_val = -1 if self._xr_wear.is_worn is None else (1 if self._xr_wear.is_worn else 0)
        smart_en = bool(self._xr_wear.config.get("enabled", True))
        for m in mon_list:
            if m.get("supports_xr") or m.get("supports_rayneo"):
                m["xr_worn"] = worn_val
                m["xr_smart_remove"] = smart_en

    def _on_xr_wear_changed(self, _worn: bool) -> bool:
        with self._monitors_lock:
            self._inject_xr_wear_fields(self._monitors_cache)
        self._broadcast_change(monitors=True)
        return False

    def _set_xr_glasses_power_threadsafe(self, on: bool) -> None:
        def _do() -> bool:
            with self._monitors_lock:
                ids = [str(m.get("id", "")) for m in self._monitors_cache if m.get("supports_xr") or m.get("supports_rayneo")]
            for mid in ids:
                self.SetMonitorProperty(mid, "power", 1 if on else 0)
            return False

        GLib.idle_add(_do)

    def _on_xr_persist_sink_threadsafe(self, _sink_name: str) -> None:
        GLib.idle_add(self._schedule_save_state_idle)

    def _schedule_save_state_idle(self) -> bool:
        self._schedule_save_state()
        return False

    def _get_live_fullscreen_windows(self, pump_glib: bool = False) -> list[dict]:
        with self._fs_query_lock:
            self._fs_query_event.clear()
            self._fs_query_result = []
            if xr_wear.trigger_kwin_fullscreen_probe(self._session_bus):
                deadline = time.monotonic() + 0.45
                if pump_glib:
                    ctx = GLib.MainContext.default()
                    while not self._fs_query_event.is_set() and time.monotonic() < deadline:
                        ctx.iteration(False)
                        time.sleep(0.005)
                else:
                    self._fs_query_event.wait(0.45)
                xr_wear.unload_kwin_fullscreen_probe(self._session_bus)
                return list(self._fs_query_result)
        return xr_wear.query_fullscreen_windows_fallback(session_bus=None, allow_dbus_daemon=False)

    @dbus.service.method(IFACE_NAME, in_signature="si", out_signature="s")
    def ProbeOpenRGBJson(self, host: str, port: int) -> str:
        ok, devs, msg = openrgb_sdk.probe_openrgb_devices(str(host), int(port))
        return json.dumps({"ok": ok, "devices": devs, "message": msg})

    # ------------------------------------------------------------------
    # Auto-Profiles (#1), Vobot Two-Way (#2), OLED Care (#4), HA MQTT (#6)
    # ------------------------------------------------------------------

    def _automation_periodic_tick(self) -> bool:
        if not self._screen_locked:
            self._auto_profiles.poll_tick(dispatch_main=GLib.idle_add)
            self._oled_care.poll_fallback_tick(session_bus=self._session_bus)
        return True

    def _sync_telemetry_and_ha(self) -> None:
        with self._monitors_lock:
            mons = [dict(m) for m in self._monitors_cache]
        vals = [int(m.get("brightness", 50)) for m in mons if int(m.get("brightness", -1)) >= 0]
        avg_bri = int(round(sum(vals) / len(vals))) if vals else -1
        sc_label = "ambient" if self.ambient else (self.active_scene or ("fade" if self.fading else "manual"))
        self._accessories.set_vobot_telemetry(sc_label, avg_bri, display_power=self.power, push_now=True)

        if self._ha_bridge.config.get("enabled"):
            rgb = self._hsv_to_rgb_tuple(self.hue, self.saturation, self.brightness)
            kh, ks = (self.hue, self.saturation) if self.sync_keyboard else (self.kbd_hue, self.kbd_saturation)
            krgb = self._hsv_to_rgb_tuple(kh, ks, self.kbd_brightness)
            self._ha_bridge.update_state(
                {
                    "power": self.power,
                    "brightness": self.brightness,
                    "fading": self.fading,
                    "ambient": self.ambient,
                    "hex": f"{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}",
                    "kbd_power": self.kbd_power,
                    "kbd_brightness": self.kbd_brightness,
                    "kbd_hex": f"{krgb[0]:02x}{krgb[1]:02x}{krgb[2]:02x}",
                    "active_scene": self.active_scene,
                },
                monitors=mons,
                scenes=list(self.scenes.keys()),
            )

    def _on_auto_profile_apply(self, action: str, cfg: dict) -> None:
        if self._profile_snapshot is None:
            self._profile_snapshot = {
                "power": self.power,
                "hue": self.hue,
                "saturation": self.saturation,
                "brightness": self.brightness,
                "fading": self.fading,
                "ambient": self.ambient,
                "active_scene": self.active_scene,
            }
        act = str(action).strip().lower()
        if act == "ambient":
            self.SetAmbient(True)
        elif act == "__hdr_d65__":
            # Calibrated D65 ~6500K neutral white OLED bias light
            self.SetAmbient(False)
            self.SetFade(False, self.period, self.brightness)
            self.SetPower(True)
            self.SetHSV(35.0, 0.04, float(cfg.get("hdr_bias_brightness", 0.35)))
        elif act in self.scenes:
            self.ApplyScene(act)

    def _on_auto_profile_restore(self) -> None:
        snap = self._profile_snapshot
        self._profile_snapshot = None
        if not isinstance(snap, dict):
            return
        if snap.get("active_scene") and snap["active_scene"] in self.scenes:
            self.ApplyScene(str(snap["active_scene"]))
            return
        self.SetAmbient(bool(snap.get("ambient", False)))
        if not snap.get("ambient", False):
            if snap.get("fading", False):
                self.SetFade(True, self.period, float(snap.get("brightness", self.brightness)))
            else:
                self.SetPower(bool(snap.get("power", True)))
                if snap.get("power", True):
                    self.SetHSV(
                        float(snap.get("hue", self.hue)),
                        float(snap.get("saturation", self.saturation)),
                        float(snap.get("brightness", self.brightness)),
                    )

    def _on_oled_idle_changed(self, is_idle: bool, cfg: dict) -> None:
        if is_idle:
            with self._monitors_lock:
                self._idle_saved_bri = {
                    str(m["id"]): int(m["brightness"])
                    for m in self._monitors_cache
                    if m.get("id") and int(m.get("brightness", -1)) >= 0
                }
                target_b = max(0, min(50, int(cfg.get("idle_brightness", 5))))
                for m in self._monitors_cache:
                    mid = str(m.get("id", ""))
                    if mid in self._idle_saved_bri:
                        m["brightness"] = target_b
                        self._pending_bri_targets[mid] = target_b
            if self._idle_saved_bri:
                self._bri_flush_event.set()
            if cfg.get("idle_tv_screen_off", True):
                oled_care.sync_configured_tvs_power(False, full_standby=False)
            if cfg.get("idle_rgb_off", True) and self.power and not self._screen_locked:
                self._idle_saved_rgb_power = True
                self._stop_fade_timer()
                self._send_lg_cmd(lg_rgb.CONTROL_COMMANDS["off"])
                self._accessories.suspend_all()
        else:
            if self._idle_saved_bri:
                with self._monitors_lock:
                    for m in self._monitors_cache:
                        mid = str(m.get("id", ""))
                        if mid in self._idle_saved_bri:
                            orig = self._idle_saved_bri[mid]
                            m["brightness"] = orig
                            self._pending_bri_targets[mid] = orig
                self._idle_saved_bri.clear()
                self._bri_flush_event.set()
            if cfg.get("idle_tv_screen_off", True):
                oled_care.sync_configured_tvs_power(True, full_standby=False)
            if self._idle_saved_rgb_power:
                self._idle_saved_rgb_power = None
                if self.power and not self._screen_locked:
                    self._send_lg_cmd(lg_rgb.CONTROL_COMMANDS["on"])
                    if self.fading:
                        self._start_fade_timer()
                    else:
                        self._apply_display_hsv(force=True)
                    rgb = self._hsv_to_rgb_tuple(self.hue, self.saturation, self.brightness)
                    self._accessories.restore_all(self.power, rgb)

    def _on_vobot_command_threadsafe(self, msg: dict) -> None:
        GLib.idle_add(self._handle_vobot_command, msg)

    def _handle_vobot_command(self, msg: dict) -> bool:
        cmd = str(msg.get("cmd", ""))
        if cmd == "bri_delta":
            delta = int(msg.get("delta", 5))
            self.AdjustAllMonitorsBrightness(delta, True)
        elif cmd == "cycle_scene":
            keys = list(self.scenes.keys())
            if keys:
                cur_idx = keys.index(self.active_scene) if self.active_scene in keys else -1
                nxt = keys[(cur_idx + 1) % len(keys)]
                self.ApplyScene(nxt)
                self._sync_telemetry_and_ha()
        elif cmd == "toggle_power":
            self.SetPower(not self.power)
        return False

    def _on_ha_bridge_command_threadsafe(self, key: str, payload: str) -> None:
        GLib.idle_add(self._handle_ha_bridge_command, key, payload)

    def _handle_ha_bridge_command(self, key: str, payload: str) -> bool:
        try:
            if key == "scene":
                if payload in self.scenes:
                    self.ApplyScene(payload)
            elif key == "all_displays":
                self.SetAllMonitorsBrightness(int(round(float(payload))), False)
            elif key.startswith("display:"):
                mid = key.split(":", 1)[1]
                self.SetMonitorProperty(mid, "brightness", int(round(float(payload))))
            elif key == "rgb":
                cmd = json.loads(payload)
                if "state" in cmd:
                    want_on = str(cmd["state"]).upper() == "ON"
                    if want_on != self.power:
                        self.SetPower(want_on)
                if "effect" in cmd:
                    eff = str(cmd["effect"])
                    if eff == "Ambient Mode":
                        self.SetAmbient(True)
                    elif eff == "Spectrum Fade":
                        self.SetAmbient(False)
                        self.SetFade(True, self.period, self.brightness)
                    elif eff == "Solid":
                        self.SetAmbient(False)
                        self.SetFade(False, self.period, self.brightness)
                new_h, new_s, new_b = self.hue, self.saturation, self.brightness
                touch_hsv = False
                if "brightness" in cmd:
                    new_b = max(0.02, min(1.0, float(cmd["brightness"]) / 255.0))
                    touch_hsv = True
                if isinstance(cmd.get("color"), dict):
                    c = cmd["color"]
                    h01, s01, _v = colorsys.rgb_to_hsv(
                        int(c.get("r", 0)) / 255.0,
                        int(c.get("g", 0)) / 255.0,
                        int(c.get("b", 0)) / 255.0,
                    )
                    new_h = h01 * 360.0
                    # Invert logarithmic saturation so HA RGB maps accurately
                    new_s = max(0.0, min(1.0, ((21.0 ** s01) - 1.0) / 20.0))
                    touch_hsv = True
                if touch_hsv and not self.ambient:
                    if self.fading and "color" not in cmd:
                        self.SetFade(True, self.period, new_b)
                    else:
                        self.SetHSV(new_h, new_s, new_b)
            elif key == "kbd":
                cmd = json.loads(payload)
                if "state" in cmd:
                    self.SetKeyboardPower(str(cmd["state"]).upper() == "ON")
                kh, ks, kb = self.kbd_hue, self.kbd_saturation, self.kbd_brightness
                touch = False
                if "brightness" in cmd:
                    kb = max(0.0, min(1.0, float(cmd["brightness"]) / 255.0))
                    touch = True
                if isinstance(cmd.get("color"), dict):
                    c = cmd["color"]
                    h01, s01, _v = colorsys.rgb_to_hsv(
                        int(c.get("r", 0)) / 255.0,
                        int(c.get("g", 0)) / 255.0,
                        int(c.get("b", 0)) / 255.0,
                    )
                    kh, ks = h01 * 360.0, s01
                    self.SetKeyboardSync(False)
                    touch = True
                if touch:
                    self.SetKeyboardHSV(kh, ks, kb)
        except Exception:
            pass
        self._sync_telemetry_and_ha()
        return False

    @dbus.service.method(IFACE_NAME, in_signature="", out_signature="s")
    def DiscoverLanDevicesJson(self) -> str:
        try:
            return json.dumps(accessories.discover_lan_devices())
        except Exception:
            return "[]"

    @dbus.service.method(IFACE_NAME, in_signature="ss", out_signature="s")
    def PairTV(self, kind: str, ip: str) -> str:
        k = str(kind).strip().lower()
        addr = str(ip).strip()
        if not addr:
            return "TV IP address is required"
        try:
            tv = tv_control.LGWebOSTV(addr) if k == "lg_webos" else tv_control.SamsungTizenTV(addr)
            return tv.pair()
        except Exception as exc:
            return f"TV pairing failed: {exc}"

    @dbus.service.method(IFACE_NAME, in_signature="ss", out_signature="s")
    def OpenLGServiceMenu(self, ip: str, ir_key: str) -> str:
        addr = str(ip).strip()
        if not addr:
            return "LG TV IP address is required"
        try:
            return tv_control.LGWebOSTV(addr).open_service_menu(str(ir_key).strip() or "inStart")
        except Exception as exc:
            return f"Service menu failed: {exc}"

    @dbus.service.method(IFACE_NAME, in_signature="ss", out_signature="s")
    def WakeTV(self, ip: str, mac: str) -> str:
        addr = str(ip).strip()
        if not addr:
            return "TV IP address is required"
        ok, msg = tv_control.wake_tv_wol(addr, str(mac).strip(), try_ssap_screen_on=True)
        return msg if ok else f"Error: {msg}"

    @dbus.service.method(IFACE_NAME, in_signature="s", out_signature="s")
    def PairHueBridge(self, bridge_ip: str) -> str:
        ok, msg = philips_hue.PhilipsHueBridge(str(bridge_ip)).pair()
        return msg if ok else f"Error: {msg}"

    @dbus.service.method(IFACE_NAME, in_signature="s", out_signature="s")
    def GetHueZonesJson(self, bridge_ip: str) -> str:
        try:
            zones = philips_hue.PhilipsHueBridge(str(bridge_ip)).list_zones()
            return json.dumps(zones)
        except Exception as exc:
            return json.dumps({"error": str(exc)})

    @dbus.service.method(IFACE_NAME, in_signature="ss", out_signature="s")
    def GetHomeAssistantLightsJson(self, base_url: str, token: str) -> str:
        try:
            lights = accessories.fetch_homeassistant_lights(str(base_url), str(token))
            return json.dumps(lights)
        except Exception as exc:
            return json.dumps({"error": str(exc)})


def main() -> None:
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    session_bus = dbus.SessionBus()
    bus_name = dbus.service.BusName(BUS_NAME, session_bus)
    LGRGBService(bus_name)
    loop = GLib.MainLoop()
    loop.run()


if __name__ == "__main__":
    main()
