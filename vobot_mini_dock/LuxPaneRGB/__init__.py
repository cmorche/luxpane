"""
LuxPane RGB -- Vobot Mini Dock MicroPython Companion App.

Runs a lightweight non-blocking UDP listener on port 19520 starting at boot
(`on_boot`), allowing LuxPane (Linux or Windows) to control the Vobot Mini Dock's
built-in ambient RGB LED strip over Wi-Fi even while other apps (clock, weather,
etc.) remain on screen.

Protocol (UDP port 19520, UTF-8 JSON):
  {"on": true, "r": 0, "g": 217, "b": 255, "bri": 80}
  {"on": false}
  {"on": false, "release": true}
"""

import asyncio
import json
import socket

try:
    import peripherals
except ImportError:
    peripherals = None

try:
    import lvgl as lv
except ImportError:
    lv = None

NAME = "LuxPane RGB"
CAN_BE_AUTO_SWITCHED = False
ICON = ""

UDP_PORT = 19520

_app_mgr = None
_task = None
_sock = None
_acquired = False
_last_state = {"on": False, "r": 0, "g": 217, "b": 255, "bri": 80}
_lbl_status = None
_swatch_obj = None


def _apply_ambient(on, r, g, b, bri, release=False):
    global _acquired
    _last_state["on"] = bool(on)
    _last_state["r"] = max(0, min(255, int(r)))
    _last_state["g"] = max(0, min(255, int(g)))
    _last_state["b"] = max(0, min(255, int(b)))
    _last_state["bri"] = max(0, min(100, int(bri)))

    if peripherals is not None:
        al = peripherals.ambient_light
        if not on:
            if _acquired:
                try:
                    al.brightness(0)
                    if release:
                        al.release()
                        _acquired = False
                except Exception:
                    pass
        else:
            if not _acquired:
                try:
                    _acquired = bool(al.acquire())
                except Exception:
                    _acquired = False
            if _acquired:
                try:
                    al.set_color([(_last_state["r"], _last_state["g"], _last_state["b"])], True)
                    al.brightness(_last_state["bri"])
                except Exception:
                    pass

    _refresh_ui()


def _refresh_ui():
    if lv is None or _lbl_status is None:
        return
    try:
        if _last_state["on"]:
            hx = "#{:02X}{:02X}{:02X}".format(_last_state["r"], _last_state["g"], _last_state["b"])
            _lbl_status.set_text("LuxPane Sync: {}\nBrightness: {}%\nUDP Port: {}".format(hx, _last_state["bri"], UDP_PORT))
            if _swatch_obj is not None:
                c = lv.color_make(_last_state["r"], _last_state["g"], _last_state["b"])
                _swatch_obj.set_style_bg_color(c, 0)
        else:
            _lbl_status.set_text("LuxPane Sync: OFF\nListening UDP :{}".format(UDP_PORT))
            if _swatch_obj is not None:
                _swatch_obj.set_style_bg_color(lv.color_make(40, 44, 54), 0)
    except Exception:
        pass


async def _udp_loop():
    global _sock
    try:
        _sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        _sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        _sock.bind(("0.0.0.0", UDP_PORT))
        _sock.setblocking(False)
    except Exception as exc:
        print("LuxPane UDP bind failed:", exc)
        return

    while True:
        try:
            data, _addr = _sock.recvfrom(256)
            if data:
                msg = json.loads(data.decode("utf-8"))
                _apply_ambient(
                    msg.get("on", True),
                    msg.get("r", _last_state["r"]),
                    msg.get("g", _last_state["g"]),
                    msg.get("b", _last_state["b"]),
                    msg.get("bri", _last_state["bri"]),
                    release=bool(msg.get("release", False)),
                )
        except OSError:
            pass
        except Exception:
            pass
        await asyncio.sleep_ms(40)


def _ensure_listener():
    global _task
    if _task is None:
        _task = asyncio.create_task(_udp_loop())


async def on_boot(apm):
    global _app_mgr
    _app_mgr = apm
    _ensure_listener()


async def on_start():
    global _lbl_status, _swatch_obj
    _ensure_listener()
    if lv is None:
        return
    scr = lv.obj()
    scr.set_style_bg_color(lv.color_make(16, 20, 28), 0)

    _swatch_obj = lv.obj(scr)
    _swatch_obj.set_size(88, 88)
    _swatch_obj.align(lv.ALIGN.TOP_MID, 0, 26)
    _swatch_obj.set_style_radius(44, 0)
    _swatch_obj.set_style_border_width(2, 0)
    _swatch_obj.set_style_border_color(lv.color_make(120, 140, 170), 0)

    _lbl_status = lv.label(scr)
    _lbl_status.align(lv.ALIGN.BOTTOM_MID, 0, -24)
    _lbl_status.set_style_text_color(lv.color_make(230, 236, 245), 0)
    _refresh_ui()
    lv.scr_load(scr)


async def on_stop():
    global _lbl_status, _swatch_obj
    _lbl_status = None
    _swatch_obj = None


async def on_running_foreground():
    pass
