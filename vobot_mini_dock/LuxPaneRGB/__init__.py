"""
LuxPane RGB -- Two-Way Vobot Mini Dock MicroPython Companion App (LVGL 9.1).

Features:
1. Background non-blocking UDP listener on port 19520 (`on_boot`) with burst
   draining so Spectrum Fade and Ambient Mode stay responsive without lag.
2. Card-based 320x240 LVGL 9.1 Desk Telemetry & Control UI (`on_start`):
   - Live connection dot (green = active link, amber = waiting) + Scene pill badge
   - Desk RGB card with glowing color swatch, #RRGGBB readout, and RGB brightness bar
   - PC Displays card with live brightness % and rounded progress bar
3. Two-way physical Rotary Encoder control (sends UDP JSON back to PC port 19521):
   - Rotate Knob:        Adjusts all PC monitor brightnesses (+/- 5%) with OSD
   - Single Click (1x):  Cycles LuxPane Scene presets (Day -> Night -> Focus -> Dark)
   - Double Click (2x):  Toggles Desk RGB Power On/Off
"""

import asyncio
import gc
import json
import socket
import time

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
DOUBLE_CLICK_MS = 380
LINK_ONLINE_MS = 15000

_app_mgr = None
_task = None
_click_task = None
_sock = None
_acquired = False
_pc_addr = None
_last_rx_ms = None
_click_count = 0

_state = {
    "on": False,
    "r": 0,
    "g": 217,
    "b": 255,
    "bri": 80,
    "disp_bri": 50,
    "scene": "MANUAL",
}

_scr = None
_ui_active = False
_conn_dot = None
_scene_pill = None
_lbl_scene = None
_swatch = None
_lbl_rgb = None
_lbl_rgb_bri = None
_rgb_bar_fill = None
_lbl_disp_pct = None
_bar_fill = None

_SCENE_COLORS = {
    "DAY": (56, 189, 248),
    "NIGHT": (245, 158, 11),
    "FOCUS": (168, 85, 247),
    "AMBIENT": (62, 243, 194),
    "DARK": (100, 116, 139),
    "FADE": (236, 72, 153),
}


def _now_ms():
    if hasattr(time, "ticks_ms"):
        return time.ticks_ms()
    return int(time.monotonic() * 1000)


def _elapsed_ms(now, prev):
    if hasattr(time, "ticks_diff"):
        return time.ticks_diff(now, prev)
    return now - prev


def _safe_style(obj, method, *args):
    try:
        getattr(obj, method)(*args)
    except Exception:
        pass


def _send_pc_cmd(payload):
    if _sock is None or _pc_addr is None:
        return
    try:
        _sock.sendto(json.dumps(payload).encode("utf-8"), _pc_addr)
    except Exception:
        pass


def _apply_ambient(msg):
    global _acquired, _last_rx_ms
    _last_rx_ms = _now_ms()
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
    if lv is None or not _ui_active or _scr is None or _lbl_rgb is None:
        return
    try:
        online = _last_rx_ms is not None and _elapsed_ms(_now_ms(), _last_rx_ms) <= LINK_ONLINE_MS
        if _conn_dot is not None:
            dc = (62, 243, 194) if online else (245, 158, 11)
            _conn_dot.set_style_bg_color(lv.color_make(*dc), 0)

        sc_txt = _state["scene"] or "MANUAL"
        if _lbl_scene is not None:
            _lbl_scene.set_text(sc_txt)
        if _scene_pill is not None:
            sr, sg, sb = _SCENE_COLORS.get(sc_txt, (71, 85, 105))
            _scene_pill.set_style_bg_color(lv.color_make(sr // 3, sg // 3, sb // 3), 0)
            _scene_pill.set_style_border_color(lv.color_make(sr, sg, sb), 0)
            if _lbl_scene is not None:
                _lbl_scene.set_style_text_color(lv.color_make(min(255, sr + 60), min(255, sg + 60), min(255, sb + 60)), 0)

        if _state["on"]:
            r, g, b = _state["r"], _state["g"], _state["b"]
            rb = max(0, min(100, int(_state["bri"])))
            _lbl_rgb.set_text("#{:02X}{:02X}{:02X}".format(r, g, b))
            _lbl_rgb.set_style_text_color(lv.color_make(235, 242, 250), 0)
            if _lbl_rgb_bri is not None:
                _lbl_rgb_bri.set_text("{}%".format(rb))
            if _swatch is not None:
                _swatch.set_style_bg_color(lv.color_make(r, g, b), 0)
                _swatch.set_style_border_color(
                    lv.color_make(min(255, r + 55), min(255, g + 55), min(255, b + 55)),
                    0,
                )
            if _rgb_bar_fill is not None:
                _rgb_bar_fill.set_width(max(4, int(192 * rb / 100)))
                _rgb_bar_fill.set_style_bg_color(lv.color_make(r, g, b), 0)
        else:
            _lbl_rgb.set_text("RGB OFF")
            _lbl_rgb.set_style_text_color(lv.color_make(127, 145, 170), 0)
            if _lbl_rgb_bri is not None:
                _lbl_rgb_bri.set_text("0%")
            if _swatch is not None:
                _swatch.set_style_bg_color(lv.color_make(36, 43, 56), 0)
                _swatch.set_style_border_color(lv.color_make(70, 82, 102), 0)
            if _rgb_bar_fill is not None:
                _rgb_bar_fill.set_width(4)
                _rgb_bar_fill.set_style_bg_color(lv.color_make(70, 82, 102), 0)

        db = max(0, min(100, int(_state["disp_bri"])))
        if _lbl_disp_pct is not None:
            _lbl_disp_pct.set_text("{}%".format(db))
        if _bar_fill is not None:
            _bar_fill.set_width(max(6, int(264 * db / 100)))
    except Exception:
        pass


async def _flush_clicks():
    global _click_count, _click_task
    try:
        await asyncio.sleep(DOUBLE_CLICK_MS / 1000.0)
        cnt = _click_count
        _click_count = 0
        if cnt >= 2:
            _state["on"] = not _state["on"]
            _refresh_ui()
            _send_pc_cmd({"cmd": "toggle_power"})
        elif cnt == 1:
            _send_pc_cmd({"cmd": "cycle_scene"})
    finally:
        _click_task = None


def _on_key_event(e):
    global _click_count, _click_task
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
        _click_count += 1
        if _click_task is None:
            try:
                _click_task = asyncio.create_task(_flush_clicks())
            except Exception:
                _click_count = 0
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

    gc_ticks = 0
    while True:
        latest_msg = None
        for _ in range(8):
            try:
                data, addr = _sock.recvfrom(512)
                if not data:
                    break
                msg = json.loads(data.decode("utf-8"))
                rport = int(msg.get("rport", DEFAULT_REPLY_PORT))
                if addr and addr[0]:
                    _pc_addr = (addr[0], rport)
                latest_msg = msg
            except OSError:
                break
            except Exception:
                break
        if latest_msg is not None:
            _apply_ambient(latest_msg)
            gc_ticks += 1
            if gc_ticks >= 200:
                gc_ticks = 0
                gc.collect()
        await asyncio.sleep_ms(40)


def _ensure_listener():
    global _task
    if _task is None:
        _task = asyncio.create_task(_udp_loop())


def _make_card(parent, x, y, w, h):
    card = lv.obj(parent)
    card.set_pos(x, y)
    card.set_size(w, h)
    card.set_style_bg_color(lv.color_make(24, 31, 44), 0)
    card.set_style_border_color(lv.color_make(46, 59, 82), 0)
    card.set_style_border_width(1, 0)
    card.set_style_radius(12, 0)
    _safe_style(card, "set_style_pad_all", 0, 0)
    _safe_style(card, "remove_flag", lv.OBJ_FLAG.SCROLLABLE)
    return card


async def on_boot(apm):
    global _app_mgr
    _app_mgr = apm
    _ensure_listener()


async def on_start():
    global _scr, _ui_active, _conn_dot, _scene_pill, _lbl_scene, _swatch
    global _lbl_rgb, _lbl_rgb_bri, _rgb_bar_fill, _lbl_disp_pct, _bar_fill
    _ensure_listener()
    if lv is None:
        return

    if _scr is None:
        scr = lv.obj()
        scr.set_style_bg_color(lv.color_make(12, 16, 24), 0)
        _safe_style(scr, "set_style_pad_all", 0, 0)
        _safe_style(scr, "remove_flag", lv.OBJ_FLAG.SCROLLABLE)

        # ---- Header: Connection dot + Title (left) | Scene Pill (right) ----
        _conn_dot = lv.obj(scr)
        _conn_dot.set_size(8, 8)
        _conn_dot.set_pos(16, 17)
        _conn_dot.set_style_radius(4, 0)
        _conn_dot.set_style_border_width(0, 0)
        _conn_dot.set_style_bg_color(lv.color_make(245, 158, 11), 0)

        lbl_title = lv.label(scr)
        lbl_title.set_text("LuxPane")
        lbl_title.set_style_text_color(lv.color_make(62, 243, 194), 0)
        lbl_title.set_pos(30, 12)

        _scene_pill = lv.obj(scr)
        _scene_pill.set_size(92, 24)
        _scene_pill.align(lv.ALIGN.TOP_RIGHT, -14, 9)
        _scene_pill.set_style_radius(12, 0)
        _scene_pill.set_style_border_width(1, 0)
        _safe_style(_scene_pill, "set_style_pad_all", 0, 0)
        _safe_style(_scene_pill, "remove_flag", lv.OBJ_FLAG.SCROLLABLE)

        _lbl_scene = lv.label(_scene_pill)
        _lbl_scene.set_text("MANUAL")
        _lbl_scene.align(lv.ALIGN.CENTER, 0, 0)

        # ---- Card 1: Desk RGB Swatch + Hex + RGB Brightness Bar ----
        rgb_card = _make_card(scr, 14, 42, 292, 90)

        _swatch = lv.obj(rgb_card)
        _swatch.set_size(58, 58)
        _swatch.align(lv.ALIGN.LEFT_MID, 14, 0)
        _swatch.set_style_radius(29, 0)
        _swatch.set_style_border_width(3, 0)

        lbl_rgb_hdr = lv.label(rgb_card)
        lbl_rgb_hdr.set_text("DESK RGB")
        lbl_rgb_hdr.set_style_text_color(lv.color_make(127, 145, 170), 0)
        lbl_rgb_hdr.set_pos(86, 12)

        _lbl_rgb = lv.label(rgb_card)
        _lbl_rgb.set_pos(86, 33)

        _lbl_rgb_bri = lv.label(rgb_card)
        _lbl_rgb_bri.set_style_text_color(lv.color_make(216, 222, 233), 0)
        _lbl_rgb_bri.align(lv.ALIGN.TOP_RIGHT, -14, 33)

        rgb_bar_bg = lv.obj(rgb_card)
        rgb_bar_bg.set_size(192, 8)
        rgb_bar_bg.set_pos(86, 62)
        rgb_bar_bg.set_style_radius(4, 0)
        rgb_bar_bg.set_style_bg_color(lv.color_make(38, 46, 62), 0)
        rgb_bar_bg.set_style_border_width(0, 0)
        _safe_style(rgb_bar_bg, "set_style_pad_all", 0, 0)

        _rgb_bar_fill = lv.obj(rgb_bar_bg)
        _rgb_bar_fill.set_size(120, 8)
        _rgb_bar_fill.align(lv.ALIGN.LEFT_MID, 0, 0)
        _rgb_bar_fill.set_style_radius(4, 0)
        _rgb_bar_fill.set_style_border_width(0, 0)

        # ---- Card 2: PC Displays Brightness Bar ----
        disp_card = _make_card(scr, 14, 140, 292, 66)

        lbl_disp_hdr = lv.label(disp_card)
        lbl_disp_hdr.set_text("PC DISPLAYS")
        lbl_disp_hdr.set_style_text_color(lv.color_make(127, 145, 170), 0)
        lbl_disp_hdr.set_pos(14, 11)

        _lbl_disp_pct = lv.label(disp_card)
        _lbl_disp_pct.set_style_text_color(lv.color_make(56, 189, 248), 0)
        _lbl_disp_pct.align(lv.ALIGN.TOP_RIGHT, -14, 11)

        bar_bg = lv.obj(disp_card)
        bar_bg.set_size(264, 14)
        bar_bg.align(lv.ALIGN.BOTTOM_MID, 0, -13)
        bar_bg.set_style_radius(7, 0)
        bar_bg.set_style_bg_color(lv.color_make(38, 46, 62), 0)
        bar_bg.set_style_border_width(0, 0)
        _safe_style(bar_bg, "set_style_pad_all", 0, 0)

        _bar_fill = lv.obj(bar_bg)
        _bar_fill.set_size(132, 14)
        _bar_fill.align(lv.ALIGN.LEFT_MID, 0, 0)
        _bar_fill.set_style_radius(7, 0)
        _bar_fill.set_style_bg_color(lv.color_make(56, 189, 248), 0)
        _bar_fill.set_style_border_width(0, 0)

        # ---- Footer Hint ----
        hint = lv.label(scr)
        hint.set_text("Turn: Bri  |  1x: Scene  |  2x: Power")
        hint.set_style_text_color(lv.color_make(120, 134, 156), 0)
        hint.align(lv.ALIGN.BOTTOM_MID, 0, -8)

        try:
            if hasattr(scr, "add_event"):
                scr.add_event(_on_key_event, lv.EVENT.KEY, None)
            elif hasattr(scr, "add_event_cb"):
                scr.add_event_cb(_on_key_event, lv.EVENT.KEY, None)
        except Exception:
            pass

        _scr = scr

    try:
        grp = lv.group_get_default()
        if grp is not None:
            grp.add_obj(_scr)
            lv.group_focus_obj(_scr)
    except Exception:
        pass

    _ui_active = True
    _refresh_ui()
    lv.scr_load(_scr)


async def on_stop():
    global _ui_active, _click_task, _click_count
    _ui_active = False
    _click_count = 0
    if _click_task is not None:
        try:
            _click_task.cancel()
        except Exception:
            pass
        _click_task = None
    if lv is not None and _scr is not None:
        try:
            grp = lv.group_get_default()
            if grp is not None:
                grp.remove_obj(_scr)
        except Exception:
            pass
    gc.collect()


async def on_running_foreground():
    _refresh_ui()
