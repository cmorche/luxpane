#!/usr/bin/env python3
"""
Wayland PipeWire Ambient Mode color sampler for LuxPane.

Uses the XDG Desktop Portal (`org.freedesktop.portal.ScreenCast`) with persistent
restore tokens (`persist_mode=2`) and a lightweight GStreamer `pipewiresrc` pipeline
downscaled to 32x18 RGB at 15 fps (~1.7 KB/frame). Computes a saturation-weighted
dominant screen color with exponential temporal smoothing to drive rear monitor bias
lighting, QMK keyboards, and WLED / Home Assistant accessories without flicker.
"""

from __future__ import annotations

import colorsys
import os
import secrets
import threading
from pathlib import Path
from typing import Callable

import dbus
from gi.repository import GLib

PORTAL_BUS = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
SCREENCAST_IFACE = "org.freedesktop.portal.ScreenCast"
REQUEST_IFACE = "org.freedesktop.portal.Request"
SESSION_IFACE = "org.freedesktop.portal.Session"

TOKEN_FILE = Path.home() / ".config" / "luxpane" / "portal_token.txt"

try:
    import gi

    gi.require_version("Gst", "1.0")
    from gi.repository import Gst

    Gst.init(None)
    GST_AVAILABLE = Gst.ElementFactory.find("pipewiresrc") is not None
except Exception:
    Gst = None
    GST_AVAILABLE = False


def sample_dominant_rgb(rgb_bytes: bytes, width: int, height: int) -> tuple[float, float, float]:
    """
    Compute a saturation-weighted average RGB (0..1 floats) from a tiny RGB24 frame.
    Downweights near-black letterbox borders and low-saturation grey chrome so bias
    lighting reflects active scene color rather than muddy grey.
    """
    if not rgb_bytes or width <= 0 or height <= 0:
        return (0.0, 0.0, 0.0)

    total_w = 0.0
    acc_r = 0.0
    acc_g = 0.0
    acc_b = 0.0

    mv = memoryview(rgb_bytes)
    n_pixels = min(len(mv) // 3, width * height)
    for i in range(0, n_pixels * 3, 3):
        r = mv[i] / 255.0
        g = mv[i + 1] / 255.0
        b = mv[i + 2] / 255.0
        mx = max(r, g, b)
        mn = min(r, g, b)
        if mx < 0.06:
            # Ignore dark black bars / letterboxing
            continue
        sat = (mx - mn) / mx if mx > 0.0 else 0.0
        weight = 0.15 + (sat * sat * 1.85) + (mx * 0.25)
        acc_r += r * weight
        acc_g += g * weight
        acc_b += b * weight
        total_w += weight

    if total_w <= 1e-6:
        return (0.0, 0.0, 0.0)
    return (
        min(1.0, acc_r / total_w),
        min(1.0, acc_g / total_w),
        min(1.0, acc_b / total_w),
    )


class WaylandAmbientSampler:
    """Asynchronous XDG ScreenCast Portal + GStreamer PipeWire ambient color engine."""

    def __init__(
        self,
        bus: dbus.SessionBus,
        on_color: Callable[[float, float, float], None],
        on_state: Callable[[bool, str], None] | None = None,
        fps: int = 12,
        smoothing: float = 0.25,
    ):
        self._bus = bus
        self._on_color = on_color
        self._on_state = on_state
        self._fps = max(4, min(30, int(fps)))
        self._alpha = max(0.05, min(1.0, float(smoothing)))

        self._lock = threading.Lock()
        self._active = False
        self._starting = False
        self._last_error = ""
        self._session_handle: str | None = None
        self._pw_fd: int | None = None
        self._pipeline = None
        self._sig_matches: list = []
        self._smooth_rgb = [0.0, 0.0, 0.0]
        self._has_sample = False

    @property
    def available(self) -> bool:
        return bool(GST_AVAILABLE)

    @property
    def active(self) -> bool:
        return self._active or self._starting

    @property
    def last_error(self) -> str:
        return self._last_error

    def _emit_state(self, active: bool, error: str = "") -> None:
        self._last_error = error
        if self._on_state:
            GLib.idle_add(self._on_state, active, error)

    def _sender_prefix(self) -> str:
        unique = self._bus.get_unique_name()
        return unique.lstrip(":").replace(".", "_")

    def _next_token(self, label: str) -> tuple[str, str]:
        tok = f"luxpane_{label}_{secrets.token_hex(4)}"
        req_path = f"/org/freedesktop/portal/desktop/request/{self._sender_prefix()}/{tok}"
        return tok, req_path

    def _load_restore_token(self) -> str:
        try:
            if TOKEN_FILE.exists():
                return TOKEN_FILE.read_text(encoding="utf-8").strip()
        except Exception:
            pass
        return ""

    def _save_restore_token(self, token: str) -> None:
        if not token:
            return
        try:
            TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
            TOKEN_FILE.write_text(token + "\n", encoding="utf-8")
        except Exception:
            pass

    def start(self) -> tuple[bool, str]:
        if not GST_AVAILABLE:
            err = "GStreamer pipewiresrc plugin not available"
            self._emit_state(False, err)
            return False, err

        with self._lock:
            if self._active or self._starting:
                return True, ""
            self._starting = True
            self._last_error = ""
            self._has_sample = False

        try:
            portal = self._bus.get_object(PORTAL_BUS, PORTAL_PATH)
            sc = dbus.Interface(portal, SCREENCAST_IFACE)
            tok, req_path = self._next_token("create")
            sess_tok = f"luxpane_sess_{secrets.token_hex(4)}"

            def on_created(response: int, results: dict) -> None:
                if response != 0 or not self._starting:
                    self.stop()
                    self._emit_state(False, "ScreenCast session cancelled or denied")
                    return
                self._session_handle = str(results.get("session_handle", ""))
                self._select_sources(sc)

            self._watch_request(req_path, on_created)
            sc.CreateSession(
                dbus.Dictionary(
                    {
                        "handle_token": dbus.String(tok),
                        "session_handle_token": dbus.String(sess_tok),
                    },
                    signature="sv",
                )
            )
            return True, ""
        except Exception as exc:
            self.stop()
            err = f"Portal start failed: {exc}"
            self._emit_state(False, err)
            return False, err

    def _watch_request(self, req_path: str, callback: Callable[[int, dict], None]) -> None:
        match = None

        def handler(response, results):
            if match is not None:
                try:
                    match.remove()
                except Exception:
                    pass
                if match in self._sig_matches:
                    self._sig_matches.remove(match)
            callback(int(response), dict(results))

        match = self._bus.add_signal_receiver(
            handler,
            signal_name="Response",
            dbus_interface=REQUEST_IFACE,
            path=req_path,
        )
        self._sig_matches.append(match)

    def _select_sources(self, sc: dbus.Interface) -> None:
        try:
            tok, req_path = self._next_token("select")
            opts: dict[str, object] = {
                "handle_token": dbus.String(tok),
                "types": dbus.UInt32(1),          # 1 = Monitor
                "multiple": dbus.Boolean(False),
                "cursor_mode": dbus.UInt32(1),    # 1 = Hidden
                "persist_mode": dbus.UInt32(2),   # 2 = Persist until explicitly revoked
            }
            restore_tok = self._load_restore_token()
            if restore_tok:
                opts["restore_token"] = dbus.String(restore_tok)

            def on_selected(response: int, _results: dict) -> None:
                if response != 0 or not self._starting:
                    self.stop()
                    self._emit_state(False, "Monitor source selection cancelled")
                    return
                self._start_portal(sc)

            self._watch_request(req_path, on_selected)
            sc.SelectSources(dbus.ObjectPath(self._session_handle), dbus.Dictionary(opts, signature="sv"))
        except Exception as exc:
            self.stop()
            self._emit_state(False, f"SelectSources failed: {exc}")

    def _start_portal(self, sc: dbus.Interface) -> None:
        try:
            tok, req_path = self._next_token("start")

            def on_started(response: int, results: dict) -> None:
                if response != 0 or not self._starting:
                    self.stop()
                    self._emit_state(False, "ScreenCast permission denied")
                    return
                new_tok = str(results.get("restore_token", ""))
                if new_tok:
                    self._save_restore_token(new_tok)
                streams = results.get("streams", [])
                if not streams:
                    self.stop()
                    self._emit_state(False, "No PipeWire streams returned by portal")
                    return
                node_id = int(streams[0][0])
                self._open_pipewire_pipeline(sc, node_id)

            self._watch_request(req_path, on_started)
            sc.Start(
                dbus.ObjectPath(self._session_handle),
                dbus.String(""),
                dbus.Dictionary({"handle_token": dbus.String(tok)}, signature="sv"),
            )
        except Exception as exc:
            self.stop()
            self._emit_state(False, f"Portal Start failed: {exc}")

    def _open_pipewire_pipeline(self, sc: dbus.Interface, node_id: int) -> None:
        try:
            fd_obj = sc.OpenPipeWireRemote(
                dbus.ObjectPath(self._session_handle),
                dbus.Dictionary({}, signature="sv"),
            )
            fd = fd_obj.take()
            self._pw_fd = fd

            desc = (
                f"pipewiresrc fd={fd} path={node_id} do-timestamp=true ! "
                f"videorate ! video/x-raw,framerate={self._fps}/1 ! "
                "videoscale ! video/x-raw,width=32,height=18 ! "
                "videoconvert ! video/x-raw,format=RGB ! "
                "appsink name=sink emit-signals=true max-buffers=1 drop=true sync=false"
            )
            pipeline = Gst.parse_launch(desc)
            sink = pipeline.get_by_name("sink")
            sink.connect("new-sample", self._on_new_sample)

            bus = pipeline.get_bus()
            bus.add_signal_watch()
            bus.connect("message::error", self._on_gst_error)
            bus.connect("message::eos", self._on_gst_eos)

            ret = pipeline.set_state(Gst.State.PLAYING)
            if ret == Gst.StateChangeReturn.FAILURE:
                raise RuntimeError("GStreamer pipeline failed to enter PLAYING state")

            with self._lock:
                self._pipeline = pipeline
                self._starting = False
                self._active = True
            self._emit_state(True, "")
        except Exception as exc:
            self.stop()
            self._emit_state(False, f"PipeWire pipeline failed: {exc}")

    def _on_gst_error(self, _bus, msg) -> None:
        err, _dbg = msg.parse_error()
        self.stop()
        self._emit_state(False, f"PipeWire stream error: {err}")

    def _on_gst_eos(self, _bus, _msg) -> None:
        self.stop()
        self._emit_state(False, "PipeWire stream ended")

    def _on_new_sample(self, sink) -> int:
        if not self._active:
            return Gst.FlowReturn.OK
        sample = sink.emit("pull-sample")
        if sample is None:
            return Gst.FlowReturn.OK
        buf = sample.get_buffer()
        caps = sample.get_caps()
        if buf is None or caps is None:
            return Gst.FlowReturn.OK
        struct = caps.get_structure(0)
        width = int(struct.get_value("width"))
        height = int(struct.get_value("height"))
        ok, map_info = buf.map(Gst.MapFlags.READ)
        if not ok:
            return Gst.FlowReturn.OK
        try:
            r, g, b = sample_dominant_rgb(map_info.data, width, height)
        finally:
            buf.unmap(map_info)

        if not self._has_sample:
            self._smooth_rgb = [r, g, b]
            self._has_sample = True
        else:
            a = self._alpha
            self._smooth_rgb[0] += (r - self._smooth_rgb[0]) * a
            self._smooth_rgb[1] += (g - self._smooth_rgb[1]) * a
            self._smooth_rgb[2] += (b - self._smooth_rgb[2]) * a

        sr, sg, sb = self._smooth_rgb
        h, s, v = colorsys.rgb_to_hsv(sr, sg, sb)
        # Convert linear screen saturation to LuxPane's inverse-log slider scale so
        # log_saturation(s_slider) reproduces accurate screen saturation without double-boosting.
        s_target = min(1.0, s * 1.1)
        s_slider = max(0.0, min(1.0, (21.0 ** s_target - 1.0) / 20.0))
        GLib.idle_add(self._on_color, h * 360.0, s_slider, v)
        return Gst.FlowReturn.OK

    def stop(self) -> None:
        with self._lock:
            self._active = False
            self._starting = False
            pipeline = self._pipeline
            self._pipeline = None
            pw_fd = self._pw_fd
            self._pw_fd = None
            sess = self._session_handle
            self._session_handle = None
            matches = list(self._sig_matches)
            self._sig_matches.clear()

        for m in matches:
            try:
                m.remove()
            except Exception:
                pass

        if pipeline is not None:
            try:
                pipeline.set_state(Gst.State.NULL)
            except Exception:
                pass

        if pw_fd is not None:
            try:
                os.close(pw_fd)
            except OSError:
                pass

        if sess:
            try:
                obj = self._bus.get_object(PORTAL_BUS, sess)
                dbus.Interface(obj, SESSION_IFACE).Close()
            except Exception:
                pass
