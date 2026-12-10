"""
LuxPane RGB -- Two-Way Vobot Mini Dock MicroPython Companion App (LVGL 9.1).

Features:
1. Background non-blocking UDP listener on port 19520 (`on_boot`) driving the
   Vobot Mini Dock's 14-LED ambient RGB strip even while clock/weather apps run.
2. Live LVGL 9.1 Desk Telemetry & Control screen (`on_start`) showing:
   - Active LuxPane Scene badge (Day / Night / Focus / Dark / Ambient)
   - Live RGB color swatch + #RRGGBB hex + RGB brightness %
   - PC Display Brightness progress bar + %
3. Two-way physical Rotary Encoder control (sends UDP JSON back to PC port 19521):
   - Rotate Encoder Knob: Adjusts all PC monitor brightnesses (+/- 5%) with OSD
   - Press Encoder Knob:  Cycles LuxPane Scene presets (Day -> Night -> Focus -> Dark)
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

NAME = "LuxPaneRGB"
CAN_BE_AUTO_SWITCHED = False
ICON = ""

UDP_PORT = 19520
DEFAULT_REPLY_PORT = 19521

_app_mgr = None
_task = None
_sock = None
_acquired = False
_pc_addr = None

_state = {
    "on": False,
    "r": 0,
    "g": 217,
    "b": 255,
    "bri": 80,
    "disp_bri": 50,
    "scene": "Manual",
}

_scr = None
_swatch = None
_lbl_title = None
_lbl_scene = None
_lbl_rgb = None
_lbl_disp = None
_bar_bg = None
_bar_fill = None


def _send_pc_cmd(payload):
    if _sock is None or _pc_addr is None:
        return
    try:
        _sock.sendto(json.dumps(payload).encode("utf-8"), _pc_addr)
    except Exception:
        pass


def _apply_ambient(msg):
    global _acquired
    on = bool(msg.get("on", True))
    _state["on"] = on
    if "r" in msg:
        _state["r"] = max(0, min(255, int(msg["r"])))
    if "g" in msg:
        _state["g"] = max(0, min(255, int(msg["g"])))
    if "b" in msg:
        _state["b"] = max(0, min(255, int(msg["b"])))
    if "bri" in msg:
        _state["bri"] = max(0, min(100, int(msg["bri"])))
    if "disp_bri" in msg and int(msg["disp_bri"]) >= 0:
        _state["disp_bri"] = max(0, min(100, int(msg["disp_bri"])))
    if "scene" in msg:
        sc = str(msg["scene"] or "").strip()
        _state["scene"] = sc.upper() if sc else "MANUAL"

    release = bool(msg.get("release", False))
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
                    al.set_color([(_state["r"], _state["g"], _state["b"])], True)
                    al.brightness(_state["bri"])
                except Exception:
                    pass

    _refresh_ui()


def _refresh_ui():
    if lv is None or _scr is None or _lbl_rgb is None:
        return
    try:
        sc_txt = _state["scene"] or "MANUAL"
        if _lbl_scene is not None:
            _lbl_scene.set_text("Scene: {}".format(sc_txt))

        if _state["on"]:
            hx = "#{:02X}{:02X}{:02X}".format(_state["r"], _state["g"], _state["b"])
            _lbl_rgb.set_text("{}  ({}%)".format(hx, _state["bri"]))
            if _swatch is not None:
                _swatch.set_style_bg_color(lv.color_make(_state["r"], _state["g"], _state["b"]), 0)
        else:
            _lbl_rgb.set_text("RGB OFF")
            if _swatch is not None:
                _swatch.set_style_bg_color(lv.color_make(42, 48, 60), 0)

        db = max(0, min(100, int(_state["disp_bri"])))
        if _lbl_disp is not None:
            _lbl_disp.set_text("PC Displays: {}%".format(db))
        if _bar_fill is not None:
            w = max(4, int(240 * db / 100))
            _bar_fill.set_width(w)
    except Exception:
        pass


def _on_key_event(e):
    try:
        key = e.get_key()
    except Exception:
        return
    if lv is None:
        return
    if key == lv.KEY.RIGHT or key == getattr(lv.KEY, "UP", -1):
        _state["disp_bri"] = min(100, _state["disp_bri"] + 5)
        _refresh_ui()
        _send_pc_cmd({"cmd": "bri_delta", "delta": 5})
    elif key == lv.KEY.LEFT or key == getattr(lv.KEY, "DOWN", -1):
        _state["disp_bri"] = max(0, _state["disp_bri"] - 5)
        _refresh_ui()
        _send_pc_cmd({"cmd": "bri_delta", "delta": -5})
    elif key == lv.KEY.ENTER:
        _send_pc_cmd({"cmd": "cycle_scene"})


async def _udp_loop():
    global _sock, _pc_addr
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
            data, addr = _sock.recvfrom(512)
            if data:
                msg = json.loads(data.decode("utf-8"))
                rport = int(msg.get("rport", DEFAULT_REPLY_PORT))
                if addr and addr[0]:
                    _pc_addr = (addr[0], rport)
                _apply_ambient(msg)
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
    global _scr, _swatch, _lbl_title, _lbl_scene, _lbl_rgb, _lbl_disp, _bar_bg, _bar_fill
    _ensure_listener()
    if lv is None:
        return

    scr = lv.obj()
    scr.set_style_bg_color(lv.color_make(16, 20, 28), 0)
    try:
        scr.remove_flag(lv.OBJ_FLAG.SCROLLABLE)
    except Exception:
        pass

    _lbl_title = lv.label(scr)
    _lbl_title.set_text("LuxPane Control")
    _lbl_title.set_style_text_color(lv.color_make(136, 192, 208), 0)
    _lbl_title.align(lv.ALIGN.TOP_LEFT, 18, 14)

    _lbl_scene = lv.label(scr)
    _lbl_scene.set_style_text_color(lv.color_make(229, 233, 240), 0)
    _lbl_scene.align(lv.ALIGN.TOP_RIGHT, -18, 14)

    _swatch = lv.obj(scr)
    _swatch.set_size(64, 64)
    _swatch.align(lv.ALIGN.TOP_MID, 0, 46)
    _swatch.set_style_radius(32, 0)
    _swatch.set_style_border_width(2, 0)
    _swatch.set_style_border_color(lv.color_make(120, 140, 170), 0)

    _lbl_rgb = lv.label(scr)
    _lbl_rgb.set_style_text_color(lv.color_make(230, 236, 245), 0)
    _lbl_rgb.align(lv.ALIGN.TOP_MID, 0, 118)

    _lbl_disp = lv.label(scr)
    _lbl_disp.set_style_text_color(lv.color_make(216, 222, 233), 0)
    _lbl_disp.align(lv.ALIGN.TOP_MID, 0, 148)

    _bar_bg = lv.obj(scr)
    _bar_bg.set_size(240, 12)
    _bar_bg.align(lv.ALIGN.TOP_MID, 0, 172)
    _bar_bg.set_style_radius(6, 0)
    _bar_bg.set_style_bg_color(lv.color_make(40, 48, 64), 0)
    _bar_bg.set_style_border_width(0, 0)
    try:
        _bar_bg.set_style_pad_all(0, 0)
    except Exception:
        pass

    _bar_fill = lv.obj(_bar_bg)
    _bar_fill.set_size(120, 12)
    _bar_fill.align(lv.ALIGN.LEFT_MID, 0, 0)
    _bar_fill.set_style_radius(6, 0)
    _bar_fill.set_style_bg_color(lv.color_make(56, 189, 248), 0)
    _bar_fill.set_style_border_width(0, 0)

    hint = lv.label(scr)
    hint.set_text("Knob: Brightness  |  Click: Scene")
    hint.set_style_text_color(lv.color_make(140, 152, 172), 0)
    hint.align(lv.ALIGN.BOTTOM_MID, 0, -12)

    try:
        if hasattr(scr, "add_event"):
            scr.add_event(_on_key_event, lv.EVENT.KEY, None)
        elif hasattr(scr, "add_event_cb"):
            scr.add_event_cb(_on_key_event, lv.EVENT.KEY, None)
        grp = lv.group_get_default()
        if grp is not None:
            grp.add_obj(scr)
            lv.group_focus_obj(scr)
    except Exception:
        pass

    _scr = scr
    _refresh_ui()
    lv.scr_load(scr)


async def on_stop():
    global _scr, _swatch, _lbl_title, _lbl_scene, _lbl_rgb, _lbl_disp, _bar_bg, _bar_fill
    if lv is not None and _scr is not None:
        try:
            grp = lv.group_get_default()
            if grp is not None:
                grp.remove_obj(_scr)
        except Exception:
            pass
    _scr = None
    _swatch = None
    _lbl_title = None
    _lbl_scene = None
    _lbl_rgb = None
    _lbl_disp = None
    _bar_bg = None
    _bar_fill = None


async def on_running_foreground():
    pass
