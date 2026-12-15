#!/usr/bin/env python3
"""
Universal PyQt6 floating control popover and StatusNotifier system tray widget.

Designed for:
- Arch Linux / Wayland tiling compositors (Hyprland, Sway, Niri, River) paired with Waybar:
  Run with `--toggle` in Waybar's `on-click` handler to open/close a frameless floating popover.
- Desktop environments with StatusNotifier / XEmbed system trays (XFCE, Cinnamon, MATE, COSMIC,
  Budgie, LXQt, i3/polybar):
  Run with `--tray` to keep a live color-ring icon in the system tray (left-click opens the
  single-pane control window; middle-click toggles RGB power).

Communicates with `com.local.LGUltraGearRGB` on the session D-Bus.
"""

from __future__ import annotations

import argparse
import colorsys
import json
import math
import os
import socket
import sys
import threading
import time
import urllib.request
from pathlib import Path

import dbus
from PyQt6.QtCore import QEvent, QPoint, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QColor, QCursor, QGuiApplication, QIcon, QLinearGradient, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QSlider,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

BUS_NAME = "com.local.LGUltraGearRGB"
OBJ_PATH = "/com/local/LGUltraGearRGB"
IFACE_NAME = "com.local.LGUltraGearRGB"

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

QMK_EFFECTS = [
    (1, "Solid Color"),
    (2, "Breathing"),
    (7, "Cycle All"),
    (8, "Cycle Left-Right"),
    (9, "Cycle Up-Down"),
    (10, "Rainbow Chevron"),
    (11, "Cycle Out-In"),
    (13, "Jellybean Raindrops"),
    (0, "Off"),
]


def log_sat(s: float) -> float:
    s = max(0.0, min(1.0, float(s)))
    return math.log1p(20.0 * s) / math.log1p(20.0)


def hsv_to_qcolor(hue_deg: float, sat_slider: float, val: float) -> QColor:
    r, g, b = colorsys.hsv_to_rgb(((hue_deg % 360.0) / 360.0), log_sat(sat_slider), max(0.0, min(1.0, val)))
    return QColor(int(round(r * 255)), int(round(g * 255)), int(round(b * 255)))


def render_tray_icon(color: QColor, power_on: bool) -> QIcon:
    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    ring_pen = QPen(QColor("#888899") if not power_on else QColor("#d8dee9"), 4)
    p.setPen(ring_pen)
    p.setBrush(QColor("#2e3440") if not power_on else color)
    p.drawEllipse(QRectF(8, 8, 48, 48))
    p.end()
    return QIcon(pix)


def get_ipc_socket_path() -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
    return Path(runtime) / f"luxpane-ui-{os.getuid()}.sock"


class RainbowBar(QWidget):
    """Thin horizontal HSV spectrum strip displayed above the Hue slider."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFixedHeight(8)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        grad = QLinearGradient(0, 0, self.width(), 0)
        stops = [
            (0.00, "#ff0000"),
            (0.17, "#ffff00"),
            (0.33, "#00ff00"),
            (0.50, "#00ffff"),
            (0.67, "#0000ff"),
            (0.83, "#ff00ff"),
            (1.00, "#ff0000"),
        ]
        for pos, hex_col in stops:
            grad.setColorAt(pos, QColor(hex_col))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(grad)
        p.drawRoundedRect(QRectF(0, 0, self.width(), self.height()), 4, 4)
        p.end()


class ControlPanelWindow(QWidget):
    """Single-pane dark control window for RGB, QMK keyboard, and active display brightness."""

    push_event_sig = pyqtSignal(dict)

    def __init__(self, popup_mode: bool = False):
        flags = Qt.WindowType.Window
        if popup_mode:
            flags = Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
        super().__init__(None, flags)
        self.popup_mode = popup_mode
        self.setWindowTitle("LuxPane")
        self.setObjectName("LGUltraGearPopup")
        self.setMinimumWidth(340)

        self._bus = dbus.SessionBus()
        self._syncing = False
        self._power = True
        self._hue = 190.0
        self._sat = 1.0
        self._bri = 1.0
        self._fading = False
        self._ambient = False
        self._acc_widgets: dict[str, dict] = {}
        self._mon_widgets: dict[str, dict] = {}
        self._mon_edit_ts: dict[str, float] = {}
        self._all_bri_edit_ts = 0.0
        self._push_stop = threading.Event()
        self._all_bri_timer = QTimer(self)
        self._all_bri_timer.setSingleShot(True)
        self._all_bri_timer.setInterval(55)
        self._all_bri_timer.timeout.connect(self._commit_all_bri)
        self._period = 15.0
        self._kbd_power = True
        self._sync_kbd = False
        self._kbd_hue = 190.0
        self._kbd_sat = 1.0
        self._kbd_bri = 0.7
        self._hex = "00d9ff"
        self.on_visual_state_changed = None

        self._hsv_timer = QTimer(self)
        self._hsv_timer.setSingleShot(True)
        self._hsv_timer.setInterval(25)
        self._hsv_timer.timeout.connect(self._commit_hsv)

        self._kbd_hsv_timer = QTimer(self)
        self._kbd_hsv_timer.setSingleShot(True)
        self._kbd_hsv_timer.setInterval(30)
        self._kbd_hsv_timer.timeout.connect(self._commit_kbd_hsv)

        self._kbd_timer = QTimer(self)
        self._kbd_timer.setSingleShot(True)
        self._kbd_timer.setInterval(30)
        self._kbd_timer.timeout.connect(self._commit_kbd_bri)

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(1200)
        self._poll_timer.timeout.connect(self._poll_tick)

        self._apply_stylesheet()
        self._build_ui()
        self.push_event_sig.connect(self._on_push_event)
        self.refresh_all()
        self._start_push_listener()

    def _start_push_listener(self) -> None:
        """Zero-poll long-poll listener on the daemon's localhost /events bridge."""
        bridge_file = Path.home() / ".config" / "luxpane" / "local_bridge.json"

        def worker() -> None:
            seq = 0
            mon_seq = 0
            while not self._push_stop.is_set():
                try:
                    if not bridge_file.exists():
                        self._push_stop.wait(2.0)
                        continue
                    cfg = json.loads(bridge_file.read_text(encoding="utf-8"))
                    base_url = str(cfg.get("url", "")).replace("/rpc", "/events")
                    token = str(cfg.get("token", ""))
                    if not base_url or not token:
                        self._push_stop.wait(2.0)
                        continue
                    req = urllib.request.Request(
                        f"{base_url}?since={seq}&mon={mon_seq}",
                        headers={"X-LuxPane-Token": token},
                        method="GET",
                    )
                    with urllib.request.urlopen(req, timeout=28.0) as resp:
                        ev = json.loads(resp.read().decode("utf-8", errors="replace"))
                    seq = int(ev.get("seq", seq))
                    mon_seq = int(ev.get("mon_seq", mon_seq))
                    if ev.get("changed"):
                        self.push_event_sig.emit(ev)
                except Exception:
                    self._push_stop.wait(1.5)

        threading.Thread(target=worker, name="luxpane-ui-events", daemon=True).start()

    def _on_push_event(self, ev: dict) -> None:
        if ev.get("state") and not self._hue_slider.isSliderDown():
            self.refresh_rgb_state()
        if ev.get("monitors"):
            self.refresh_monitors(force=False)

    def _iface(self) -> dbus.Interface:
        obj = self._bus.get_object(BUS_NAME, OBJ_PATH)
        return dbus.Interface(obj, IFACE_NAME)

    def _apply_stylesheet(self) -> None:
        self.setStyleSheet(
            """
            QWidget#LGUltraGearPopup {
                background-color: #181a20;
                color: #e5e9f0;
                border: 1px solid #323846;
                border-radius: 10px;
                font-size: 13px;
            }
            QLabel { color: #e5e9f0; }
            QLabel[muted="true"] { color: #9aa3b2; font-size: 12px; }
            QLabel[error="true"] { color: #ff6b6b; font-size: 12px; }
            QCheckBox { color: #e5e9f0; spacing: 6px; }
            QCheckBox::indicator {
                width: 15px;
                height: 15px;
                border-radius: 3px;
                border: 1px solid #4c566a;
                background-color: #262b36;
            }
            QCheckBox::indicator:checked {
                background-color: #3b82f6;
                border-color: #60a5fa;
            }
            QPushButton {
                background-color: #262b36;
                color: #e5e9f0;
                border: 1px solid #3b4252;
                border-radius: 5px;
                padding: 4px 10px;
            }
            QPushButton:hover { border-color: #88c0d0; }
            QPushButton:checked { background-color: #2c4a75; border-color: #60a5fa; color: #ffffff; }
            QComboBox {
                background-color: #262b36;
                color: #e5e9f0;
                border: 1px solid #3b4252;
                border-radius: 5px;
                padding: 3px 8px;
            }
            QFrame[line="true"] { background-color: #2d3340; max-height: 1px; }
            """
        )

    def _sep(self) -> QFrame:
        line = QFrame(self)
        line.setProperty("line", True)
        line.setFrameShape(QFrame.Shape.HLine)
        return line

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._scroll = QScrollArea(self)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._body = QWidget(self._scroll)
        root = QVBoxLayout(self._body)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(8)
        self._scroll.setWidget(self._body)
        outer.addWidget(self._scroll)

        # Scene Presets row
        self._scene_btns: dict[str, QPushButton] = {}
        scene_row = QHBoxLayout()
        scene_row.setSpacing(5)
        for sid, label in (("day", "Day"), ("night", "Night"), ("dark", "Dark"), ("focus", "Focus")):
            sb = QPushButton(label)
            sb.setCheckable(True)
            sb.clicked.connect(lambda _checked=False, s_id=sid: self._on_scene_clicked(s_id))
            scene_row.addWidget(sb)
            self._scene_btns[sid] = sb
        root.addLayout(scene_row)

        # Header row: color dot + title + power checkbox + optional close button
        hdr = QHBoxLayout()
        self._dot = QLabel()
        self._dot.setFixedSize(16, 16)
        hdr.addWidget(self._dot)

        self._title_lbl = QLabel("Hexagon RGB")
        self._title_lbl.setStyleSheet("font-weight: bold;")
        hdr.addWidget(self._title_lbl, 1)

        self._power_chk = QCheckBox("On")
        self._power_chk.toggled.connect(self._on_power_toggled)
        hdr.addWidget(self._power_chk)

        if self.popup_mode:
            close_btn = QPushButton("X")
            close_btn.setFixedWidth(28)
            close_btn.clicked.connect(self.close)
            hdr.addWidget(close_btn)
        root.addLayout(hdr)

        # Readout row
        ro = QHBoxLayout()
        self._hex_lbl = QLabel("#00D9FF")
        self._hex_lbl.setStyleSheet("font-family: monospace;")
        self._meta_lbl = QLabel("Hue 190 deg | 100%")
        self._meta_lbl.setProperty("muted", True)
        ro.addWidget(self._hex_lbl)
        ro.addStretch(1)
        ro.addWidget(self._meta_lbl)
        root.addLayout(ro)

        # Hue slider + rainbow bar
        hue_lbl = QLabel("Color")
        hue_lbl.setProperty("muted", True)
        root.addWidget(hue_lbl)
        root.addWidget(RainbowBar(self))
        self._hue_slider = QSlider(Qt.Orientation.Horizontal)
        self._hue_slider.setRange(0, 359)
        self._hue_slider.valueChanged.connect(self._on_hsv_slider_moved)
        root.addWidget(self._hue_slider)

        # Monitor RGB Brightness
        self._mon_rgb_hdr = QWidget()
        mrh = QHBoxLayout(self._mon_rgb_hdr)
        mrh.setContentsMargins(0, 0, 0, 0)
        l1 = QLabel("Monitor RGB Brightness")
        l1.setProperty("muted", True)
        self._bri_val_lbl = QLabel("100%")
        self._bri_val_lbl.setProperty("muted", True)
        mrh.addWidget(l1)
        mrh.addStretch(1)
        mrh.addWidget(self._bri_val_lbl)
        root.addWidget(self._mon_rgb_hdr)

        self._bri_slider = QSlider(Qt.Orientation.Horizontal)
        self._bri_slider.setRange(2, 100)
        self._bri_slider.valueChanged.connect(self._on_hsv_slider_moved)
        root.addWidget(self._bri_slider)

        # Logarithmic Saturation
        sh = QHBoxLayout()
        l2 = QLabel("Saturation")
        l2.setProperty("muted", True)
        self._sat_val_lbl = QLabel("100%")
        self._sat_val_lbl.setProperty("muted", True)
        sh.addWidget(l2)
        sh.addStretch(1)
        sh.addWidget(self._sat_val_lbl)
        root.addLayout(sh)

        self._sat_slider = QSlider(Qt.Orientation.Horizontal)
        self._sat_slider.setRange(0, 100)
        self._sat_slider.valueChanged.connect(self._on_hsv_slider_moved)
        root.addWidget(self._sat_slider)

        # Swatches row
        sw_row = QHBoxLayout()
        sw_row.setSpacing(5)
        for h_val, s_val, hex_col in SWATCHES:
            btn = QPushButton("")
            btn.setFixedHeight(20)
            btn.setStyleSheet(f"background-color: {hex_col}; border: 1px solid #4c566a; border-radius: 4px;")
            btn.clicked.connect(lambda _checked=False, hh=h_val, ss=s_val: self._apply_swatch(hh, ss))
            sw_row.addWidget(btn)
        root.addLayout(sw_row)

        # Spectrum Fade + Period
        fade_row = QHBoxLayout()
        self._fade_chk = QCheckBox("Spectrum Fade")
        self._fade_chk.toggled.connect(self._on_fade_toggled)
        fade_row.addWidget(self._fade_chk)
        fade_row.addStretch(1)
        self._period_lbl = QLabel("15s")
        self._period_lbl.setProperty("muted", True)
        fade_row.addWidget(self._period_lbl)
        root.addLayout(fade_row)

        self._period_slider = QSlider(Qt.Orientation.Horizontal)
        self._period_slider.setRange(5, 60)
        self._period_slider.valueChanged.connect(self._on_period_changed)
        root.addWidget(self._period_slider)

        # Wayland PipeWire Ambient Mode
        self._ambient_chk = QCheckBox("Ambient Mode (Screen)")
        self._ambient_chk.toggled.connect(self._on_ambient_toggled)
        root.addWidget(self._ambient_chk)

        # Independent QMK Keyboard container
        self._kbd_box = QWidget()
        kl = QVBoxLayout(self._kbd_box)
        kl.setContentsMargins(0, 0, 0, 0)
        kl.setSpacing(6)
        kl.addWidget(self._sep())

        khdr = QHBoxLayout()
        self._kbd_title_lbl = QLabel("QMK Keyboard")
        self._kbd_title_lbl.setStyleSheet("font-weight: bold;")
        self._kbd_power_chk = QCheckBox("On")
        self._kbd_power_chk.toggled.connect(self._on_kbd_power_toggled)
        khdr.addWidget(self._kbd_title_lbl, 1)
        khdr.addWidget(self._kbd_power_chk)
        kl.addLayout(khdr)

        self._kbd_controls = QWidget()
        kcl = QVBoxLayout(self._kbd_controls)
        kcl.setContentsMargins(0, 0, 0, 0)
        kcl.setSpacing(6)

        self._kbd_sync_chk = QCheckBox("Sync Color with Display")
        self._kbd_sync_chk.toggled.connect(self._on_kbd_sync_toggled)
        kcl.addWidget(self._kbd_sync_chk)

        self._kbd_hue_box = QWidget()
        khl = QVBoxLayout(self._kbd_hue_box)
        khl.setContentsMargins(0, 0, 0, 0)
        khl.setSpacing(3)
        kh_lbl = QLabel("Keyboard Color")
        kh_lbl.setProperty("muted", True)
        khl.addWidget(kh_lbl)
        khl.addWidget(RainbowBar(self._kbd_hue_box))
        self._kbd_hue_slider = QSlider(Qt.Orientation.Horizontal)
        self._kbd_hue_slider.setRange(0, 359)
        self._kbd_hue_slider.valueChanged.connect(self._on_kbd_hue_moved)
        khl.addWidget(self._kbd_hue_slider)
        kcl.addWidget(self._kbd_hue_box)

        kbh = QHBoxLayout()
        kbl = QLabel("Keyboard Brightness")
        kbl.setProperty("muted", True)
        self._kbd_bri_lbl = QLabel("70%")
        self._kbd_bri_lbl.setProperty("muted", True)
        kbh.addWidget(kbl)
        kbh.addStretch(1)
        kbh.addWidget(self._kbd_bri_lbl)
        kcl.addLayout(kbh)

        self._kbd_bri_slider = QSlider(Qt.Orientation.Horizontal)
        self._kbd_bri_slider.setRange(0, 100)
        self._kbd_bri_slider.valueChanged.connect(self._on_kbd_bri_moved)
        kcl.addWidget(self._kbd_bri_slider)

        self._kbd_eff_row = QWidget()
        ker = QHBoxLayout(self._kbd_eff_row)
        ker.setContentsMargins(0, 0, 0, 0)
        ker.addWidget(QLabel("Effect:"))
        self._kbd_eff_combo = QComboBox()
        for eff_id, label in QMK_EFFECTS:
            self._kbd_eff_combo.addItem(label, eff_id)
        self._kbd_eff_combo.activated.connect(self._on_kbd_effect_selected)
        ker.addWidget(self._kbd_eff_combo, 1)
        save_btn = QPushButton("Save")
        save_btn.setToolTip("Save current lighting to keyboard EEPROM")
        save_btn.clicked.connect(self._on_kbd_save_eeprom)
        ker.addWidget(save_btn)
        kcl.addWidget(self._kbd_eff_row)
        kl.addWidget(self._kbd_controls)
        root.addWidget(self._kbd_box)

        # Dynamic WLED / Home Assistant accessories container
        self._acc_box = QWidget()
        self._acc_layout = QVBoxLayout(self._acc_box)
        self._acc_layout.setContentsMargins(0, 0, 0, 0)
        self._acc_layout.setSpacing(6)
        root.addWidget(self._acc_box)

        # Master "All Displays" brightness control (visible when >1 reachable display)
        self._all_disp_box = QWidget()
        adl = QVBoxLayout(self._all_disp_box)
        adl.setContentsMargins(0, 0, 0, 0)
        adl.setSpacing(4)
        adl.addWidget(self._sep())
        adh = QHBoxLayout()
        self._all_disp_lbl = QLabel("All Displays")
        self._all_disp_lbl.setStyleSheet("font-weight: bold;")
        self._all_disp_val = QLabel("50%")
        self._all_disp_val.setProperty("muted", True)
        adh.addWidget(self._all_disp_lbl, 1)
        adh.addWidget(self._all_disp_val)
        adl.addLayout(adh)
        self._all_disp_slider = QSlider(Qt.Orientation.Horizontal)
        self._all_disp_slider.setRange(0, 100)
        self._all_disp_slider.valueChanged.connect(self._on_all_bri_moved)
        self._all_disp_slider.sliderReleased.connect(self._on_all_bri_released)
        adl.addWidget(self._all_disp_slider)
        self._all_disp_box.setVisible(False)
        root.addWidget(self._all_disp_box)

        # Active Display Brightness container (populated dynamically)
        self._displays_box = QWidget()
        self._displays_layout = QVBoxLayout(self._displays_box)
        self._displays_layout.setContentsMargins(0, 0, 0, 0)
        self._displays_layout.setSpacing(6)
        root.addWidget(self._displays_box)

        root.addWidget(self._sep())
        self._lock_auto_chk = QCheckBox("Auto-Off LEDs on Screen Lock")
        self._lock_auto_chk.setChecked(True)
        self._lock_auto_chk.toggled.connect(self._on_lock_auto_toggled)
        root.addWidget(self._lock_auto_chk)

        cfg_btn = QPushButton("Settings (HA / Schedule / TV / LAN)")
        cfg_btn.clicked.connect(self._open_settings)
        root.addWidget(cfg_btn)

        # Error label
        self._err_lbl = QLabel("")
        self._err_lbl.setProperty("error", True)
        self._err_lbl.setWordWrap(True)
        self._err_lbl.hide()
        root.addWidget(self._err_lbl)

    def _set_error(self, msg: str) -> None:
        msg = (msg or "").strip()
        self._err_lbl.setText(msg)
        self._err_lbl.setVisible(bool(msg))

    def _on_scene_clicked(self, scene_id: str) -> None:
        if self._syncing:
            return
        try:
            err = str(self._iface().ApplyScene(scene_id))
            self._set_error(err)
            QTimer.singleShot(250, self.refresh_all)
        except Exception as e:
            self._set_error(str(e))

    def _on_ambient_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        try:
            if checked and self._fade_chk.isChecked():
                self._syncing = True
                self._fade_chk.setChecked(False)
                self._syncing = False
            err = str(self._iface().SetAmbient(bool(checked)))
            self._set_error(err)
            if checked:
                self._poll_timer.start()
        except Exception as e:
            self._set_error(str(e))

    def _on_lock_auto_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        try:
            self._iface().SetAutoOffOnLock(bool(checked))
        except Exception as e:
            self._set_error(str(e))

    def _open_settings(self) -> None:
        import subprocess
        cfg_script = Path(__file__).resolve().parent / "luxpane_config_ui.py"
        try:
            subprocess.Popen([sys.executable, str(cfg_script)])
        except Exception as e:
            self._set_error(str(e))

    def _render_accessories(self, acc_list: list[dict]) -> None:
        ids = [str(a.get("id", "")) for a in acc_list]
        self._acc_box.setVisible(bool(acc_list))

        if ids == list(self._acc_widgets.keys()):
            # Update existing controls in-place without tearing down active slider drags
            for acc in acc_list:
                acc_id = str(acc.get("id", ""))
                w = self._acc_widgets.get(acc_id)
                if not w:
                    continue
                w["pchk"].setChecked(bool(acc.get("power", True)))
                w["schk"].setChecked(bool(acc.get("sync", True)))
                bri = int(round(float(acc.get("brightness", 0.8)) * 100))
                if not w["slider"].isSliderDown():
                    w["slider"].setValue(bri)
                    w["vl"].setText(f"{bri}%")
            return

        self._acc_widgets.clear()
        while self._acc_layout.count():
            item = self._acc_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        for acc in acc_list:
            acc_id = str(acc.get("id", ""))
            name = str(acc.get("name", acc_id))
            power = bool(acc.get("power", True))
            sync = bool(acc.get("sync", True))
            bri = int(round(float(acc.get("brightness", 0.8)) * 100))

            card = QWidget(self._acc_box)
            cl = QVBoxLayout(card)
            cl.setContentsMargins(0, 0, 0, 0)
            cl.setSpacing(4)
            cl.addWidget(self._sep())

            hr = QHBoxLayout()
            nl = QLabel(name)
            nl.setStyleSheet("font-weight: bold;")
            pchk = QCheckBox("On")
            pchk.setChecked(power)
            pchk.toggled.connect(lambda ch, aid=acc_id: (not self._syncing) and self._iface().SetAccessoryPower(aid, bool(ch)))
            hr.addWidget(nl, 1)
            hr.addWidget(pchk)
            cl.addLayout(hr)

            sr = QHBoxLayout()
            schk = QCheckBox("Sync")
            schk.setChecked(sync)
            fchk = QCheckBox("Fade")
            fchk.setChecked(bool(acc.get("fading", False)))
            fchk.setVisible(not sync)
            sl = QSlider(Qt.Orientation.Horizontal)
            sl.setRange(5, 100)
            sl.setValue(bri)
            vl = QLabel(f"{bri}%")
            vl.setProperty("muted", True)

            hue_box = QWidget(card)
            hbl = QVBoxLayout(hue_box)
            hbl.setContentsMargins(0, 0, 0, 0)
            hbl.setSpacing(2)
            hbl.addWidget(RainbowBar(hue_box))
            hsl = QSlider(Qt.Orientation.Horizontal)
            hsl.setRange(0, 359)
            hsl.setValue(int(round(float(acc.get("hue", 190.0)))) % 360)
            hbl.addWidget(hsl)
            hue_box.setVisible(power and not sync and not bool(acc.get("fading", False)))

            deb = QTimer(card)
            deb.setSingleShot(True)
            deb.setInterval(70)
            hdeb = QTimer(card)
            hdeb.setSingleShot(True)
            hdeb.setInterval(55)

            def make_acc_handlers(a_id: str, slider: QSlider, hslider: QSlider, lbl: QLabel, timer: QTimer, htimer: QTimer, f_chk: QCheckBox, h_box: QWidget, s_chk: QCheckBox):
                def on_val(v: int) -> None:
                    if self._syncing:
                        return
                    lbl.setText(f"{v}%")
                    timer.start()

                def on_commit() -> None:
                    try:
                        self._iface().SetAccessoryBrightness(a_id, slider.value() / 100.0)
                    except Exception as e:
                        self._set_error(str(e))

                def on_hval(_v: int) -> None:
                    if self._syncing:
                        return
                    htimer.start()

                def on_hcommit() -> None:
                    try:
                        self._iface().SetAccessoryHSV(a_id, float(hslider.value()), 1.0, slider.value() / 100.0)
                    except Exception as e:
                        self._set_error(str(e))

                def on_sync(ch: bool) -> None:
                    if self._syncing:
                        return
                    f_chk.setVisible(not ch)
                    h_box.setVisible(not ch and not f_chk.isChecked())
                    self._iface().SetAccessorySync(a_id, bool(ch))

                def on_fade(ch: bool) -> None:
                    if self._syncing:
                        return
                    h_box.setVisible(not s_chk.isChecked() and not ch)
                    self._iface().SetAccessoryFade(a_id, bool(ch))

                return on_val, on_commit, on_hval, on_hcommit, on_sync, on_fade

            on_val, on_commit, on_hval, on_hcommit, on_sync, on_fade = make_acc_handlers(acc_id, sl, hsl, vl, deb, hdeb, fchk, hue_box, schk)
            sl.valueChanged.connect(on_val)
            deb.timeout.connect(on_commit)
            hsl.valueChanged.connect(on_hval)
            hdeb.timeout.connect(on_hcommit)
            schk.toggled.connect(on_sync)
            fchk.toggled.connect(on_fade)

            sr.addWidget(schk)
            sr.addWidget(fchk)
            sr.addWidget(sl, 1)
            sr.addWidget(vl)
            cl.addLayout(sr)
            cl.addWidget(hue_box)
            self._acc_layout.addWidget(card)
            self._acc_widgets[acc_id] = {"pchk": pchk, "schk": schk, "slider": sl, "vl": vl}

    def _update_dot(self) -> None:
        col = hsv_to_qcolor(self._hue, self._sat, self._bri) if self._power else QColor("#444444")
        self._dot.setStyleSheet(
            f"background-color: {col.name()}; border: 1px solid #666e80; border-radius: 8px;"
        )
        self._hex_lbl.setText(col.name().upper() if self._power else "OFF")
        self._meta_lbl.setText(f"Hue {int(round(self._hue))} deg | {int(round(self._bri * 100))}%")
        if self.on_visual_state_changed:
            self.on_visual_state_changed(col, self._power)

    def refresh_all(self) -> None:
        self.refresh_rgb_state()
        self.refresh_monitors(force=True)
        QTimer.singleShot(750, lambda: self.refresh_monitors(force=False))
        QTimer.singleShot(1800, lambda: self.refresh_monitors(force=False))

    def refresh_rgb_state(self) -> None:
        try:
            st = json.loads(str(self._iface().GetStateJson()))
        except Exception as e:
            self._set_error(f"Daemon unreachable: {e}")
            return

        self._syncing = True
        has_lg = st.get("has_lg_rgb", True)
        kbd_present = bool(st.get("kbd_present", False))
        kbd_name = st.get("kbd_name") or "QMK Keyboard"

        self._power = bool(st.get("power", True))
        self._hue = float(st.get("hue", 190.0))
        self._sat = float(st.get("saturation", 1.0))
        self._bri = float(st.get("brightness", 1.0))
        self._fading = bool(st.get("fading", False))
        self._period = float(st.get("period", 15.0))
        self._kbd_power = bool(st.get("kbd_power", True))
        self._sync_kbd = bool(st.get("sync_keyboard", False))
        self._kbd_hue = float(st.get("kbd_hue", self._hue))
        self._kbd_sat = float(st.get("kbd_saturation", self._sat))
        self._kbd_bri = float(st.get("kbd_brightness", 0.7))

        self._title_lbl.setText("Hexagon RGB" if has_lg else kbd_name)
        self._mon_rgb_hdr.setVisible(has_lg)
        self._bri_slider.setVisible(has_lg)
        self._power_chk.setChecked(self._power)
        self._hue_slider.setValue(int(round(self._hue)) % 360)
        self._bri_slider.setValue(max(2, int(round(self._bri * 100))))
        self._bri_val_lbl.setText(f"{int(round(self._bri * 100))}%")
        self._sat_slider.setValue(int(round(self._sat * 100)))
        self._sat_val_lbl.setText(f"{int(round(self._sat * 100))}%")

        self._fade_chk.setChecked(self._fading)
        self._period_slider.setVisible(self._fading)
        self._period_lbl.setVisible(self._fading)
        self._period_slider.setValue(int(round(self._period)))
        self._period_lbl.setText(f"{int(round(self._period))}s")

        self._ambient = bool(st.get("ambient", False))
        self._ambient_chk.setVisible(bool(st.get("ambient_available", True)))
        self._ambient_chk.setChecked(self._ambient)
        self._lock_auto_chk.setChecked(bool(st.get("auto_off_on_lock", True)))
        active_scene = str(st.get("active_scene", ""))
        for sid, btn in self._scene_btns.items():
            btn.setChecked(sid == active_scene)

        self._render_accessories(st.get("accessories") or [])

        self._kbd_box.setVisible(kbd_present)
        self._kbd_title_lbl.setText(kbd_name)
        self._kbd_power_chk.setChecked(self._kbd_power)
        self._kbd_controls.setVisible(self._kbd_power)
        self._kbd_sync_chk.setChecked(self._sync_kbd)
        self._kbd_hue_slider.setValue(int(round(self._kbd_hue)) % 360)
        self._kbd_hue_box.setVisible(self._kbd_power and not self._sync_kbd and int(st.get("kbd_effect", 1)) == 1)
        self._kbd_bri_slider.setValue(int(round(self._kbd_bri * 100)))
        self._kbd_bri_lbl.setText(f"{int(round(self._kbd_bri * 100))}%")
        self._kbd_eff_row.setVisible(kbd_present and self._kbd_power and not self._sync_kbd)

        eff_id = int(st.get("kbd_effect", 1))
        for i in range(self._kbd_eff_combo.count()):
            if self._kbd_eff_combo.itemData(i) == eff_id:
                self._kbd_eff_combo.setCurrentIndex(i)
                break

        self._update_dot()
        self._set_error(st.get("error", ""))
        self._syncing = False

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
        # IEC 5009 standby/power arc (gap at top) + vertical stem
        p.drawArc(QRectF(3.0, 3.5, 10.0, 10.0), 125 * 16, 290 * 16)
        p.drawLine(8, 2, 8, 7)
        p.end()
        return QIcon(pix)

    def _on_all_bri_moved(self, val: int) -> None:
        if self._syncing:
            return
        now = time.monotonic()
        self._all_bri_edit_ts = now
        self._all_disp_val.setText(f"{val}%")
        for mid, w in self._mon_widgets.items():
            if w["slider"].isVisible():
                self._mon_edit_ts[mid] = now
                w["slider"].blockSignals(True)
                w["slider"].setValue(val)
                w["slider"].blockSignals(False)
                w["vl"].setText(f"{val}%")
        self._all_bri_timer.start()

    def _on_all_bri_released(self) -> None:
        if self._all_bri_timer.isActive():
            self._all_bri_timer.stop()
            self._commit_all_bri()

    def _commit_all_bri(self) -> None:
        self._all_bri_edit_ts = time.monotonic()
        try:
            self._iface().SetAllMonitorsBrightness(int(self._all_disp_slider.value()), False)
        except Exception as e:
            self._set_error(str(e))

    def _sync_all_displays_bar(self, monitors: list[dict]) -> None:
        vals = [
            int(m.get("brightness", 50))
            for m in monitors
            if m.get("reachable", True) is not False and int(m.get("brightness", -1)) >= 0
        ]
        self._all_disp_box.setVisible(len(vals) > 1)
        if len(vals) > 1:
            self._all_disp_lbl.setText(f"All Displays ({len(vals)})")
            if (time.monotonic() - self._all_bri_edit_ts) > 1.2 and not self._all_disp_slider.isSliderDown():
                avg = int(round(sum(vals) / len(vals)))
                self._all_disp_slider.blockSignals(True)
                self._all_disp_slider.setValue(avg)
                self._all_disp_slider.blockSignals(False)
                self._all_disp_val.setText(f"{avg}%")

    def refresh_monitors(self, force: bool = False) -> None:
        try:
            monitors = json.loads(str(self._iface().GetAllMonitorsJson(bool(force))))
        except Exception:
            return

        self._sync_all_displays_bar(monitors)
        now = time.monotonic()
        ids = [str(m.get("id", "")) for m in monitors]
        if ids == list(self._mon_widgets.keys()):
            # Update existing sliders in-place without destroying active drags or debounce timers
            for mon in monitors:
                mid = str(mon.get("id", ""))
                w = self._mon_widgets.get(mid)
                if not w:
                    continue
                recent = (now - self._mon_edit_ts.get(mid, 0.0)) < 1.2
                bri = int(mon.get("brightness", 50))
                if bri < 0:
                    bri = 50
                mon_power = bool(mon.get("power", True))
                reachable = mon.get("reachable", True) is not False
                w["slider"].setVisible(reachable)
                w["vl"].setVisible(reachable)
                if not recent and not w["slider"].isSliderDown():
                    w["slider"].blockSignals(True)
                    w["slider"].setValue(bri)
                    w["slider"].blockSignals(False)
                    w["vl"].setText(f"{bri}%")
                if not recent:
                    w["pbtn"].blockSignals(True)
                    w["pbtn"].setChecked(mon_power)
                    w["pbtn"].setIcon(self._make_power_icon(mon_power))
                    w["pbtn"].blockSignals(False)
            return

        # Clear existing dynamic display widgets only when monitor list membership changes
        self._mon_widgets.clear()
        while self._displays_layout.count():
            item = self._displays_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        for mon in monitors:
            mon_id = str(mon.get("id", ""))
            name = str(mon.get("name", "Display"))
            bri = int(mon.get("brightness", 50))
            if bri < 0:
                bri = 50
            mon_power = bool(mon.get("power", True))
            reachable = mon.get("reachable", True) is not False

            card = QWidget(self._displays_box)
            cl = QVBoxLayout(card)
            cl.setContentsMargins(0, 0, 0, 0)
            cl.setSpacing(4)
            cl.addWidget(self._sep())

            hr = QHBoxLayout()
            nl = QLabel(name)
            nl.setStyleSheet("font-weight: bold;")
            vl = QLabel(f"{bri}%")
            vl.setProperty("muted", True)
            vl.setVisible(reachable)
            pbtn = QPushButton()
            pbtn.setCheckable(True)
            pbtn.setChecked(mon_power)
            pbtn.setFixedSize(24, 24)
            pbtn.setToolTip("Toggle display power (VCP 0xD6 / TV Screen Power)")
            pbtn.setIcon(self._make_power_icon(mon_power))
            pbtn.setStyleSheet("QPushButton { border: 1px solid #333a4a; border-radius: 5px; padding: 0px; }")
            hr.addWidget(nl, 1)
            hr.addWidget(vl)
            hr.addWidget(pbtn)
            cl.addLayout(hr)

            sl = QSlider(Qt.Orientation.Horizontal)
            sl.setRange(0, 100)
            sl.setValue(bri)
            sl.setVisible(reachable)

            deb = QTimer(card)
            deb.setSingleShot(True)
            deb.setInterval(65)

            def make_handlers(m_id: str, val_lbl: QLabel, slider: QSlider, timer: QTimer, btn: QPushButton):
                def on_val(v: int) -> None:
                    self._mon_edit_ts[m_id] = time.monotonic()
                    val_lbl.setText(f"{v}%")
                    timer.start()

                def on_commit() -> None:
                    self._mon_edit_ts[m_id] = time.monotonic()
                    try:
                        err = str(self._iface().SetMonitorProperty(m_id, "brightness", int(slider.value())))
                        if err:
                            self._set_error(err)
                    except Exception as e:
                        self._set_error(str(e))

                def on_released() -> None:
                    if timer.isActive():
                        timer.stop()
                        on_commit()

                def on_pwr(checked: bool) -> None:
                    self._mon_edit_ts[m_id] = time.monotonic()
                    btn.setIcon(self._make_power_icon(checked))
                    try:
                        err = str(self._iface().SetMonitorProperty(m_id, "power", 1 if checked else 0))
                        if err:
                            self._set_error(err)
                    except Exception as e:
                        self._set_error(str(e))

                slider.valueChanged.connect(on_val)
                slider.sliderReleased.connect(on_released)
                timer.timeout.connect(on_commit)
                btn.toggled.connect(on_pwr)

            make_handlers(mon_id, vl, sl, deb, pbtn)
            cl.addWidget(sl)
            self._displays_layout.addWidget(card)
            self._mon_widgets[mon_id] = {"slider": sl, "vl": vl, "pbtn": pbtn}

        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        max_h = int(screen.availableGeometry().height() * 0.80) if screen else 720
        self.setMaximumHeight(max_h)
        self.adjustSize()

    # ------------------------------------------------------------------
    # Event handlers
    # ------------------------------------------------------------------

    def _on_power_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        self._power = checked
        self._update_dot()
        try:
            self._set_error(str(self._iface().SetPower(bool(checked))))
        except Exception as e:
            self._set_error(str(e))

    def _on_hsv_slider_moved(self) -> None:
        if self._syncing:
            return
        self._hue = float(self._hue_slider.value())
        self._bri = self._bri_slider.value() / 100.0
        self._sat = self._sat_slider.value() / 100.0
        self._bri_val_lbl.setText(f"{self._bri_slider.value()}%")
        self._sat_val_lbl.setText(f"{self._sat_slider.value()}%")
        self._power = True
        self._fading = False
        self._ambient = False
        self._syncing = True
        self._power_chk.setChecked(True)
        self._fade_chk.setChecked(False)
        self._ambient_chk.setChecked(False)
        self._period_slider.setVisible(False)
        self._period_lbl.setVisible(False)
        self._syncing = False
        self._update_dot()
        self._hsv_timer.start()

    def _commit_hsv(self) -> None:
        try:
            if self._fading:
                err = str(self._iface().SetFade(True, float(self._period), float(self._bri)))
            else:
                err = str(self._iface().SetHSV(float(self._hue), float(self._sat), float(self._bri)))
            self._set_error(err)
        except Exception as e:
            self._set_error(str(e))

    def _apply_swatch(self, hue_val: float, sat_val: float) -> None:
        self._syncing = True
        self._hue = hue_val
        self._sat = sat_val
        self._hue_slider.setValue(int(hue_val))
        self._sat_slider.setValue(int(round(sat_val * 100)))
        self._sat_val_lbl.setText(f"{int(round(sat_val * 100))}%")
        self._power = True
        self._fading = False
        self._ambient = False
        self._power_chk.setChecked(True)
        self._fade_chk.setChecked(False)
        self._ambient_chk.setChecked(False)
        self._period_slider.setVisible(False)
        self._period_lbl.setVisible(False)
        self._syncing = False
        self._update_dot()
        self._commit_hsv()

    def _on_fade_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        self._fading = checked
        if checked:
            self._power = True
            self._syncing = True
            self._power_chk.setChecked(True)
            self._syncing = False
        self._period_slider.setVisible(checked)
        self._period_lbl.setVisible(checked)
        self.adjustSize()
        try:
            self._set_error(str(self._iface().SetFade(bool(checked), float(self._period), float(self._bri))))
        except Exception as e:
            self._set_error(str(e))

    def _on_period_changed(self, val: int) -> None:
        if self._syncing:
            return
        self._period = float(val)
        self._period_lbl.setText(f"{val}s")
        if self._fading:
            self._hsv_timer.start()

    def _on_kbd_power_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        self._kbd_power = checked
        self._kbd_controls.setVisible(checked)
        self.adjustSize()
        try:
            self._set_error(str(self._iface().SetKeyboardPower(bool(checked))))
        except Exception as e:
            self._set_error(str(e))

    def _on_kbd_sync_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        self._sync_kbd = checked
        self._kbd_hue_box.setVisible(not checked)
        self._kbd_eff_row.setVisible(not checked)
        self.adjustSize()
        try:
            self._set_error(str(self._iface().SetKeyboardSync(bool(checked))))
        except Exception as e:
            self._set_error(str(e))

    def _on_kbd_hue_moved(self, val: int) -> None:
        if self._syncing:
            return
        self._kbd_hue = float(val)
        self._kbd_hsv_timer.start()

    def _commit_kbd_hsv(self) -> None:
        try:
            self._set_error(str(self._iface().SetKeyboardHSV(float(self._kbd_hue), float(self._kbd_sat), float(self._kbd_bri))))
        except Exception as e:
            self._set_error(str(e))

    def _on_kbd_bri_moved(self, val: int) -> None:
        if self._syncing:
            return
        self._kbd_bri = val / 100.0
        self._kbd_bri_lbl.setText(f"{val}%")
        self._kbd_timer.start()

    def _commit_kbd_bri(self) -> None:
        try:
            self._set_error(str(self._iface().SetKeyboardBrightness(float(self._kbd_bri))))
        except Exception as e:
            self._set_error(str(e))

    def _on_kbd_effect_selected(self, idx: int) -> None:
        eff_id = int(self._kbd_eff_combo.itemData(idx))
        try:
            self._set_error(str(self._iface().SetKeyboardEffect(eff_id, 0.5)))
        except Exception as e:
            self._set_error(str(e))

    def _on_kbd_save_eeprom(self) -> None:
        try:
            self._set_error(str(self._iface().SaveKeyboardEEPROM()))
        except Exception as e:
            self._set_error(str(e))

    def _poll_tick(self) -> None:
        if self.isVisible() and (self._fading or self._ambient) and not self._hue_slider.isSliderDown():
            self.refresh_rgb_state()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._poll_timer.start()

    def hideEvent(self, event) -> None:
        self._poll_timer.stop()
        super().hideEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape and self.popup_mode:
            self.close()
            return
        super().keyPressEvent(event)

    def event(self, ev) -> bool:
        if self.popup_mode and ev.type() == QEvent.Type.WindowDeactivate:
            self.close()
        return super().event(ev)


def run_popup_toggle() -> int:
    """Toggle a single floating popover instance using a local Unix domain socket."""
    sock_path = get_ipc_socket_path()
    if sock_path.exists():
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as client:
                client.sendto(b"CLOSE", str(sock_path))
                return 0
        except OSError:
            sock_path.unlink(missing_ok=True)

    server = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    server.bind(str(sock_path))
    server.setblocking(False)

    app = QApplication(sys.argv)
    app.setDesktopFileName("luxpane-popup")
    win = ControlPanelWindow(popup_mode=True)

    # Position near mouse cursor on X11; Wayland compositors apply window rules on app_id.
    pos = QCursor.pos()
    screen = QGuiApplication.screenAt(pos) or QGuiApplication.primaryScreen()
    win.adjustSize()
    if screen and not pos.isNull():
        geo = screen.availableGeometry()
        x = max(geo.left() + 8, min(pos.x() - win.width() // 2, geo.right() - win.width() - 8))
        y = max(geo.top() + 8, min(pos.y() + 12, geo.bottom() - win.height() - 8))
        win.move(QPoint(x, y))

    ipc_timer = QTimer()
    ipc_timer.setInterval(80)

    def check_ipc() -> None:
        try:
            data = server.recv(32)
            if data == b"CLOSE":
                app.quit()
        except BlockingIOError:
            pass

    ipc_timer.timeout.connect(check_ipc)
    ipc_timer.start()

    try:
        win.show()
        win.raise_()
        win.activateWindow()
        return app.exec()
    finally:
        server.close()
        sock_path.unlink(missing_ok=True)


def run_tray() -> int:
    """Run as a persistent StatusNotifier / XEmbed system tray applet."""
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setDesktopFileName("luxpane-tray")

    win = ControlPanelWindow(popup_mode=True)
    tray = QSystemTrayIcon(render_tray_icon(QColor("#00d9ff"), True), app)
    tray.setToolTip("LuxPane")

    def on_visual(col: QColor, power: bool) -> None:
        tray.setIcon(render_tray_icon(col, power))

    win.on_visual_state_changed = on_visual
    win.refresh_rgb_state()

    menu = QMenu()
    act_open = QAction("Open Controls", menu)
    act_power = QAction("Toggle RGB Power", menu)
    act_quit = QAction("Quit", menu)

    def toggle_window() -> None:
        if win.isVisible():
            win.hide()
        else:
            win.refresh_all()
            pos = QCursor.pos()
            screen = QGuiApplication.screenAt(pos) or QGuiApplication.primaryScreen()
            win.adjustSize()
            if screen and not pos.isNull():
                geo = screen.availableGeometry()
                x = max(geo.left() + 8, min(pos.x() - win.width() // 2, geo.right() - win.width() - 8))
                y = max(geo.top() + 8, min(pos.y() + 12, geo.bottom() - win.height() - 8))
                win.move(QPoint(x, y))
            win.show()
            win.raise_()
            win.activateWindow()

    def toggle_power() -> None:
        win._on_power_toggled(not win._power)
        win.refresh_rgb_state()

    act_open.triggered.connect(toggle_window)
    act_power.triggered.connect(toggle_power)
    act_quit.triggered.connect(app.quit)
    menu.addAction(act_open)
    menu.addAction(act_power)
    menu.addSeparator()
    menu.addAction(act_quit)
    tray.setContextMenu(menu)

    def on_activated(reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            toggle_window()
        elif reason == QSystemTrayIcon.ActivationReason.MiddleClick:
            toggle_power()

    tray.activated.connect(on_activated)

    class TrayWheelFilter(QWidget):
        """Accumulates mouse wheel and smooth trackpad two-finger scroll deltas on tray icons."""

        def __init__(self) -> None:
            super().__init__()
            self._accum = 0.0
            self._pending = 0
            self._flush_timer = QTimer(self)
            self._flush_timer.setSingleShot(True)
            self._flush_timer.setInterval(28)
            self._flush_timer.timeout.connect(self._flush)

        def _flush(self) -> None:
            if self._pending == 0:
                return
            delta = self._pending
            self._pending = 0
            try:
                win._iface().AdjustAllMonitorsBrightness(
                    int(delta),
                    True,
                    reply_handler=lambda *_: None,
                    error_handler=lambda *_: None,
                )
            except Exception:
                pass

        def eventFilter(self, obj: object, event: QEvent) -> bool:
            if event.type() == QEvent.Type.Wheel:
                ad = event.angleDelta()  # type: ignore[attr-defined]
                pd = event.pixelDelta()  # type: ignore[attr-defined]
                if ad.y() != 0 or ad.x() != 0:
                    raw = float(ad.y() if ad.y() != 0 else -ad.x())
                else:
                    raw = float(pd.y() if pd.y() != 0 else -pd.x()) * 8.0
                if getattr(event, "isInverted", lambda: False)():
                    raw = -raw
                self._accum += raw
                step = int(self._accum / 24.0)
                if step != 0:
                    self._accum -= step * 24.0
                    self._pending += step
                    if not self._flush_timer.isActive():
                        self._flush_timer.start()
                return True
            return False

    wheel_filter = TrayWheelFilter()
    tray.installEventFilter(wheel_filter)
    tray.show()
    return app.exec()


def main() -> int:
    parser = argparse.ArgumentParser(description="LuxPane PyQt6 control popover and system tray UI.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--toggle", action="store_true", help="Toggle floating popover (for Waybar / Hyprland / Sway)")
    group.add_argument("--tray", action="store_true", help="Run persistent system tray icon (XFCE / Cinnamon / i3 / Waybar tray)")
    args = parser.parse_args()

    if args.tray:
        return run_tray()
    return run_popup_toggle()


if __name__ == "__main__":
    raise SystemExit(main())
