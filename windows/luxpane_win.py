#!/usr/bin/env python3
"""
LuxPane for Windows -- Twinkle Tray-style taskbar flyout and desk lighting controller.

Reuses LuxPane's cross-platform core modules (`lg_rgb`, `accessories`, `philips_hue`,
`tv_control`, `schedule_solar`, `luxpane_paths`) paired with native Windows hardware
backends (`win_displays.py` via dxva2.dll/WMI, `win_hid.py` via hidapi, and
`wtsapi32.dll` session lock notifications).
"""

from __future__ import annotations

import colorsys
import ctypes
import json
import os
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
WIN_DIR = Path(__file__).resolve().parent
for p in (str(REPO_ROOT), str(WIN_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from PyQt6.QtCore import QAbstractNativeEventFilter, QEvent, QPoint, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QColor, QCursor, QGuiApplication, QIcon, QImage, QLinearGradient, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMenu,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

import accessories  # noqa: E402
import auto_profiles  # noqa: E402
import ha_mqtt_bridge  # noqa: E402
import lg_rgb  # noqa: E402
import luxpane_paths  # noqa: E402
import oled_care  # noqa: E402
import openrgb_sdk  # noqa: E402
import philips_hue  # noqa: E402
import schedule_solar  # noqa: E402
import tv_control  # noqa: E402
import win_displays  # noqa: E402
import win_hid  # noqa: E402

STATE_FILE = luxpane_paths.get_config_dir() / "state.json"

SWATCHES = [
    (0, 0.0, "#ffffff"),
    (0, 1.0, "#ff2020"),
    (30, 1.0, "#ff8000"),
    (120, 1.0, "#00e040"),
    (190, 1.0, "#00d9ff"),
    (230, 1.0, "#2050ff"),
    (280, 1.0, "#a020ff"),
    (330, 1.0, "#ff0060"),
]

SCENES = {
    "day": {"label": "Day", "power": True, "hue": 195.0, "sat": 0.45, "bri": 0.9, "kbd_power": True, "sync_kbd": True, "kbd_bri": 0.75, "disp_bri": 80},
    "night": {"label": "Night", "power": True, "hue": 24.0, "sat": 0.85, "bri": 0.45, "kbd_power": True, "sync_kbd": True, "kbd_bri": 0.45, "disp_bri": 35},
    "dark": {"label": "Dark", "power": False, "hue": 24.0, "sat": 0.9, "bri": 0.25, "kbd_power": False, "sync_kbd": False, "kbd_bri": 0.2, "disp_bri": 15},
    "focus": {"label": "Focus", "power": True, "hue": 215.0, "sat": 0.75, "bri": 0.65, "kbd_power": True, "sync_kbd": False, "kbd_hue": 190.0, "kbd_bri": 0.6, "disp_bri": 65},
}

WM_WTSSESSION_CHANGE = 0x02B1
WTS_SESSION_LOCK = 0x7
WTS_SESSION_UNLOCK = 0x8


def hsv_to_rgb(h_deg: float, s_slider: float, v: float) -> tuple[int, int, int]:
    r, g, b = colorsys.hsv_to_rgb((h_deg % 360.0) / 360.0, lg_rgb.log_saturation(s_slider), max(0.0, min(1.0, v)))
    return int(round(r * 255)), int(round(g * 255)), int(round(b * 255))


def render_tray_icon(col: QColor, power: bool) -> QIcon:
    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setBrush(col if power else QColor("#555a66"))
    p.setPen(QColor("#e5e9f0"))
    p.drawEllipse(8, 8, 48, 48)
    p.end()
    return QIcon(pix)


def set_windows_autostart(enabled: bool) -> bool:
    """Toggle HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run entry for LuxPane."""
    if os.name != "nt":
        return False
    try:
        import winreg  # type: ignore

        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            0,
            winreg.KEY_SET_VALUE,
        )
        if enabled:
            if getattr(sys, "frozen", False):
                cmd = f'"{sys.executable}"'
            else:
                pyw = str(Path(sys.executable).with_name("pythonw.exe"))
                exe = pyw if Path(pyw).exists() else sys.executable
                cmd = f'"{exe}" "{Path(__file__).resolve()}"'
            winreg.SetValueEx(key, "LuxPane", 0, winreg.REG_SZ, cmd)
        else:
            try:
                winreg.DeleteValue(key, "LuxPane")
            except FileNotFoundError:
                pass
        winreg.CloseKey(key)
        return True
    except Exception:
        return False


def is_windows_autostart_enabled() -> bool:
    if os.name != "nt":
        return False
    try:
        import winreg  # type: ignore

        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_READ)
        try:
            winreg.QueryValueEx(key, "LuxPane")
            return True
        except FileNotFoundError:
            return False
        finally:
            winreg.CloseKey(key)
    except Exception:
        return False


class WinSessionLockFilter(QAbstractNativeEventFilter):
    """Detects Windows Win+L session lock/unlock (WM_WTSSESSION_CHANGE) and global hotkeys (WM_HOTKEY)."""

    def __init__(self, on_lock_changed, on_hotkey=None) -> None:
        super().__init__()
        self._cb = on_lock_changed
        self._hotkey_cb = on_hotkey

    def nativeEventFilter(self, event_type, message):
        if os.name == "nt" and event_type == b"windows_generic_MSG":
            try:
                msg = ctypes.wintypes.MSG.from_address(int(message))
                if msg.message == WM_WTSSESSION_CHANGE:
                    if msg.wParam == WTS_SESSION_LOCK:
                        self._cb(True)
                    elif msg.wParam == WTS_SESSION_UNLOCK:
                        self._cb(False)
                elif msg.message == 0x0312 and self._hotkey_cb is not None:  # WM_HOTKEY
                    self._hotkey_cb(int(msg.wParam))
            except Exception:
                pass
        return False, 0


class BrightnessOsdWindow(QWidget):
    """Frameless Windows 11-style multi-display brightness OSD card for tray scroll and hotkeys."""

    def __init__(self) -> None:
        super().__init__(
            None,
            Qt.WindowType.ToolTip
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self._items: list[tuple[str, int]] = [("Displays", 50)]
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.setInterval(1450)
        self._hide_timer.timeout.connect(self.hide)

    def show_osd_monitors(self, items: list[tuple[str, int]]) -> None:
        if not items:
            return
        self._items = [(str(n), max(0, min(100, int(b)))) for n, b in items]
        w = 320
        h = 34 + (38 * len(self._items)) + 10
        self.setFixedSize(w, h)
        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        if screen:
            geo = screen.availableGeometry()
            x = geo.left() + (geo.width() - w) // 2
            y = geo.bottom() - h - 32
            self.move(x, y)
        self.update()
        if not self.isVisible():
            self.show()
        self.raise_()
        self._hide_timer.start()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(QColor(65, 75, 96, 220))
        p.setBrush(QColor(21, 24, 32, 242))
        p.drawRoundedRect(QRectF(1, 1, self.width() - 2, self.height() - 2), 12, 12)

        hdr_font = p.font()
        hdr_font.setPointSize(9)
        hdr_font.setBold(True)
        p.setFont(hdr_font)
        p.setPen(QColor("#88c0d0"))
        title = "Display Brightness" if len(self._items) > 1 else self._items[0][0]
        p.drawText(16, 23, title)

        row_font = p.font()
        row_font.setPointSize(9)
        row_font.setBold(False)
        y = 44
        bar_w = self.width() - 32
        for name, pct in self._items:
            p.setFont(row_font)
            p.setPen(QColor("#e5e9f0"))
            p.drawText(16, y, name[:32])
            p.setFont(hdr_font)
            p.drawText(self.width() - 50, y, f"{pct}%")
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#2c3344"))
            p.drawRoundedRect(QRectF(16, y + 7, bar_w, 7), 3.5, 3.5)
            fill_w = max(0.0, (pct / 100.0) * bar_w)
            if fill_w > 0:
                p.setBrush(QColor("#38bdf8"))
                p.drawRoundedRect(QRectF(16, y + 7, max(7.0, fill_w), 7), 3.5, 3.5)
            y += 38
        p.end()


class WinTrayWheelHook(QWidget):
    """Intercepts mouse wheel and Precision Touchpad two-finger scroll over Windows system tray."""

    delta_sig = pyqtSignal(int)

    def __init__(self) -> None:
        super().__init__()
        self._hook = 0
        self._proc_ref = None
        self._accum = 0.0
        self._last_tick = 0.0

    def install(self) -> None:
        if os.name != "nt":
            return
        try:
            import ctypes.wintypes as wt

            class POINT(ctypes.Structure):
                _fields_ = [("x", wt.LONG), ("y", wt.LONG)]

            class MSLLHOOKSTRUCT(ctypes.Structure):
                _fields_ = [
                    ("pt", POINT),
                    ("mouseData", wt.DWORD),
                    ("flags", wt.DWORD),
                    ("time", wt.DWORD),
                    ("dwExtraInfo", ctypes.c_size_t),
                ]

            user32 = ctypes.windll.user32
            HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wt.WPARAM, wt.LPARAM)

            def is_over_tray(pt: POINT) -> bool:
                hwnd = user32.WindowFromPoint(pt)
                buf = ctypes.create_unicode_buffer(64)
                cur = hwnd
                for _ in range(5):
                    if not cur:
                        break
                    user32.GetClassNameW(cur, buf, 64)
                    cls = buf.value
                    if cls in ("TrayNotifyWnd", "NotifyIconOverflowWindow"):
                        return True
                    cur = user32.GetParent(cur)
                return False

            def low_level_mouse_proc(n_code: int, w_param: int, l_param: int) -> int:
                if n_code >= 0 and w_param in (0x020A, 0x020E):  # WM_MOUSEWHEEL / WM_MOUSEHWHEEL
                    try:
                        info = ctypes.cast(l_param, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                        if is_over_tray(info.pt):
                            raw = ctypes.c_short((info.mouseData >> 16) & 0xFFFF).value
                            if w_param == 0x020E:
                                raw = -raw
                            now = time.monotonic()
                            if now - self._last_tick > 0.6:
                                self._accum = 0.0
                            self._last_tick = now
                            self._accum += float(raw)
                            step = int(self._accum / 24.0)
                            if step != 0:
                                self._accum -= step * 24.0
                                self.delta_sig.emit(step)
                            return 1
                    except Exception:
                        pass
                return user32.CallNextHookEx(self._hook, n_code, w_param, l_param)

            self._proc_ref = HOOKPROC(low_level_mouse_proc)
            self._hook = user32.SetWindowsHookExW(14, self._proc_ref, 0, 0)  # WH_MOUSE_LL = 14
        except Exception:
            self._hook = 0

    def uninstall(self) -> None:
        if os.name == "nt" and self._hook:
            try:
                ctypes.windll.user32.UnhookWindowsHookEx(self._hook)
            except Exception:
                pass
            self._hook = 0


class RainbowBar(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(8)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        grad = QLinearGradient(0, 0, self.width(), 0)
        for pos, hx in ((0.0, "#ff0000"), (0.17, "#ffff00"), (0.33, "#00ff00"), (0.50, "#00ffff"), (0.67, "#0000ff"), (0.83, "#ff00ff"), (1.0, "#ff0000")):
            grad.setColorAt(pos, QColor(hx))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(grad)
        p.drawRoundedRect(QRectF(0, 0, self.width(), self.height()), 4, 4)
        p.end()


class WinSettingsDialog(QWidget):
    """Windows Settings window for Schedule, Philips Hue, Home Assistant, WLED, HyperHDR, and Smart TVs."""

    lan_done = pyqtSignal(list)
    status_sig = pyqtSignal(str)
    hue_zones_sig = pyqtSignal(object)
    ha_lights_sig = pyqtSignal(object)
    openrgb_sig = pyqtSignal(object)

    def __init__(self, engine: "LuxPaneWinEngine", on_saved) -> None:
        super().__init__()
        self.setWindowTitle("LuxPane Settings")
        self.setMinimumSize(540, 640)
        self._engine = engine
        self._on_saved = on_saved
        self._accessories = accessories.load_raw_config()
        self._tvs = tv_control.load_tv_configs()
        self._discovered: list[dict] = []

        self._apply_style()
        self._build_ui()
        self.lan_done.connect(self._on_lan_done)
        self.status_sig.connect(self._status_lbl.setText)
        self.hue_zones_sig.connect(self._on_hue_zones)
        self.ha_lights_sig.connect(self._on_ha_lights)
        self.openrgb_sig.connect(self._on_openrgb_scan)
        self._load_fields()

    def _apply_style(self) -> None:
        self.setStyleSheet(
            """
            QWidget { background-color: #151820; color: #e5e9f0; font-size: 13px; }
            QGroupBox { border: 1px solid #2e3442; border-radius: 8px; margin-top: 10px; padding: 12px 10px 10px 10px; font-weight: bold; color: #88c0d0; }
            QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; }
            QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QListWidget { background-color: #1f2430; color: #e5e9f0; border: 1px solid #3b4252; border-radius: 5px; padding: 4px 7px; }
            QPushButton { background-color: #262c3a; color: #e5e9f0; border: 1px solid #3b4252; border-radius: 5px; padding: 6px 12px; }
            QPushButton:hover { border-color: #88c0d0; }
            QPushButton#primaryBtn { background-color: #2563eb; border-color: #3b82f6; color: #ffffff; font-weight: bold; }
            QCheckBox { color: #e5e9f0; spacing: 6px; }
            """
        )

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        body = QWidget()
        layout = QVBoxLayout(body)

        # Schedule
        grp_s = QGroupBox("Display Brightness Schedule (Sunrise/Sunset or Custom)")
        fs = QFormLayout(grp_s)
        self._sched_en = QCheckBox("Enable automatic display dimming schedule")
        fs.addRow("", self._sched_en)
        self._scroll_target = QComboBox()
        self._scroll_target.addItem("All Active Monitors (Default)", "all")
        self._scroll_target.addItem("Monitor Containing Scrolled Tray Only", "widget_screen")
        fs.addRow("Tray Scroll Target:", self._scroll_target)
        self._scroll_rev = QCheckBox("Reverse tray scroll brightness direction")
        fs.addRow("", self._scroll_rev)
        self._sched_mode = QComboBox()
        self._sched_mode.addItem("Sunrise / Sunset (Local Solar)", "solar")
        self._sched_mode.addItem("Custom Times (HH:MM)", "custom")
        fs.addRow("Mode:", self._sched_mode)
        self._lat = QDoubleSpinBox()
        self._lat.setRange(-90.0, 90.0)
        self._lat.setDecimals(4)
        self._lon = QDoubleSpinBox()
        self._lon.setRange(-180.0, 180.0)
        self._lon.setDecimals(4)
        cr = QHBoxLayout()
        cr.addWidget(QLabel("Lat:"))
        cr.addWidget(self._lat)
        cr.addWidget(QLabel("Lon:"))
        cr.addWidget(self._lon)
        cw = QWidget()
        cw.setLayout(cr)
        fs.addRow("Coordinates:", cw)
        self._day_t = QLineEdit("07:00")
        self._night_t = QLineEdit("21:00")
        tr = QHBoxLayout()
        tr.addWidget(QLabel("Day:"))
        tr.addWidget(self._day_t)
        tr.addWidget(QLabel("Night:"))
        tr.addWidget(self._night_t)
        tw = QWidget()
        tw.setLayout(tr)
        fs.addRow("Custom Times:", tw)
        self._day_b = QSpinBox()
        self._day_b.setRange(0, 100)
        self._night_b = QSpinBox()
        self._night_b.setRange(0, 100)
        br = QHBoxLayout()
        br.addWidget(QLabel("Day %:"))
        br.addWidget(self._day_b)
        br.addWidget(QLabel("Night %:"))
        br.addWidget(self._night_b)
        bw = QWidget()
        bw.setLayout(br)
        fs.addRow("Brightness:", bw)
        self._warm_rgb = QCheckBox("Shift RGB to warm amber at night")
        fs.addRow("", self._warm_rgb)
        layout.addWidget(grp_s)

        # Philips Hue
        grp_h = QGroupBox("Philips Hue Bridge & Zone Control (CLIP v2)")
        fh = QFormLayout(grp_h)
        self._hue_ip = QLineEdit()
        self._hue_ip.setPlaceholderText("192.168.1.40")
        fh.addRow("Bridge IP:", self._hue_ip)
        hbr = QHBoxLayout()
        pb = QPushButton("Pair Bridge (Press Link Button)")
        pb.clicked.connect(self._pair_hue)
        zb = QPushButton("Load Zones")
        zb.clicked.connect(self._load_hue_zones)
        hbr.addWidget(pb)
        hbr.addWidget(zb)
        fh.addRow("", hbr)
        self._hue_combo = QComboBox()
        ahb = QPushButton("Add Zone")
        ahb.clicked.connect(self._add_hue_zone)
        zr = QHBoxLayout()
        zr.addWidget(self._hue_combo, 1)
        zr.addWidget(ahb)
        fh.addRow("Zone / Room:", zr)
        layout.addWidget(grp_h)

        # Home Assistant / MQTT / WLED / HyperHDR
        grp_a = QGroupBox("Home Assistant, MQTT, WLED & HyperHDR / Hyperion")
        av = QVBoxLayout(grp_a)
        scan_row = QHBoxLayout()
        sb = QPushButton("Scan LAN")
        sb.clicked.connect(self._scan_lan)
        adb = QPushButton("Add Discovered")
        adb.clicked.connect(self._add_discovered)
        scan_row.addWidget(sb)
        scan_row.addWidget(adb)
        scan_row.addStretch(1)
        av.addLayout(scan_row)
        self._disc_list = QListWidget()
        self._disc_list.setMaximumHeight(85)
        av.addWidget(self._disc_list)

        self._acc_list = QListWidget()
        self._acc_list.setMaximumHeight(95)
        av.addWidget(self._acc_list)

        af = QFormLayout()
        self._acc_type = QComboBox()
        self._acc_type.addItem("Home Assistant REST", "homeassistant_rest")
        self._acc_type.addItem("Home Assistant / ESPHome MQTT", "homeassistant_mqtt")
        self._acc_type.addItem("WLED", "wled")
        self._acc_type.addItem("HyperHDR / Hyperion / HyperK", "hyperhdr")
        self._acc_type.addItem("Vobot Mini Dock (UDP :19520)", "vobot_mini_dock")
        af.addRow("Type:", self._acc_type)
        self._acc_name = QLineEdit()
        af.addRow("Name:", self._acc_name)
        self._acc_host = QLineEdit()
        self._acc_host.setPlaceholderText("192.168.1.50 or http://homeassistant.local:8123")
        af.addRow("Host / URL:", self._acc_host)
        self._acc_entity = QLineEdit()
        self._acc_entity.setPlaceholderText("light.desk_lamp or MQTT topic")
        af.addRow("Entity / Topic:", self._acc_entity)
        self._acc_token = QLineEdit()
        self._acc_token.setEchoMode(QLineEdit.EchoMode.Password)
        af.addRow("Token / Password:", self._acc_token)
        self._ha_picker = QComboBox()
        self._ha_picker.currentIndexChanged.connect(self._on_ha_picked)
        hfb = QPushButton("Fetch HA Lights")
        hfb.clicked.connect(self._fetch_ha_lights)
        har = QHBoxLayout()
        har.addWidget(hfb)
        har.addWidget(self._ha_picker, 1)
        af.addRow("HA Quick Picker:", har)
        av.addLayout(af)
        ab = QHBoxLayout()
        b1 = QPushButton("Add Accessory")
        b1.clicked.connect(self._add_acc)
        b2 = QPushButton("Remove Selected")
        b2.clicked.connect(self._rm_acc)
        ab.addWidget(b1)
        ab.addWidget(b2)
        ab.addStretch(1)
        av.addLayout(ab)
        layout.addWidget(grp_a)

        # Smart TVs
        grp_t = QGroupBox("Smart TVs (LG webOS SSAP / Samsung Tizen)")
        tvv = QVBoxLayout(grp_t)
        self._tv_list = QListWidget()
        self._tv_list.setMaximumHeight(75)
        tvv.addWidget(self._tv_list)
        tf = QFormLayout()
        self._tv_type = QComboBox()
        self._tv_type.addItem("LG webOS TV (SSAP)", "lg_webos")
        self._tv_type.addItem("Samsung Smart TV (Tizen)", "samsung_tizen")
        tf.addRow("Platform:", self._tv_type)
        self._tv_ip = QLineEdit()
        self._tv_ip.setPlaceholderText("192.168.1.80")
        tf.addRow("LAN IP:", self._tv_ip)
        tvv.addLayout(tf)
        tb = QHBoxLayout()
        t1 = QPushButton("Add TV")
        t1.clicked.connect(self._add_tv)
        t2 = QPushButton("Pair TV")
        t2.clicked.connect(self._pair_tv)
        t_wol = QPushButton("Wake TV (WoL)")
        t_wol.setToolTip("Send Wake-on-LAN magic packet to the TV's MAC address (resolved from IP/ARP)")
        t_wol.clicked.connect(self._wake_tv)
        t_svc = QPushButton("Open LG Service Menu")
        t_svc.setToolTip("Open LG webOS InStart Service Menu over LAN via SSAP (default PIN: 0413)")
        t_svc.clicked.connect(self._open_lg_service_menu)
        t3 = QPushButton("Remove Selected")
        t3.clicked.connect(self._rm_tv)
        tb.addWidget(t1)
        tb.addWidget(t2)
        tb.addWidget(t_wol)
        tb.addWidget(t_svc)
        tb.addWidget(t3)
        tb.addStretch(1)
        tvv.addLayout(tb)
        layout.addWidget(grp_t)

        # Auto-Profiles (#1)
        grp_ap = QGroupBox("Per-App, Fullscreen && HDR Auto-Profiles")
        apf = QFormLayout(grp_ap)
        self._ap_en = QCheckBox("Enable automatic per-app, fullscreen && HDR profiles")
        apf.addRow("", self._ap_en)
        self._ap_hdr = QCheckBox("Detect Windows HDR && apply D65 6500K OLED bias light")
        apf.addRow("", self._ap_hdr)
        self._ap_fs = QComboBox()
        for lbl, val in (("None", ""), ("Ambient Mode", "ambient"), ("Night", "night"), ("Dark", "dark"), ("Focus", "focus")):
            self._ap_fs.addItem(lbl, val)
        apf.addRow("Fullscreen Action:", self._ap_fs)
        layout.addWidget(grp_ap)

        # OLED Care & TV Power Sync (#4)
        grp_oc = QGroupBox("OLED Care && Smart TV Wake/Sleep Sync")
        ocf = QFormLayout(grp_oc)
        self._oc_en = QCheckBox("Enable OLED Idle Dimmer / Blackout")
        ocf.addRow("", self._oc_en)
        oc_row = QHBoxLayout()
        self._oc_min = QSpinBox()
        self._oc_min.setRange(1, 120)
        self._oc_min.setSuffix(" min")
        self._oc_bri = QSpinBox()
        self._oc_bri.setRange(0, 50)
        self._oc_bri.setSuffix("%")
        oc_row.addWidget(QLabel("After:"))
        oc_row.addWidget(self._oc_min)
        oc_row.addWidget(QLabel("Dim To:"))
        oc_row.addWidget(self._oc_bri)
        ocf.addRow("Idle Dimmer:", oc_row)
        self._oc_tv = QCheckBox("Auto Wake (WoL + SSAP) && Sleep paired Smart TVs with PC Lock")
        ocf.addRow("", self._oc_tv)
        layout.addWidget(grp_oc)

        # Home Assistant Two-Way MQTT Discovery (#6)
        grp_hb = QGroupBox("Home Assistant Two-Way MQTT Discovery")
        hbf = QFormLayout(grp_hb)
        self._hb_en = QCheckBox("Expose monitors, RGB, keyboard && scenes to Home Assistant")
        hbf.addRow("", self._hb_en)
        self._hb_host = QLineEdit()
        self._hb_host.setPlaceholderText("192.168.1.20")
        hbf.addRow("MQTT Broker Host:", self._hb_host)
        self._hb_user = QLineEdit()
        self._hb_user.setPlaceholderText("MQTT Username (optional)")
        hbf.addRow("MQTT Username:", self._hb_user)
        self._hb_pass = QLineEdit()
        self._hb_pass.setEchoMode(QLineEdit.EchoMode.Password)
        self._hb_pass.setPlaceholderText("MQTT Password (optional)")
        hbf.addRow("MQTT Password:", self._hb_pass)
        layout.addWidget(grp_hb)

        # PC Hardware & Peripherals RGB (RAM, GPU, Fans, Mice, Microphones via OpenRGB SDK)
        grp_pc = QGroupBox("PC Hardware && Peripherals RGB (RAM, GPU, Fans, Mice, Microphones)")
        pcv = QVBoxLayout(grp_pc)
        pcf = QFormLayout()
        self._pc_en = QCheckBox("Enable PC Hardware && Peripherals RGB Sync (OpenRGB SDK Server)")
        pcf.addRow("", self._pc_en)
        pc_r = QHBoxLayout()
        self._pc_host = QLineEdit("127.0.0.1")
        self._pc_port = QSpinBox()
        self._pc_port.setRange(1, 65535)
        self._pc_port.setValue(6742)
        self._pc_bri = QSpinBox()
        self._pc_bri.setRange(5, 100)
        self._pc_bri.setValue(85)
        self._pc_bri.setSuffix("%")
        pc_scan = QPushButton("Scan OpenRGB Devices")
        pc_scan.clicked.connect(self._scan_openrgb)
        pc_r.addWidget(self._pc_host, 1)
        pc_r.addWidget(self._pc_port)
        pc_r.addWidget(self._pc_bri)
        pc_r.addWidget(pc_scan)
        pcf.addRow("OpenRGB SDK:", pc_r)
        pcv.addLayout(pcf)
        c1 = QHBoxLayout()
        self._pc_ram = QCheckBox("RAM")
        self._pc_gpu = QCheckBox("GPU")
        self._pc_fans = QCheckBox("Fans / Coolers / Mobo / Case")
        c1.addWidget(self._pc_ram)
        c1.addWidget(self._pc_gpu)
        c1.addWidget(self._pc_fans)
        c1.addStretch(1)
        pcv.addLayout(c1)
        c2 = QHBoxLayout()
        self._pc_mice = QCheckBox("Mice && Mats")
        self._pc_audio = QCheckBox("Microphones / Headsets")
        self._pc_kbd = QCheckBox("Keyboards")
        self._pc_other = QCheckBox("Other")
        c2.addWidget(self._pc_mice)
        c2.addWidget(self._pc_audio)
        c2.addWidget(self._pc_kbd)
        c2.addWidget(self._pc_other)
        c2.addStretch(1)
        pcv.addLayout(c2)
        self._pc_list = QListWidget()
        self._pc_list.setMaximumHeight(72)
        pcv.addWidget(self._pc_list)
        layout.addWidget(grp_pc)

        # About & Help
        grp_about = QGroupBox("About && Help")
        abv = QVBoxLayout(grp_about)
        about_lbl = QLabel(
            "LuxPane unifies DDC/CI monitor brightness, monitor bias RGB, QMK keyboards, Smart TVs, "
            "and LAN/smart-home lighting locally with zero cloud accounts. "
            "Tip: Use Accessories -> Home Assistant REST to control HA lights from LuxPane, or "
            "Two-Way MQTT Discovery above to expose this PC into Home Assistant."
        )
        about_lbl.setWordWrap(True)
        abv.addWidget(about_lbl)
        about_links = QHBoxLayout()
        web_btn = QPushButton("Project Webpage (16bit.io)")
        web_btn.setToolTip("Open https://16bit.io/luxpane in your browser")
        web_btn.clicked.connect(lambda: webbrowser.open("https://16bit.io/luxpane"))
        gh_btn = QPushButton("GitHub Repository")
        gh_btn.setToolTip("Open https://github.com/cmorche/luxpane in your browser")
        gh_btn.clicked.connect(lambda: webbrowser.open("https://github.com/cmorche/luxpane"))
        about_links.addWidget(web_btn)
        about_links.addWidget(gh_btn)
        about_links.addStretch(1)
        abv.addLayout(about_links)
        layout.addWidget(grp_about)

        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        bar = QHBoxLayout()
        self._status_lbl = QLabel("")
        save_btn = QPushButton("Save & Apply")
        save_btn.setObjectName("primaryBtn")
        save_btn.setToolTip("Save settings and apply them immediately")
        save_btn.clicked.connect(self._save)
        close_btn = QPushButton("Close")
        close_btn.setToolTip("Close the settings dialog")
        close_btn.clicked.connect(self.close)
        bar.addWidget(self._status_lbl, 1)
        bar.addWidget(save_btn)
        bar.addWidget(close_btn)
        outer.addLayout(bar)

    def _load_fields(self) -> None:
        sc = self._engine.schedule
        self._sched_en.setChecked(bool(sc.get("enabled", False)))
        s_tidx = self._scroll_target.findData(self._engine.scroll_target)
        if s_tidx >= 0:
            self._scroll_target.setCurrentIndex(s_tidx)
        self._scroll_rev.setChecked(bool(self._engine.scroll_reverse))
        idx = self._sched_mode.findData(sc.get("mode", "solar"))
        if idx >= 0:
            self._sched_mode.setCurrentIndex(idx)
        self._lat.setValue(float(sc.get("latitude", 40.7128)))
        self._lon.setValue(float(sc.get("longitude", -74.0060)))
        self._day_t.setText(str(sc.get("day_time", "07:00")))
        self._night_t.setText(str(sc.get("night_time", "21:00")))
        self._day_b.setValue(int(sc.get("day_brightness", 75)))
        self._night_b.setValue(int(sc.get("night_brightness", 30)))
        self._warm_rgb.setChecked(bool(sc.get("warm_rgb_at_night", False)))
        ap = self._engine.auto_profiles_cfg
        self._ap_en.setChecked(bool(ap.get("enabled", False)))
        self._ap_hdr.setChecked(bool(ap.get("hdr_auto_enabled", True)))
        fidx = self._ap_fs.findData(str(ap.get("fullscreen_scene", "")))
        if fidx >= 0:
            self._ap_fs.setCurrentIndex(fidx)
        oc = self._engine.oled_care_cfg
        self._oc_en.setChecked(bool(oc.get("idle_enabled", False)))
        self._oc_min.setValue(int(oc.get("idle_minutes", 5)))
        self._oc_bri.setValue(int(oc.get("idle_brightness", 5)))
        self._oc_tv.setChecked(bool(oc.get("tv_power_sync", False)))
        hb = self._engine.ha_bridge_cfg
        self._hb_en.setChecked(bool(hb.get("enabled", False)))
        self._hb_host.setText(str(hb.get("host", "")))
        self._hb_user.setText(str(hb.get("username", "")))
        self._hb_pass.setText(str(hb.get("password", "")))
        pc = self._engine.pc_rgb_cfg
        self._pc_en.setChecked(bool(pc.get("enabled", False)))
        self._pc_host.setText(str(pc.get("host", "127.0.0.1")))
        self._pc_port.setValue(int(pc.get("port", 6742)))
        self._pc_bri.setValue(int(round(float(pc.get("brightness", 0.85)) * 100)))
        cats = pc.get("categories") or {}
        self._pc_ram.setChecked(bool(cats.get("ram", True)))
        self._pc_gpu.setChecked(bool(cats.get("gpu", True)))
        self._pc_fans.setChecked(bool(cats.get("fans_case", True)))
        self._pc_mice.setChecked(bool(cats.get("mice", True)))
        self._pc_audio.setChecked(bool(cats.get("audio_mic", True)))
        self._pc_kbd.setChecked(bool(cats.get("keyboards", False)))
        self._pc_other.setChecked(bool(cats.get("other", True)))
        self._refresh_lists()

    def _refresh_lists(self) -> None:
        self._acc_list.clear()
        for a in self._accessories:
            state = "[ENABLED]" if a.get("enabled", True) else "[DISABLED]"
            self._acc_list.addItem(f"{state} {a.get('name', a.get('id'))} [{a.get('type')}] - {a.get('host') or a.get('url', '')}")
        self._tv_list.clear()
        for t in self._tvs:
            state = "[ENABLED]" if t.get("enabled", True) else "[DISABLED]"
            mac_s = f" [MAC: {t['mac']}]" if t.get("mac") else ""
            self._tv_list.addItem(f"{state} {t.get('name', t.get('id'))} [{t.get('type')}] - {t.get('host', '')}{mac_s}")

    def _scan_lan(self) -> None:
        self._status_lbl.setText("Scanning LAN...")
        threading.Thread(target=lambda: self.lan_done.emit(accessories.discover_lan_devices()), daemon=True).start()

    def _on_lan_done(self, items: list) -> None:
        self._discovered = items
        self._disc_list.clear()
        for d in items:
            self._disc_list.addItem(f"{d.get('name')} [{d.get('type')}] - {d.get('detail', '')}")
        self._status_lbl.setText(f"Found {len(items)} device(s)")

    def _add_discovered(self) -> None:
        row = self._disc_list.currentRow()
        if not (0 <= row < len(self._discovered)):
            return
        d = self._discovered[row]
        kind = d.get("type", "")
        if kind == "philips_hue":
            self._hue_ip.setText(str(d.get("host", "")))
            self._status_lbl.setText("Filled Hue Bridge IP -- press link button and click Pair Bridge")
        elif kind in ("lg_webos", "samsung_tizen"):
            self._tvs.append({"id": d["id"], "name": d["name"], "type": kind, "host": d["host"], "enabled": True})
            self._refresh_lists()
        else:
            self._accessories.append({"id": d["id"], "name": d["name"], "type": kind, "enabled": True, "host": d.get("host", ""), "port": int(d.get("port", 8090)), "sync": True, "power": True, "brightness": 0.8})
            self._refresh_lists()

    def _pair_hue(self) -> None:
        ip = self._hue_ip.text().strip()
        if not ip:
            return
        self._status_lbl.setText(f"Pairing with Hue Bridge {ip}...")
        threading.Thread(target=lambda: self.status_sig.emit(philips_hue.PhilipsHueBridge(ip).pair()[1]), daemon=True).start()

    def _load_hue_zones(self) -> None:
        ip = self._hue_ip.text().strip()
        if not ip:
            return
        def worker():
            try:
                self.hue_zones_sig.emit(philips_hue.PhilipsHueBridge(ip).list_zones())
            except Exception as exc:
                self.hue_zones_sig.emit({"error": str(exc)})
        threading.Thread(target=worker, daemon=True).start()

    def _on_hue_zones(self, data: object) -> None:
        if isinstance(data, dict) and data.get("error"):
            self._status_lbl.setText(f"Hue error: {data['error']}")
            return
        zones = data if isinstance(data, list) else []
        self._hue_combo.clear()
        for z in zones:
            self._hue_combo.addItem(str(z.get("name", z.get("id"))), z)
        self._status_lbl.setText(f"Loaded {len(zones)} Hue Zone(s)")

    def _add_hue_zone(self) -> None:
        z = self._hue_combo.currentData()
        if not isinstance(z, dict):
            return
        self._accessories.append({"id": z["id"], "name": f"Hue: {z['name']}", "type": "philips_hue", "enabled": True, "host": z["bridge_ip"], "grouped_light_id": z["grouped_light_id"], "sync": True, "power": True, "brightness": 0.8})
        self._refresh_lists()

    def _fetch_ha_lights(self) -> None:
        url = self._acc_host.text().strip()
        tok = self._acc_token.text().strip()
        if not url or not tok:
            self._status_lbl.setText("Enter Home Assistant URL and Token first")
            return
        self._status_lbl.setText("Querying Home Assistant /api/states...")
        def worker():
            try:
                self.ha_lights_sig.emit(accessories.fetch_homeassistant_lights(url, tok))
            except Exception as exc:
                self.ha_lights_sig.emit({"error": str(exc)})
        threading.Thread(target=worker, daemon=True).start()

    def _on_ha_lights(self, data: object) -> None:
        if isinstance(data, dict) and data.get("error"):
            self._status_lbl.setText(f"HA error: {data['error']}")
            return
        lights = data if isinstance(data, list) else []
        self._ha_picker.blockSignals(True)
        self._ha_picker.clear()
        for it in lights:
            self._ha_picker.addItem(f"{it['name']} ({it['entity_id']})", it)
        self._ha_picker.blockSignals(False)
        if lights:
            self._on_ha_picked(0)
        self._status_lbl.setText(f"Loaded {len(lights)} Home Assistant light(s)")

    def _on_ha_picked(self, idx: int) -> None:
        it = self._ha_picker.itemData(idx)
        if isinstance(it, dict):
            self._acc_entity.setText(it["entity_id"])
            self._acc_name.setText(it["name"])
            if it.get("url"):
                self._acc_host.setText(it["url"])

    def _add_acc(self) -> None:
        kind = str(self._acc_type.currentData())
        host = self._acc_host.text().strip()
        if not host:
            return
        name = self._acc_name.text().strip() or f"{kind} ({host})"
        item: dict[str, Any] = {"id": f"{kind}_{len(self._accessories) + 1}", "name": name, "type": kind, "enabled": True, "sync": True, "power": True, "brightness": 0.8}
        if kind == "homeassistant_rest":
            item["url"] = host if host.startswith(("http://", "https://")) else f"http://{host}:8123"
            item["entity_id"] = self._acc_entity.text().strip()
            item["token"] = self._acc_token.text().strip()
        elif kind == "homeassistant_mqtt":
            item["host"] = host
            item["port"] = 1883
            item["topic"] = self._acc_entity.text().strip()
            item["password"] = self._acc_token.text().strip()
        elif kind == "wled":
            item["host"] = host
        elif kind == "hyperhdr":
            item["host"] = host
            item["port"] = 8090
            item["token"] = self._acc_token.text().strip()
        elif kind == "vobot_mini_dock":
            item["host"] = host
            item["port"] = 19520
        self._accessories.append(item)
        self._refresh_lists()

    def _rm_acc(self) -> None:
        row = self._acc_list.currentRow()
        if 0 <= row < len(self._accessories):
            self._accessories.pop(row)
            self._refresh_lists()

    def _add_tv(self) -> None:
        ip = self._tv_ip.text().strip()
        if not ip:
            return
        kind = str(self._tv_type.currentData())
        self._tvs.append({"id": f"tv_{kind}_{ip.replace('.', '_')}", "name": f"{kind} ({ip})", "type": kind, "host": ip, "enabled": True})
        self._refresh_lists()

    def _pair_tv(self) -> None:
        ip = self._tv_ip.text().strip()
        kind = str(self._tv_type.currentData())
        if not ip:
            return
        self._status_lbl.setText(f"Pairing with TV {ip} -- accept on TV screen...")
        def worker():
            try:
                tv = tv_control.LGWebOSTV(ip) if kind == "lg_webos" else tv_control.SamsungTizenTV(ip)
                self.status_sig.emit(tv.pair())
            except Exception as exc:
                self.status_sig.emit(f"TV error: {exc}")
        threading.Thread(target=worker, daemon=True).start()

    def _wake_tv(self) -> None:
        ip = self._tv_ip.text().strip()
        mac = ""
        row = self._tv_list.currentRow()
        if not ip and 0 <= row < len(self._tvs):
            ip = str(self._tvs[row].get("host", ""))
            mac = str(self._tvs[row].get("mac", ""))
        elif 0 <= row < len(self._tvs) and str(self._tvs[row].get("host", "")) == ip:
            mac = str(self._tvs[row].get("mac", ""))
        if not ip:
            self._status_lbl.setText("Enter or select a TV IP first")
            return
        self._status_lbl.setText(f"Sending Wake-on-LAN packet for {ip}...")
        threading.Thread(
            target=lambda: self.status_sig.emit(tv_control.wake_tv_wol(ip, mac, try_ssap_screen_on=True)[1]),
            daemon=True,
        ).start()

    def _open_lg_service_menu(self) -> None:
        ip = self._tv_ip.text().strip()
        kind = str(self._tv_type.currentData())
        row = self._tv_list.currentRow()
        if not ip and 0 <= row < len(self._tvs):
            ip = str(self._tvs[row].get("host", ""))
            kind = str(self._tvs[row].get("type", "lg_webos"))
        if not ip:
            self._status_lbl.setText("Enter or select an LG webOS TV IP first")
            return
        if kind != "lg_webos":
            self._status_lbl.setText("Service menu shortcut is supported for LG webOS TVs only")
            return
        self._status_lbl.setText(f"Sending InStart Service Menu command to {ip}...")
        def worker():
            try:
                self.status_sig.emit(tv_control.LGWebOSTV(ip).open_service_menu("inStart"))
            except Exception as exc:
                self.status_sig.emit(f"Service menu error: {exc}")
        threading.Thread(target=worker, daemon=True).start()

    def _rm_tv(self) -> None:
        row = self._tv_list.currentRow()
        if 0 <= row < len(self._tvs):
            self._tvs.pop(row)
            self._refresh_lists()

    def _scan_openrgb(self) -> None:
        host = self._pc_host.text().strip() or "127.0.0.1"
        port = int(self._pc_port.value())
        self._status_lbl.setText(f"Scanning OpenRGB SDK at {host}:{port}...")
        threading.Thread(
            target=lambda: self.openrgb_sig.emit(openrgb_sdk.probe_openrgb_devices(host, port)),
            daemon=True,
        ).start()

    def _on_openrgb_scan(self, data: object) -> None:
        if not isinstance(data, tuple) or len(data) != 3:
            return
        _ok, devs, msg = data
        self._pc_list.clear()
        for d in devs:
            self._pc_list.addItem(f"[{d.get('type_label', 'Device')}] {d.get('name')} ({d.get('leds', 0)} LEDs)")
        self._status_lbl.setText(str(msg))

    def _save(self) -> None:
        self._engine.scroll_target = str(self._scroll_target.currentData())
        self._engine.scroll_reverse = self._scroll_rev.isChecked()
        self._engine.schedule.update(
            {
                "enabled": self._sched_en.isChecked(),
                "mode": str(self._sched_mode.currentData()),
                "latitude": float(self._lat.value()),
                "longitude": float(self._lon.value()),
                "day_time": self._day_t.text().strip(),
                "night_time": self._night_t.text().strip(),
                "day_brightness": int(self._day_b.value()),
                "night_brightness": int(self._night_b.value()),
                "warm_rgb_at_night": self._warm_rgb.isChecked(),
            }
        )
        accessories.save_raw_config(self._accessories)
        tv_control.save_tv_configs(self._tvs)
        self._engine.auto_profiles_cfg.update(
            {
                "enabled": self._ap_en.isChecked(),
                "hdr_auto_enabled": self._ap_hdr.isChecked(),
                "hdr_bias_d65": self._ap_hdr.isChecked(),
                "fullscreen_scene": str(self._ap_fs.currentData()),
            }
        )
        self._engine.oled_care_cfg.update(
            {
                "idle_enabled": self._oc_en.isChecked(),
                "idle_minutes": int(self._oc_min.value()),
                "idle_brightness": int(self._oc_bri.value()),
                "tv_power_sync": self._oc_tv.isChecked(),
            }
        )
        self._engine.ha_bridge_cfg.update(
            {
                "enabled": self._hb_en.isChecked(),
                "host": self._hb_host.text().strip(),
                "username": self._hb_user.text().strip(),
                "password": self._hb_pass.text(),
            }
        )
        self._engine.pc_rgb_cfg.update(
            {
                "enabled": self._pc_en.isChecked(),
                "host": self._pc_host.text().strip() or "127.0.0.1",
                "port": int(self._pc_port.value()),
                "brightness": round(self._pc_bri.value() / 100.0, 2),
                "categories": {
                    "ram": self._pc_ram.isChecked(),
                    "gpu": self._pc_gpu.isChecked(),
                    "fans_case": self._pc_fans.isChecked(),
                    "mice": self._pc_mice.isChecked(),
                    "audio_mic": self._pc_audio.isChecked(),
                    "keyboards": self._pc_kbd.isChecked(),
                    "other": self._pc_other.isChecked(),
                },
            }
        )
        self._engine.apply_automation_configs()
        self._engine.accessories.reload()
        self._engine.save_state()
        self._on_saved()
        self._status_lbl.setText("Saved and applied.")


class LuxPaneWinEngine:
    """In-process hardware & lighting engine for Windows (no D-Bus needed)."""

    def __init__(self) -> None:
        self.power = True
        self.hue = 190.0
        self.sat = 0.85
        self.bri = 0.78
        self.fading = False
        self.ambient = False
        self.period = 20.0
        self.kbd_power = True
        self.sync_kbd = True
        self.kbd_hue = 25.0
        self.kbd_bri = 0.65
        self.auto_off_lock = True
        self.scroll_reverse = False
        self.scroll_target = "all"
        self.locked = False
        self.active_scene = ""
        self.schedule = dict(schedule_solar.DEFAULT_SCHEDULE)
        self.auto_profiles_cfg = auto_profiles.merge_auto_profiles_config(None)
        self.oled_care_cfg = oled_care.merge_oled_care_config(None)
        self.ha_bridge_cfg = ha_mqtt_bridge.merge_ha_bridge_config(None)
        self.pc_rgb_cfg = openrgb_sdk.merge_pc_rgb_config(None)

        self.lg = win_hid.WinLGRGBDevice()
        self.kbd = win_hid.WinQMKKeyboard()
        self.accessories = accessories.AccessoryManager()
        self.pc_rgb = openrgb_sdk.OpenRGBHardwareSync()
        self.displays: list[dict[str, Any]] = []
        self._mode_active = False
        self._kbd_solid = False
        self._smooth_rgb = [0.0, 0.0, 0.0]
        self._auto_profiles_ctrl: auto_profiles.AutoProfileController | None = None
        self._oled_care_mgr: oled_care.OledCareManager | None = None
        self._ha_bridge: ha_mqtt_bridge.HomeAssistantMqttBridge | None = None
        self._load_state()

    def apply_automation_configs(self) -> None:
        if self._auto_profiles_ctrl is not None:
            self._auto_profiles_ctrl.configure(self.auto_profiles_cfg)
        if self._oled_care_mgr is not None:
            self._oled_care_mgr.configure(self.oled_care_cfg)
        if self._ha_bridge is not None:
            self._ha_bridge.configure(self.ha_bridge_cfg)
        self.pc_rgb.configure(self.pc_rgb_cfg)

    def _load_state(self) -> None:
        try:
            if STATE_FILE.exists():
                d = json.loads(STATE_FILE.read_text(encoding="utf-8"))
                self.power = bool(d.get("power", True))
                self.hue = float(d.get("hue", 190.0)) % 360.0
                self.sat = max(0.0, min(1.0, float(d.get("sat", 0.85))))
                self.bri = max(0.0, min(1.0, float(d.get("bri", 0.78))))
                self.kbd_power = bool(d.get("kbd_power", True))
                self.sync_kbd = bool(d.get("sync_kbd", True))
                self.kbd_hue = float(d.get("kbd_hue", 25.0)) % 360.0
                self.kbd_bri = max(0.0, min(1.0, float(d.get("kbd_bri", 0.65))))
                self.auto_off_lock = bool(d.get("auto_off_lock", True))
                self.scroll_reverse = bool(d.get("scroll_reverse", False))
                self.scroll_target = str(d.get("scroll_target", "all"))
                if isinstance(d.get("schedule"), dict):
                    self.schedule.update(d["schedule"])
                if isinstance(d.get("auto_profiles"), dict):
                    self.auto_profiles_cfg = auto_profiles.merge_auto_profiles_config(d["auto_profiles"])
                if isinstance(d.get("oled_care"), dict):
                    self.oled_care_cfg = oled_care.merge_oled_care_config(d["oled_care"])
                if isinstance(d.get("ha_bridge"), dict):
                    self.ha_bridge_cfg = ha_mqtt_bridge.merge_ha_bridge_config(d["ha_bridge"])
                if isinstance(d.get("pc_rgb"), dict):
                    self.pc_rgb_cfg = openrgb_sdk.merge_pc_rgb_config(d["pc_rgb"])
        except Exception:
            pass

    def save_state(self) -> None:
        try:
            STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            tmp = STATE_FILE.with_suffix(".json.tmp")
            tmp.write_text(
                json.dumps(
                    {
                        "power": self.power,
                        "hue": round(self.hue, 1),
                        "sat": round(self.sat, 3),
                        "bri": round(self.bri, 3),
                        "kbd_power": self.kbd_power,
                        "sync_kbd": self.sync_kbd,
                        "kbd_hue": round(self.kbd_hue, 1),
                        "kbd_bri": round(self.kbd_bri, 3),
                        "auto_off_lock": self.auto_off_lock,
                        "scroll_reverse": self.scroll_reverse,
                        "scroll_target": self.scroll_target,
                        "schedule": self.schedule,
                        "auto_profiles": self.auto_profiles_cfg,
                        "oled_care": self.oled_care_cfg,
                        "ha_bridge": self.ha_bridge_cfg,
                        "pc_rgb": self.pc_rgb_cfg,
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            os.replace(tmp, STATE_FILE)
        except Exception:
            pass

    def apply_rgb(self, force: bool = False) -> None:
        blackout = self.locked and self.auto_off_lock
        lg_on = self.power and not blackout
        rgb = hsv_to_rgb(self.hue, self.sat, self.bri)
        if lg_on:
            if force or not self._mode_active:
                self.lg.send_cmd(lg_rgb.CONTROL_COMMANDS["on"])
                self._mode_active = self.lg.send_cmd(lg_rgb.CONTROL_COMMANDS["color1"])
            if self._mode_active:
                self.lg.set_slot_rgb(1, *rgb)
        else:
            self._mode_active = False
            self.lg.send_cmd(lg_rgb.CONTROL_COMMANDS["off"])

        self.accessories.sync_all_rgb(lg_on, *rgb)
        self.pc_rgb.sync_rgb(lg_on, *rgb)

        kbd_on = self.kbd_power and not blackout
        if kbd_on:
            kh = self.hue if self.sync_kbd else self.kbd_hue
            ks = lg_rgb.log_saturation(self.sat if self.sync_kbd else 1.0)
            self.kbd.set_hsv(kh, ks, self.kbd_bri, ensure_solid=(force or not self._kbd_solid))
            self._kbd_solid = True
        else:
            self._kbd_solid = False
            self.kbd.set_off()

    def sample_screen_ambient(self) -> None:
        """Capture primary screen via PyQt6, downscale to 32x18, and update smooth ambient color."""
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        pix = screen.grabWindow(0)
        img = pix.toImage().scaled(32, 18).convertToFormat(QImage.Format.Format_RGB888)
        ptr = img.bits()
        ptr.setsize(img.sizeInBytes())
        raw = bytes(ptr)
        # Saturation-weighted average
        tr = tg = tb = tw = 0.0
        for i in range(0, len(raw) - 2, 3):
            r, g, b = raw[i] / 255.0, raw[i + 1] / 255.0, raw[i + 2] / 255.0
            mx, mn = max(r, g, b), min(r, g, b)
            if mx < 0.06:
                continue
            sat = (mx - mn) / mx if mx > 0 else 0.0
            w = 0.15 + sat * sat * 1.85 + mx * 0.25
            tr += r * w
            tg += g * w
            tb += b * w
            tw += w
        if tw <= 1e-6:
            return
        sr, sg, sb = tr / tw, tg / tw, tb / tw
        self._smooth_rgb[0] += (sr - self._smooth_rgb[0]) * 0.25
        self._smooth_rgb[1] += (sg - self._smooth_rgb[1]) * 0.25
        self._smooth_rgb[2] += (sb - self._smooth_rgb[2]) * 0.25
        h, s, _v = colorsys.rgb_to_hsv(*self._smooth_rgb)
        self.hue = h * 360.0
        s_t = min(1.0, s * 1.1)
        self.sat = max(0.0, min(1.0, (21.0 ** s_t - 1.0) / 20.0))
        self.apply_rgb(force=False)


class WindowsFlyoutWindow(QWidget):
    """Frameless dark Windows 11 Twinkle Tray-style flyout anchored above the taskbar."""

    def __init__(self, engine: LuxPaneWinEngine, on_visual_changed, open_settings_cb) -> None:
        super().__init__(None, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        self.engine = engine
        self._on_visual = on_visual_changed
        self._open_settings = open_settings_cb
        self._syncing = False
        self.setObjectName("LuxPaneWinFlyout")
        self.setFixedWidth(360)
        self._apply_style()
        self._build_ui()
        self.refresh_ui()

    def _apply_style(self) -> None:
        self.setStyleSheet(
            """
            QWidget#LuxPaneWinFlyout { background-color: #181a20; color: #e5e9f0; border: 1px solid #323846; border-radius: 10px; font-size: 13px; }
            QLabel { color: #e5e9f0; }
            QLabel[muted="true"] { color: #9aa3b2; font-size: 12px; }
            QCheckBox { color: #e5e9f0; spacing: 6px; }
            QPushButton { background-color: #262b36; color: #e5e9f0; border: 1px solid #3b4252; border-radius: 5px; padding: 5px 8px; }
            QPushButton:hover { border-color: #88c0d0; }
            QFrame[line="true"] { background-color: #2d3340; max-height: 1px; }
            """
        )

    def _sep(self) -> QFrame:
        f = QFrame(self)
        f.setProperty("line", True)
        f.setFrameShape(QFrame.Shape.HLine)
        return f

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(8)

        # Scenes
        sr = QHBoxLayout()
        for sid, sc in SCENES.items():
            b = QPushButton(sc["label"])
            b.clicked.connect(lambda _c=False, s=sid: self._apply_scene(s))
            sr.addWidget(b)
        root.addLayout(sr)

        # Display RGB header
        hdr = QHBoxLayout()
        self._dot = QLabel()
        self._dot.setFixedSize(14, 14)
        self._hex_lbl = QLabel("#00A5C7")
        self._hex_lbl.setStyleSheet("font-weight: bold;")
        self._pwr_chk = QCheckBox("On")
        self._pwr_chk.toggled.connect(self._on_power)
        hdr.addWidget(self._dot)
        hdr.addWidget(QLabel("Hexagon RGB"))
        hdr.addStretch(1)
        hdr.addWidget(self._hex_lbl)
        hdr.addWidget(self._pwr_chk)
        root.addLayout(hdr)

        root.addWidget(RainbowBar(self))
        self._hue_sl = QSlider(Qt.Orientation.Horizontal)
        self._hue_sl.setRange(0, 359)
        self._hue_sl.valueChanged.connect(self._on_hsv)
        root.addWidget(self._hue_sl)

        self._bri_sl = QSlider(Qt.Orientation.Horizontal)
        self._bri_sl.setRange(2, 100)
        self._bri_sl.valueChanged.connect(self._on_hsv)
        root.addWidget(self._bri_sl)

        self._sat_sl = QSlider(Qt.Orientation.Horizontal)
        self._sat_sl.setRange(0, 100)
        self._sat_sl.valueChanged.connect(self._on_hsv)
        root.addWidget(self._sat_sl)

        sw = QHBoxLayout()
        for h_v, s_v, hx in SWATCHES:
            b = QPushButton("")
            b.setFixedHeight(20)
            b.setStyleSheet(f"background-color: {hx}; border: 1px solid #4c566a; border-radius: 4px;")
            b.clicked.connect(lambda _c=False, hh=h_v, ss=s_v: self._swatch(hh, ss))
            sw.addWidget(b)
        root.addLayout(sw)

        mr = QHBoxLayout()
        self._fade_chk = QCheckBox("Spectrum Fade")
        self._fade_chk.toggled.connect(self._on_fade)
        self._amb_chk = QCheckBox("Ambient Screen")
        self._amb_chk.toggled.connect(self._on_ambient)
        mr.addWidget(self._fade_chk)
        mr.addWidget(self._amb_chk)
        root.addLayout(mr)

        # QMK Keyboard
        root.addWidget(self._sep())
        kh = QHBoxLayout()
        self._kbd_lbl = QLabel("QMK Keyboard")
        self._kbd_lbl.setStyleSheet("font-weight: bold;")
        self._kbd_pwr = QCheckBox("On")
        self._kbd_pwr.toggled.connect(self._on_kbd)
        self._kbd_sync = QCheckBox("Sync")
        self._kbd_sync.toggled.connect(self._on_kbd)
        kh.addWidget(self._kbd_lbl, 1)
        kh.addWidget(self._kbd_sync)
        kh.addWidget(self._kbd_pwr)
        root.addLayout(kh)
        self._kbd_bri = QSlider(Qt.Orientation.Horizontal)
        self._kbd_bri.setRange(0, 100)
        self._kbd_bri.valueChanged.connect(self._on_kbd)
        root.addWidget(self._kbd_bri)

        # Dynamic Accessories & Displays
        self._acc_box = QWidget()
        self._acc_lay = QVBoxLayout(self._acc_box)
        self._acc_lay.setContentsMargins(0, 0, 0, 0)
        root.addWidget(self._acc_box)

        self._disp_box = QWidget()
        self._disp_lay = QVBoxLayout(self._disp_box)
        self._disp_lay.setContentsMargins(0, 0, 0, 0)
        root.addWidget(self._disp_box)

        root.addWidget(self._sep())
        self._lock_chk = QCheckBox("Auto-Off LEDs on Lock (Win+L)")
        self._lock_chk.toggled.connect(self._on_lock_opt)
        root.addWidget(self._lock_chk)

        cfg_btn = QPushButton("Settings (Hue / HA / Schedule / TV / LAN)")
        cfg_btn.clicked.connect(self._open_settings)
        root.addWidget(cfg_btn)

    def _make_power_icon(self, on: bool) -> QIcon:
        pix = QPixmap(16, 16)
        pix.fill(Qt.GlobalColor.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pen = p.pen()
        pen.setColor(QColor("#38bdf8") if on else QColor("#64748b"))
        pen.setWidthF(1.8)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawArc(QRectF(3.0, 3.5, 10.0, 10.0), 125 * 16, 290 * 16)
        p.drawLine(8, 2, 8, 7)
        p.end()
        return QIcon(pix)

    def refresh_displays(self) -> None:
        self.engine.displays = win_displays.list_windows_displays()
        while self._disp_lay.count():
            it = self._disp_lay.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        for disp in self.engine.displays:
            card = QWidget()
            cl = QVBoxLayout(card)
            cl.setContentsMargins(0, 0, 0, 0)
            cl.addWidget(self._sep())
            hr = QHBoxLayout()
            nl = QLabel(disp["name"])
            nl.setStyleSheet("font-weight: bold;")
            vl = QLabel(f"{disp['brightness']}%")
            vl.setProperty("muted", True)
            mon_on = bool(disp.get("power", True))
            pbtn = QPushButton()
            pbtn.setCheckable(True)
            pbtn.setChecked(mon_on)
            pbtn.setFixedSize(24, 24)
            pbtn.setToolTip("Toggle display power (VCP 0xD6 / TV Screen Power)")
            pbtn.setIcon(self._make_power_icon(mon_on))
            pbtn.setStyleSheet("QPushButton { border: 1px solid #333a4a; border-radius: 5px; padding: 0px; }")
            hr.addWidget(nl, 1)
            hr.addWidget(vl)
            hr.addWidget(pbtn)
            cl.addLayout(hr)
            sl = QSlider(Qt.Orientation.Horizontal)
            sl.setRange(0, 100)
            sl.setValue(int(disp["brightness"]))
            deb = QTimer(card)
            deb.setSingleShot(True)
            deb.setInterval(75)

            def make_cb(d_obj, lbl, slider, timer, btn):
                def on_v(v):
                    lbl.setText(f"{v}%")
                    d_obj["brightness"] = v
                    timer.start()
                def on_commit():
                    threading.Thread(target=win_displays.set_windows_display_brightness, args=(d_obj, slider.value()), daemon=True).start()
                def on_pwr(checked):
                    btn.setIcon(self._make_power_icon(checked))
                    threading.Thread(target=win_displays.set_windows_display_power, args=(d_obj, checked), daemon=True).start()
                return on_v, on_commit, on_pwr

            ov, oc, op = make_cb(disp, vl, sl, deb, pbtn)
            sl.valueChanged.connect(ov)
            deb.timeout.connect(oc)
            pbtn.toggled.connect(op)
            cl.addWidget(sl)
            self._disp_lay.addWidget(card)
        self.adjustSize()

    def refresh_accessories(self) -> None:
        while self._acc_lay.count():
            it = self._acc_lay.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        for acc in self.engine.accessories.list_accessories():
            card = QWidget()
            cl = QVBoxLayout(card)
            cl.setContentsMargins(0, 0, 0, 0)
            cl.addWidget(self._sep())
            hr = QHBoxLayout()
            nl = QLabel(acc["name"])
            nl.setStyleSheet("font-weight: bold;")
            pchk = QCheckBox("On")
            pchk.setChecked(bool(acc["power"]))
            pchk.toggled.connect(lambda c, aid=acc["id"]: self.engine.accessories.set_accessory_power(aid, c))
            hr.addWidget(nl, 1)
            hr.addWidget(pchk)
            cl.addLayout(hr)
            sr = QHBoxLayout()
            schk = QCheckBox("Sync")
            schk.setChecked(bool(acc["sync"]))
            fchk = QCheckBox("Fade")
            fchk.setChecked(bool(acc.get("fading", False)))
            fchk.setVisible(not bool(acc["sync"]))
            sl = QSlider(Qt.Orientation.Horizontal)
            sl.setRange(5, 100)
            sl.setValue(int(round(acc["brightness"] * 100)))
            hsl = QSlider(Qt.Orientation.Horizontal)
            hsl.setRange(0, 359)
            hsl.setValue(int(round(acc.get("hue", 190.0))) % 360)
            hsl.setVisible(bool(acc["power"]) and not bool(acc["sync"]) and not bool(acc.get("fading", False)))
            schk.toggled.connect(lambda c, aid=acc["id"], fc=fchk, hs=hsl: (fc.setVisible(not c), hs.setVisible(not c and not fc.isChecked()), self.engine.accessories.set_accessory_sync(aid, c, hsv_to_rgb(self.engine.hue, self.engine.sat, self.engine.bri), self.engine.power)))
            fchk.toggled.connect(lambda c, aid=acc["id"], sc=schk, hs=hsl: (hs.setVisible(not sc.isChecked() and not c), self.engine.accessories.set_accessory_fade(aid, c)))
            sl.valueChanged.connect(lambda v, aid=acc["id"]: self.engine.accessories.set_accessory_brightness(aid, v / 100.0, self.engine.power))
            hsl.valueChanged.connect(lambda v, aid=acc["id"], bsl=sl: self.engine.accessories.set_accessory_hsv(aid, float(v), 1.0, bsl.value() / 100.0, hsv_to_rgb(float(v), 1.0, 1.0)))
            sr.addWidget(schk)
            sr.addWidget(fchk)
            sr.addWidget(sl, 1)
            cl.addLayout(sr)
            cl.addWidget(hsl)
            self._acc_lay.addWidget(card)
        self.adjustSize()

    def refresh_ui(self) -> None:
        self._syncing = True
        e = self.engine
        self._pwr_chk.setChecked(e.power)
        self._hue_sl.setValue(int(round(e.hue)) % 360)
        self._bri_sl.setValue(max(2, int(round(e.bri * 100))))
        self._sat_sl.setValue(int(round(e.sat * 100)))
        self._fade_chk.setChecked(e.fading)
        self._amb_chk.setChecked(e.ambient)
        self._kbd_pwr.setChecked(e.kbd_power)
        self._kbd_sync.setChecked(e.sync_kbd)
        self._kbd_bri.setValue(int(round(e.kbd_bri * 100)))
        self._lock_chk.setChecked(e.auto_off_lock)
        rgb = hsv_to_rgb(e.hue, e.sat, e.bri)
        col = QColor(*rgb) if e.power else QColor("#444444")
        self._dot.setStyleSheet(f"background-color: {col.name()}; border-radius: 7px; border: 1px solid #666;")
        self._hex_lbl.setText(col.name().upper() if e.power else "OFF")
        self._on_visual(col, e.power)
        self._syncing = False

    def _apply_scene(self, sid: str) -> None:
        sc = SCENES[sid]
        e = self.engine
        e.fading = False
        e.ambient = False
        e.power = sc["power"]
        e.hue = sc["hue"]
        e.sat = sc["sat"]
        e.bri = sc["bri"]
        e.kbd_power = sc["kbd_power"]
        e.sync_kbd = sc["sync_kbd"]
        if "kbd_hue" in sc:
            e.kbd_hue = sc["kbd_hue"]
        e.kbd_bri = sc["kbd_bri"]
        e.apply_rgb(force=True)
        e.save_state()
        for d in e.displays:
            threading.Thread(target=win_displays.set_windows_display_brightness, args=(d, sc["disp_bri"]), daemon=True).start()
        self.refresh_ui()

    def _on_power(self, checked: bool) -> None:
        if self._syncing:
            return
        self.engine.power = checked
        self.engine.apply_rgb(force=True)
        self.engine.save_state()
        self.refresh_ui()

    def _on_hsv(self) -> None:
        if self._syncing:
            return
        e = self.engine
        e.hue = float(self._hue_sl.value())
        e.bri = self._bri_sl.value() / 100.0
        e.sat = self._sat_sl.value() / 100.0
        e.fading = False
        e.ambient = False
        e.power = True
        e.apply_rgb(force=False)
        e.save_state()
        self.refresh_ui()

    def _swatch(self, h: float, s: float) -> None:
        self.engine.hue = h
        self.engine.sat = s
        self.engine.fading = False
        self.engine.ambient = False
        self.engine.power = True
        self.engine.apply_rgb(force=False)
        self.engine.save_state()
        self.refresh_ui()

    def _on_fade(self, checked: bool) -> None:
        if self._syncing:
            return
        self.engine.fading = checked
        if checked:
            self.engine.ambient = False
        self.refresh_ui()

    def _on_ambient(self, checked: bool) -> None:
        if self._syncing:
            return
        self.engine.ambient = checked
        if checked:
            self.engine.fading = False
        self.refresh_ui()

    def _on_kbd(self) -> None:
        if self._syncing:
            return
        self.engine.kbd_power = self._kbd_pwr.isChecked()
        self.engine.sync_kbd = self._kbd_sync.isChecked()
        self.engine.kbd_bri = self._kbd_bri.value() / 100.0
        self.engine.apply_rgb(force=True)
        self.engine.save_state()

    def _on_lock_opt(self, checked: bool) -> None:
        if self._syncing:
            return
        self.engine.auto_off_lock = checked
        self.engine.save_state()

    def show_above_taskbar(self) -> None:
        self.refresh_displays()
        self.refresh_accessories()
        self.refresh_ui()
        screen = QGuiApplication.primaryScreen()
        if screen:
            geo = screen.availableGeometry()
            self.adjustSize()
            x = geo.right() - self.width() - 12
            y = geo.bottom() - self.height() - 12
            self.move(QPoint(max(geo.left() + 8, x), max(geo.top() + 8, y)))
        self.show()
        self.raise_()
        self.activateWindow()

    def event(self, ev) -> bool:
        if ev.type() == QEvent.Type.WindowDeactivate:
            self.hide()
        return super().event(ev)


def main() -> int:
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    engine = LuxPaneWinEngine()

    tray = QSystemTrayIcon(render_tray_icon(QColor("#00d9ff"), True), app)
    tray.setToolTip("LuxPane -- Display Brightness & Desk RGB")

    settings_win: WinSettingsDialog | None = None

    def open_settings() -> None:
        nonlocal settings_win
        if settings_win is None:
            settings_win = WinSettingsDialog(engine, on_saved=lambda: (flyout.refresh_accessories(), flyout.refresh_displays()))
        settings_win.show()
        settings_win.raise_()
        settings_win.activateWindow()

    flyout = WindowsFlyoutWindow(
        engine,
        on_visual_changed=lambda col, pwr: tray.setIcon(render_tray_icon(col, pwr)),
        open_settings_cb=open_settings,
    )

    # Register Windows Win+L session lock listener, tray scroll hook, and global hotkeys (Ctrl+Alt+Up/Down)
    osd_win = BrightnessOsdWindow()
    bri_targets: dict[str, tuple[dict, int]] = {}
    bri_lock = threading.Lock()
    bri_event = threading.Event()

    def bri_worker() -> None:
        while True:
            bri_event.wait()
            time.sleep(0.03)
            bri_event.clear()
            with bri_lock:
                batch = list(bri_targets.values())
                bri_targets.clear()
            for disp, val in batch:
                try:
                    win_displays.set_windows_display_brightness(disp, val)
                except Exception:
                    pass

    threading.Thread(target=bri_worker, daemon=True).start()

    def adjust_all_displays_brightness(delta_pct: int) -> None:
        eff_delta = -int(delta_pct) if engine.scroll_reverse else int(delta_pct)
        if not engine.displays:
            engine.displays = win_displays.list_windows_displays()
        if not engine.displays:
            return
        target_list = engine.displays
        if engine.scroll_target == "widget_screen" and len(engine.displays) > 1:
            # Match display index under cursor screen if available
            try:
                cur_scr = QGuiApplication.screenAt(QCursor.pos())
                if cur_scr is not None:
                    sname = (cur_scr.model() or cur_scr.name() or "").lower()
                    matched = [d for d in engine.displays if sname and sname in str(d.get("name", "")).lower()]
                    if matched:
                        target_list = matched
            except Exception:
                pass
        vals: list[int] = []
        with bri_lock:
            for d in target_list:
                cur = int(d.get("brightness", 50))
                if cur < 0:
                    continue
                nb = max(0, min(100, cur + eff_delta))
                d["brightness"] = nb
                bri_targets[str(d.get("id", id(d)))] = (d, nb)
                vals.append(nb)
        if vals:
            bri_event.set()
            osd_items = [(str(d.get("name", "Display")), int(d.get("brightness", 0))) for d in target_list if int(d.get("brightness", -1)) >= 0]
            osd_win.show_osd_monitors(osd_items)
            if flyout.isVisible():
                flyout.refresh_displays()

    lock_filter = None
    tray_wheel_hook = WinTrayWheelHook()
    tray_wheel_hook.delta_sig.connect(adjust_all_displays_brightness)
    if os.name == "nt":
        def on_lock(is_locked: bool) -> None:
            engine.locked = is_locked
            engine.apply_rgb(force=True)
            if engine.oled_care_cfg.get("tv_power_sync", False):
                oled_care.sync_configured_tvs_power(not is_locked, full_standby=False)

        def on_hotkey(hk_id: int) -> None:
            if hk_id == 101:
                adjust_all_displays_brightness(5)
            elif hk_id == 102:
                adjust_all_displays_brightness(-5)

        lock_filter = WinSessionLockFilter(on_lock, on_hotkey=on_hotkey)
        app.installNativeEventFilter(lock_filter)
        tray_wheel_hook.install()
        app.aboutToQuit.connect(tray_wheel_hook.uninstall)
        try:
            hwnd = int(flyout.winId())
            ctypes.windll.wtsapi32.WTSRegisterSessionNotification(hwnd, 0)
            # MOD_ALT (0x0001) | MOD_CONTROL (0x0002) | MOD_NOREPEAT (0x4000) = 0x4003 (repeat desirable: 0x0003)
            ctypes.windll.user32.RegisterHotKey(hwnd, 101, 0x0003, 0x26)  # Ctrl+Alt+Up
            ctypes.windll.user32.RegisterHotKey(hwnd, 102, 0x0003, 0x28)  # Ctrl+Alt+Down
        except Exception:
            pass

    # Animation timer (Spectrum Fade & Windows Screen Ambient Mode)
    last_t = [time.monotonic()]

    def anim_tick() -> None:
        now = time.monotonic()
        dt = now - last_t[0]
        last_t[0] = now
        if engine.locked and engine.auto_off_lock:
            return
        if engine.fading and (engine.power or (engine.kbd_power and engine.sync_kbd)):
            engine.hue = (engine.hue + (360.0 / engine.period) * dt) % 360.0
            engine.apply_rgb(force=False)
            if flyout.isVisible():
                flyout.refresh_ui()
        elif engine.ambient and (engine.power or (engine.kbd_power and engine.sync_kbd)):
            engine.sample_screen_ambient()
            if flyout.isVisible():
                flyout.refresh_ui()
        engine.accessories.tick_independent_fades(dt, hsv_to_rgb)

    anim_timer = QTimer()
    anim_timer.setInterval(80)
    anim_timer.timeout.connect(anim_tick)
    anim_timer.start()

    # Solar / Custom-time schedule timer (60s)
    last_sched_bri = [None]

    def sched_tick() -> None:
        if not engine.schedule.get("enabled", False) or engine.locked:
            return
        ev = schedule_solar.evaluate_schedule(engine.schedule)
        tb = int(ev["target_brightness"])
        if last_sched_bri[0] != tb:
            last_sched_bri[0] = tb
            for d in engine.displays or win_displays.list_windows_displays():
                threading.Thread(target=win_displays.set_windows_display_brightness, args=(d, tb), daemon=True).start()

    sched_timer = QTimer()
    sched_timer.setInterval(60000)
    sched_timer.timeout.connect(sched_tick)
    sched_timer.start()

    # Wire Auto-Profiles (#1), Two-Way Vobot (#2), OLED Care (#4), and HA MQTT Discovery (#6)
    win_idle_saved: dict[str, int] = {}
    win_prof_snap: list[dict | None] = [None]

    def on_win_auto_apply(action: str, cfg: dict) -> None:
        if win_prof_snap[0] is None:
            win_prof_snap[0] = {
                "power": engine.power, "hue": engine.hue, "sat": engine.sat, "bri": engine.bri,
                "fading": engine.fading, "ambient": engine.ambient,
            }
        act = str(action).lower()
        if act == "ambient":
            engine.fading = False
            engine.ambient = True
        elif act == "__hdr_d65__":
            engine.fading = False
            engine.ambient = False
            engine.power = True
            engine.hue, engine.sat, engine.bri = 35.0, 0.04, float(cfg.get("hdr_bias_brightness", 0.35))
            engine.apply_rgb(force=True)
        elif act in SCENES:
            flyout._apply_scene(act)

    def on_win_auto_restore() -> None:
        sn = win_prof_snap[0]
        win_prof_snap[0] = None
        if isinstance(sn, dict):
            engine.power = bool(sn["power"])
            engine.hue = float(sn["hue"])
            engine.sat = float(sn["sat"])
            engine.bri = float(sn["bri"])
            engine.fading = bool(sn["fading"])
            engine.ambient = bool(sn["ambient"])
            engine.apply_rgb(force=True)

    def on_win_oled_idle(is_idle: bool, cfg: dict) -> None:
        if is_idle:
            win_idle_saved.clear()
            tb = max(0, min(50, int(cfg.get("idle_brightness", 5))))
            for d in engine.displays or win_displays.list_windows_displays():
                win_idle_saved[str(d.get("id", ""))] = int(d.get("brightness", 50))
                threading.Thread(target=win_displays.set_windows_display_brightness, args=(d, tb), daemon=True).start()
            if cfg.get("idle_tv_screen_off", True):
                oled_care.sync_configured_tvs_power(False, full_standby=False)
        else:
            for d in engine.displays:
                orig = win_idle_saved.get(str(d.get("id", "")))
                if orig is not None:
                    threading.Thread(target=win_displays.set_windows_display_brightness, args=(d, orig), daemon=True).start()
            win_idle_saved.clear()
            if cfg.get("idle_tv_screen_off", True):
                oled_care.sync_configured_tvs_power(True, full_standby=False)

    def on_win_ha_cmd(key: str, payload: str) -> None:
        def apply_main() -> None:
            try:
                if key == "scene" and payload in SCENES:
                    flyout._apply_scene(payload)
                elif key == "all_displays":
                    pct = max(0, min(100, int(round(float(payload)))))
                    for d in engine.displays or win_displays.list_windows_displays():
                        d["brightness"] = pct
                        threading.Thread(target=win_displays.set_windows_display_brightness, args=(d, pct), daemon=True).start()
                elif key == "rgb":
                    c = json.loads(payload)
                    if "state" in c:
                        engine.power = str(c["state"]).upper() == "ON"
                    if "brightness" in c:
                        engine.bri = max(0.02, min(1.0, float(c["brightness"]) / 255.0))
                    if isinstance(c.get("color"), dict):
                        h01, s01, _v = colorsys.rgb_to_hsv(
                            int(c["color"].get("r", 0)) / 255.0,
                            int(c["color"].get("g", 0)) / 255.0,
                            int(c["color"].get("b", 0)) / 255.0,
                        )
                        engine.hue = h01 * 360.0
                        engine.sat = max(0.0, min(1.0, ((21.0 ** s01) - 1.0) / 20.0))
                    engine.apply_rgb(force=True)
                    flyout.refresh_ui()
            except Exception:
                pass
        QTimer.singleShot(0, apply_main)

    engine._auto_profiles_ctrl = auto_profiles.AutoProfileController(on_win_auto_apply, on_win_auto_restore)
    engine._oled_care_mgr = oled_care.OledCareManager(on_win_oled_idle)
    engine._ha_bridge = ha_mqtt_bridge.HomeAssistantMqttBridge(on_win_ha_cmd)
    engine.apply_automation_configs()

    def on_win_vobot_cmd(msg: dict) -> None:
        cmd = str(msg.get("cmd", ""))
        if cmd == "bri_delta":
            QTimer.singleShot(0, lambda d=int(msg.get("delta", 5)): adjust_all_displays_brightness(d))
        elif cmd == "cycle_scene":
            keys = list(SCENES.keys())
            nxt = keys[(keys.index(engine.active_scene) + 1) % len(keys)] if engine.active_scene in keys else keys[0]
            engine.active_scene = nxt
            QTimer.singleShot(0, lambda s=nxt: flyout._apply_scene(s))

    engine.accessories.start_vobot_reverse_listener(on_win_vobot_cmd)

    def auto_tick() -> None:
        if not engine.locked:
            engine._auto_profiles_ctrl.poll_tick(dispatch_main=lambda fn: QTimer.singleShot(0, fn))
            engine._oled_care_mgr.poll_fallback_tick()
        vals = [int(d.get("brightness", 50)) for d in engine.displays if int(d.get("brightness", -1)) >= 0]
        avg_b = int(round(sum(vals) / len(vals))) if vals else -1
        engine.accessories.set_vobot_telemetry(engine.active_scene or "manual", avg_b, engine.power, push_now=False)
        if engine.ha_bridge_cfg.get("enabled"):
            rgb = hsv_to_rgb(engine.hue, engine.sat, engine.bri)
            engine._ha_bridge.update_state(
                {"power": engine.power, "brightness": engine.bri, "fading": engine.fading, "ambient": engine.ambient,
                 "hex": f"{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}", "kbd_power": engine.kbd_power,
                 "kbd_brightness": engine.kbd_bri, "active_scene": engine.active_scene},
                monitors=engine.displays,
                scenes=list(SCENES.keys()),
            )

    auto_timer = QTimer()
    auto_timer.setInterval(3500)
    auto_timer.timeout.connect(auto_tick)
    auto_timer.start()

    # Tray context menu
    menu = QMenu()
    act_open = QAction("Open LuxPane", menu)
    act_open.triggered.connect(lambda: flyout.hide() if flyout.isVisible() else flyout.show_above_taskbar())
    act_cfg = QAction("Settings...", menu)
    act_cfg.triggered.connect(open_settings)
    act_start = QAction("Run at Windows Startup", menu)
    act_start.setCheckable(True)
    act_start.setChecked(is_windows_autostart_enabled())
    act_start.toggled.connect(set_windows_autostart)
    act_quit = QAction("Quit", menu)
    act_quit.triggered.connect(app.quit)
    menu.addAction(act_open)
    menu.addAction(act_cfg)
    menu.addAction(act_start)
    menu.addSeparator()
    menu.addAction(act_quit)
    tray.setContextMenu(menu)

    def on_tray_click(reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            if flyout.isVisible():
                flyout.hide()
            else:
                flyout.show_above_taskbar()
        elif reason == QSystemTrayIcon.ActivationReason.MiddleClick:
            engine.power = not engine.power
            engine.apply_rgb(force=True)
            flyout.refresh_ui()

    tray.activated.connect(on_tray_click)
    tray.show()
    engine.apply_rgb(force=True)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
