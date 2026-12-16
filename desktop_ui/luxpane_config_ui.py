#!/usr/bin/env python3
"""
LuxPane Settings & Configuration GUI (PyQt6).

Provides a dedicated dark-themed configuration dialog over session D-Bus
(`com.local.LGUltraGearRGB`) for:
- Keyboard target selection (External QMK, Internal Laptop if lid open, or Both)
- Automatic display dimming schedule (NOAA Sunrise/Sunset or Custom HH:MM times)
- Home Assistant (REST & MQTT), WLED, and HyperHDR / Hyperion / HyperK setup
- LG webOS SSAP & Samsung Tizen Smart TV pairing and network control
- One-click Local & LAN device discovery (HyperHDR, Hyperion, WLED, HA, LG/Samsung TVs)
- General daemon settings (Lock Auto-Off, Ambient FPS, Resume recovery delay)
"""

from __future__ import annotations

import json
import sys
import threading
import webbrowser

import dbus
from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

BUS_NAME = "com.local.LGUltraGearRGB"
OBJ_PATH = "/com/local/LGUltraGearRGB"
IFACE_NAME = "com.local.LGUltraGearRGB"


class LuxPaneConfigWindow(QWidget):
    lan_scan_done = pyqtSignal(list)
    pair_done = pyqtSignal(str)
    hue_zones_done = pyqtSignal(object)
    ha_lights_done = pyqtSignal(object)
    openrgb_done = pyqtSignal(object)
    save_done = pyqtSignal(str)

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("LuxPane Settings")
        self.setMinimumSize(780, 620)
        self._bus = dbus.SessionBus()
        self._accessories: list[dict] = []
        self._tvs: list[dict] = []
        self._rules: list[dict] = []
        self._discovered: list[dict] = []
        self._hue_zones: list[dict] = []

        self._apply_style()
        self._build_ui()
        self.lan_scan_done.connect(self._on_lan_scan_done)
        self.pair_done.connect(self._on_pair_done)
        self.hue_zones_done.connect(self._on_hue_zones_done)
        self.ha_lights_done.connect(self._on_ha_lights_done)
        self.openrgb_done.connect(self._on_openrgb_done)
        self.save_done.connect(self._on_save_done)
        self.load_config()

    def _iface(self) -> dbus.Interface:
        obj = self._bus.get_object(BUS_NAME, OBJ_PATH)
        return dbus.Interface(obj, IFACE_NAME)

    def _apply_style(self) -> None:
        self.setStyleSheet(
            """
            QWidget {
                background-color: #151820;
                color: #e5e9f0;
                font-size: 13px;
            }
            QGroupBox {
                border: 1px solid #2e3442;
                border-radius: 8px;
                margin-top: 10px;
                padding: 12px 10px 10px 10px;
                font-weight: bold;
                color: #88c0d0;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                left: 10px;
                padding: 0 4px;
            }
            QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QListWidget {
                background-color: #1f2430;
                color: #e5e9f0;
                border: 1px solid #3b4252;
                border-radius: 5px;
                padding: 4px 7px;
            }
            QPushButton {
                background-color: #262c3a;
                color: #e5e9f0;
                border: 1px solid #3b4252;
                border-radius: 5px;
                padding: 6px 12px;
            }
            QPushButton:hover { border-color: #88c0d0; }
            QPushButton#primaryBtn {
                background-color: #2563eb;
                border-color: #3b82f6;
                color: #ffffff;
                font-weight: bold;
            }
            QCheckBox { color: #e5e9f0; spacing: 6px; }
            QLabel[muted="true"] { color: #9aa3b2; font-size: 12px; font-weight: normal; }
            QListWidget#navSidebar {
                background-color: #10131a;
                border: 1px solid #262c3a;
                border-radius: 8px;
                padding: 4px;
                outline: 0;
            }
            QListWidget#navSidebar::item {
                padding: 10px 12px;
                border-radius: 6px;
                margin: 2px 0;
                color: #b8c2d4;
                font-weight: 500;
            }
            QListWidget#navSidebar::item:hover {
                background-color: #1c2230;
                color: #ffffff;
            }
            QListWidget#navSidebar::item:selected {
                background-color: #2563eb;
                color: #ffffff;
                font-weight: bold;
            }
            QLabel[pill="ok"] {
                background-color: #143326;
                color: #4ade80;
                border: 1px solid #1f5c41;
                border-radius: 10px;
                padding: 2px 9px;
                font-size: 11px;
                font-weight: bold;
            }
            QLabel[pill="warn"] {
                background-color: #3b2614;
                color: #fbbf24;
                border: 1px solid #6b431d;
                border-radius: 10px;
                padding: 2px 9px;
                font-size: 11px;
                font-weight: bold;
            }
            QLabel[pill="off"] {
                background-color: #1f2430;
                color: #9aa3b2;
                border: 1px solid #32394a;
                border-radius: 10px;
                padding: 2px 9px;
                font-size: 11px;
            }
            """
        )

    def _set_pill(self, lbl: QLabel, state: str, text: str) -> None:
        lbl.setText(text)
        lbl.setProperty("pill", state)
        lbl.style().unpolish(lbl)
        lbl.style().polish(lbl)

    def _make_scroll_page(self) -> tuple[QScrollArea, QVBoxLayout]:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(4, 2, 8, 8)
        lay.setSpacing(12)
        scroll.setWidget(body)
        return scroll, lay

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)
        outer.setSpacing(10)

        # Top live connection status pills bar
        pill_bar = QHBoxLayout()
        pill_bar.setSpacing(8)
        self._pill_daemon = QLabel("Daemon: Checking...")
        self._pill_ha = QLabel("HA MQTT: Disabled")
        self._pill_orgb = QLabel("OpenRGB: Disabled")
        self._pill_hdr = QLabel("Auto-Profiles: Idle")
        for p in (self._pill_daemon, self._pill_ha, self._pill_orgb, self._pill_hdr):
            p.setProperty("pill", "off")
            pill_bar.addWidget(p)
        pill_bar.addStretch(1)
        outer.addLayout(pill_bar)

        # Main split: left category sidebar + right stacked pages
        split = QHBoxLayout()
        split.setSpacing(12)

        self._nav = QListWidget()
        self._nav.setObjectName("navSidebar")
        self._nav.setFixedWidth(185)
        for title in (
            "General & Schedule",
            "Accessories & Hue",
            "Smart TVs",
            "Automation & OLED",
            "HA MQTT & PC RGB",
        ):
            self._nav.addItem(title)

        self._pages = QStackedWidget()
        self._nav.currentRowChanged.connect(self._pages.setCurrentIndex)
        split.addWidget(self._nav)
        split.addWidget(self._pages, 1)
        outer.addLayout(split, 1)

        page_gen, lay_gen = self._make_scroll_page()
        page_acc, lay_acc = self._make_scroll_page()
        page_tv, lay_tv = self._make_scroll_page()
        page_auto, lay_auto = self._make_scroll_page()
        page_net, lay_net = self._make_scroll_page()
        for pg in (page_gen, page_acc, page_tv, page_auto, page_net):
            self._pages.addWidget(pg)
        self._nav.setCurrentRow(0)
        layout = lay_gen

        # ---- 1. Keyboard & General ----
        grp_gen = QGroupBox("Keyboard Target && General")
        fg = QFormLayout(grp_gen)
        self._kbd_target = QComboBox()
        self._kbd_target.addItem("External QMK Keyboard Only", "external")
        self._kbd_target.addItem("Internal Laptop Keyboard (Lid Open Only)", "internal")
        self._kbd_target.addItem("Both External & Internal (Lid Open Only)", "both")
        fg.addRow("Keyboard Lighting Target:", self._kbd_target)

        self._lid_lbl = QLabel("Checking lid status...")
        self._lid_lbl.setProperty("muted", True)
        fg.addRow("Laptop Lid / Backlight:", self._lid_lbl)

        self._lock_auto = QCheckBox("Auto-Off LEDs on Screen Lock (restore on unlock)")
        fg.addRow("", self._lock_auto)

        self._scroll_target = QComboBox()
        self._scroll_target.addItem("All Active Monitors (Default)", "all")
        self._scroll_target.addItem("Monitor Containing Scrolled Widget Only", "widget_screen")
        fg.addRow("Tray Scroll Brightness Target:", self._scroll_target)

        self._scroll_rev = QCheckBox("Reverse tray scroll brightness direction")
        fg.addRow("", self._scroll_rev)

        self._ambient_fps = QSpinBox()
        self._ambient_fps.setRange(4, 30)
        self._ambient_fps.setSuffix(" fps")
        fg.addRow("Ambient Mode Capture Rate:", self._ambient_fps)

        self._resume_ms = QSpinBox()
        self._resume_ms.setRange(300, 10000)
        self._resume_ms.setSingleStep(100)
        self._resume_ms.setSuffix(" ms")
        fg.addRow("Sleep/Resume USB Delay:", self._resume_ms)
        layout.addWidget(grp_gen)

        # ---- 2. Display Dimming Schedule ----
        grp_sched = QGroupBox("Display Brightness Schedule (Sunrise/Sunset or Custom)")
        fs = QFormLayout(grp_sched)
        self._sched_en = QCheckBox("Enable automatic display dimming schedule")
        fs.addRow("", self._sched_en)

        self._sched_mode = QComboBox()
        self._sched_mode.addItem("Sunrise / Sunset (Local Solar)", "solar")
        self._sched_mode.addItem("Custom Times (HH:MM)", "custom")
        self._sched_mode.currentIndexChanged.connect(self._update_sched_fields)
        fs.addRow("Schedule Mode:", self._sched_mode)

        self._lat = QDoubleSpinBox()
        self._lat.setRange(-90.0, 90.0)
        self._lat.setDecimals(4)
        self._lon = QDoubleSpinBox()
        self._lon.setRange(-180.0, 180.0)
        self._lon.setDecimals(4)
        coord_row = QHBoxLayout()
        coord_row.addWidget(QLabel("Lat:"))
        coord_row.addWidget(self._lat)
        coord_row.addWidget(QLabel("Lon:"))
        coord_row.addWidget(self._lon)
        self._coord_w = QWidget()
        self._coord_w.setLayout(coord_row)
        fs.addRow("Coordinates:", self._coord_w)

        self._day_time = QLineEdit("07:00")
        self._night_time = QLineEdit("21:00")
        time_row = QHBoxLayout()
        time_row.addWidget(QLabel("Day:"))
        time_row.addWidget(self._day_time)
        time_row.addWidget(QLabel("Night:"))
        time_row.addWidget(self._night_time)
        self._time_w = QWidget()
        self._time_w.setLayout(time_row)
        fs.addRow("Custom Times:", self._time_w)

        self._day_bri = QSpinBox()
        self._day_bri.setRange(0, 100)
        self._day_bri.setSuffix("%")
        self._night_bri = QSpinBox()
        self._night_bri.setRange(0, 100)
        self._night_bri.setSuffix("%")
        bri_row = QHBoxLayout()
        bri_row.addWidget(QLabel("Day:"))
        bri_row.addWidget(self._day_bri)
        bri_row.addWidget(QLabel("Night:"))
        bri_row.addWidget(self._night_bri)
        fs.addRow("Target Brightness:", bri_row)

        self._ramp_min = QSpinBox()
        self._ramp_min.setRange(1, 180)
        self._ramp_min.setSuffix(" min")
        fs.addRow("Transition Ramp:", self._ramp_min)

        self._warm_rgb = QCheckBox("Shift RGB lighting to warm amber at night")
        fs.addRow("", self._warm_rgb)

        self._sched_summary = QLabel("")
        self._sched_summary.setProperty("muted", True)
        fs.addRow("Computed Schedule:", self._sched_summary)
        layout.addWidget(grp_sched)
        lay_gen.addStretch(1)

        # ---- 3. Local & LAN Auto-Discovery ----
        layout = lay_acc
        grp_lan = QGroupBox("Local && LAN Auto-Discovery (HyperHDR / Hyperion / WLED / HA / Smart TVs)")
        lv = QVBoxLayout(grp_lan)
        scan_bar = QHBoxLayout()
        self._scan_btn = QPushButton("Scan Localhost && LAN")
        self._scan_btn.clicked.connect(self._start_lan_scan)
        self._add_disc_btn = QPushButton("Add Selected Device")
        self._add_disc_btn.clicked.connect(self._add_discovered_device)
        scan_bar.addWidget(self._scan_btn)
        scan_bar.addWidget(self._add_disc_btn)
        scan_bar.addStretch(1)
        lv.addLayout(scan_bar)
        self._disc_list = QListWidget()
        self._disc_list.setMaximumHeight(110)
        lv.addWidget(self._disc_list)
        layout.addWidget(grp_lan)

        # ---- 4. Home Assistant / MQTT / WLED / HyperHDR Accessories ----
        grp_acc = QGroupBox("Home Assistant, MQTT, WLED && HyperHDR / Hyperion Accessories")
        av = QVBoxLayout(grp_acc)
        self._acc_list = QListWidget()
        self._acc_list.setMaximumHeight(110)
        self._acc_list.currentRowChanged.connect(self._on_accessory_selected)
        av.addWidget(self._acc_list)

        af = QFormLayout()
        self._acc_type = QComboBox()
        self._acc_type.addItem("Home Assistant REST", "homeassistant_rest")
        self._acc_type.addItem("Home Assistant / ESPHome MQTT", "homeassistant_mqtt")
        self._acc_type.addItem("WLED (ESP8266/ESP32)", "wled")
        self._acc_type.addItem("HyperHDR / Hyperion / HyperK", "hyperhdr")
        self._acc_type.addItem("Vobot Mini Dock (UDP :19520)", "vobot_mini_dock")
        af.addRow("Type:", self._acc_type)
        self._acc_name = QLineEdit()
        self._acc_name.setPlaceholderText("Desk Lamp / HyperHDR / WLED Strip")
        af.addRow("Name:", self._acc_name)
        self._acc_host = QLineEdit()
        self._acc_host.setPlaceholderText("192.168.1.50 or http://homeassistant.local:8123")
        af.addRow("Host / URL:", self._acc_host)
        self._acc_port = QSpinBox()
        self._acc_port.setRange(1, 65535)
        self._acc_port.setValue(8090)
        af.addRow("Port (MQTT/HyperHDR):", self._acc_port)
        self._acc_entity = QLineEdit()
        self._acc_entity.setPlaceholderText("light.desk_lamp or homeassistant/light/desk/set")
        af.addRow("Entity ID / MQTT Topic:", self._acc_entity)
        self._acc_token = QLineEdit()
        self._acc_token.setEchoMode(QLineEdit.EchoMode.Password)
        self._acc_token.setPlaceholderText("HA Long-Lived Token / MQTT Password / Hyperion Token")
        af.addRow("Token / Password:", self._acc_token)
        self._ha_picker = QComboBox()
        self._ha_picker.currentIndexChanged.connect(self._on_ha_light_picked)
        ha_fetch_btn = QPushButton("Fetch HA Lights")
        ha_fetch_btn.setToolTip("Test Home Assistant URL + Token and list all light.* entities")
        ha_fetch_btn.clicked.connect(self._fetch_ha_lights)
        ha_row = QHBoxLayout()
        ha_row.addWidget(ha_fetch_btn)
        ha_row.addWidget(self._ha_picker, 1)
        af.addRow("HA Quick Picker:", ha_row)
        self._acc_user = QLineEdit()
        self._acc_user.setPlaceholderText("MQTT username (optional)")
        af.addRow("Username (MQTT):", self._acc_user)
        av.addLayout(af)

        ab = QHBoxLayout()
        add_acc_btn = QPushButton("Add Accessory")
        add_acc_btn.clicked.connect(self._add_accessory)
        upd_acc_btn = QPushButton("Update Selected")
        upd_acc_btn.clicked.connect(self._update_accessory)
        tog_acc_btn = QPushButton("Enable / Disable")
        tog_acc_btn.clicked.connect(self._toggle_accessory_enabled)
        rm_acc_btn = QPushButton("Remove Selected")
        rm_acc_btn.clicked.connect(self._remove_accessory)
        ab.addWidget(add_acc_btn)
        ab.addWidget(upd_acc_btn)
        ab.addWidget(tog_acc_btn)
        ab.addWidget(rm_acc_btn)
        ab.addStretch(1)
        av.addLayout(ab)
        layout.addWidget(grp_acc)

        # ---- 4b. Philips Hue Bridge & Zones ----
        grp_hue = QGroupBox("Philips Hue Bridge && Zone Control (CLIP v2)")
        hf = QFormLayout(grp_hue)
        self._hue_ip = QLineEdit()
        self._hue_ip.setPlaceholderText("192.168.1.40 (or use Scan LAN above)")
        hf.addRow("Hue Bridge IP:", self._hue_ip)

        hue_btn_row = QHBoxLayout()
        pair_hue_btn = QPushButton("Pair Bridge (Press Link Button First)")
        pair_hue_btn.clicked.connect(self._pair_hue)
        load_zones_btn = QPushButton("Load Zones / Rooms")
        load_zones_btn.clicked.connect(self._load_hue_zones)
        hue_btn_row.addWidget(pair_hue_btn)
        hue_btn_row.addWidget(load_zones_btn)
        hue_btn_row.addStretch(1)
        hf.addRow("", hue_btn_row)

        self._hue_zone_combo = QComboBox()
        add_hue_btn = QPushButton("Add Hue Zone")
        add_hue_btn.clicked.connect(self._add_hue_zone)
        zone_row = QHBoxLayout()
        zone_row.addWidget(self._hue_zone_combo, 1)
        zone_row.addWidget(add_hue_btn)
        hf.addRow("Zone / Room:", zone_row)
        layout.addWidget(grp_hue)
        lay_acc.addStretch(1)

        # ---- 5. Smart TVs (LG webOS SSAP / Samsung Tizen) ----
        layout = lay_tv
        grp_tv = QGroupBox("Smart TVs Connected as Monitors (LG webOS SSAP / Samsung Tizen)")
        tvv = QVBoxLayout(grp_tv)
        self._tv_list = QListWidget()
        self._tv_list.setMaximumHeight(90)
        self._tv_list.currentRowChanged.connect(self._on_tv_selected)
        tvv.addWidget(self._tv_list)

        tf = QFormLayout()
        self._tv_type = QComboBox()
        self._tv_type.addItem("LG webOS TV (LG Connect Apps / SSAP)", "lg_webos")
        self._tv_type.addItem("Samsung Smart TV (Tizen WebSocket)", "samsung_tizen")
        tf.addRow("TV Platform:", self._tv_type)
        self._tv_name = QLineEdit()
        self._tv_name.setPlaceholderText("LG OLED C3 / Samsung S90C")
        tf.addRow("Display Name:", self._tv_name)
        self._tv_ip = QLineEdit()
        self._tv_ip.setPlaceholderText("192.168.1.80")
        tf.addRow("TV LAN IP:", self._tv_ip)
        tvv.addLayout(tf)

        tb = QHBoxLayout()
        add_tv_btn = QPushButton("Add TV")
        add_tv_btn.clicked.connect(self._add_tv)
        pair_tv_btn = QPushButton("Pair TV (Accept on Screen)")
        pair_tv_btn.clicked.connect(self._pair_tv)
        wake_tv_btn = QPushButton("Wake TV (WoL)")
        wake_tv_btn.setToolTip("Send Wake-on-LAN magic packet to the TV's MAC address (resolved from IP/ARP)")
        wake_tv_btn.clicked.connect(self._wake_tv)
        svc_tv_btn = QPushButton("Open LG Service Menu")
        svc_tv_btn.setToolTip("Open LG webOS InStart Service Menu over LAN via SSAP (default PIN: 0413)")
        svc_tv_btn.clicked.connect(self._open_lg_service_menu)
        rm_tv_btn = QPushButton("Remove Selected")
        rm_tv_btn.clicked.connect(self._remove_tv)
        tb.addWidget(add_tv_btn)
        tb.addWidget(pair_tv_btn)
        tb.addWidget(wake_tv_btn)
        tb.addWidget(svc_tv_btn)
        tb.addWidget(rm_tv_btn)
        tb.addStretch(1)
        tvv.addLayout(tb)
        layout.addWidget(grp_tv)
        lay_tv.addStretch(1)

        # ---- 6. Per-App, Fullscreen & HDR Auto-Profiles ----
        layout = lay_auto
        grp_ap = QGroupBox("Per-App, Fullscreen && HDR Auto-Profiles")
        apv = QVBoxLayout(grp_ap)
        apf = QFormLayout()
        self._ap_en = QCheckBox("Enable automatic per-app, fullscreen && HDR profiles")
        apf.addRow("", self._ap_en)
        self._ap_hdr_en = QCheckBox("Detect HDR mode && apply D65 6500K OLED reference bias light")
        apf.addRow("", self._ap_hdr_en)
        self._ap_hdr_bri = QSpinBox()
        self._ap_hdr_bri.setRange(5, 100)
        self._ap_hdr_bri.setSuffix("%")
        apf.addRow("HDR Bias Brightness:", self._ap_hdr_bri)
        self._ap_fs_scene = QComboBox()
        for label, val in (
            ("None (Keep Current)", ""),
            ("Ambient Mode", "ambient"),
            ("Night Scene", "night"),
            ("Dark Scene", "dark"),
            ("Focus Scene", "focus"),
            ("Day Scene", "day"),
        ):
            self._ap_fs_scene.addItem(label, val)
        apf.addRow("Any Fullscreen Window:", self._ap_fs_scene)
        self._ap_restore = QCheckBox("Restore previous lighting when exiting matched app/fullscreen")
        apf.addRow("", self._ap_restore)
        apv.addLayout(apf)

        self._rule_list = QListWidget()
        self._rule_list.setMaximumHeight(82)
        apv.addWidget(self._rule_list)

        rf = QHBoxLayout()
        self._rule_name = QLineEdit()
        self._rule_name.setPlaceholderText("Rule Name (e.g. Games)")
        self._rule_match = QLineEdit()
        self._rule_match.setPlaceholderText("Regex (e.g. steam_app|mpv)")
        self._rule_act = QComboBox()
        for label, val in (
            ("Ambient", "ambient"),
            ("Focus", "focus"),
            ("Night", "night"),
            ("Dark", "dark"),
            ("Day", "day"),
        ):
            self._rule_act.addItem(label, val)
        self._rule_fs = QCheckBox("Fullscreen only")
        rf.addWidget(self._rule_name, 1)
        rf.addWidget(self._rule_match, 2)
        rf.addWidget(self._rule_act)
        rf.addWidget(self._rule_fs)
        apv.addLayout(rf)

        rb = QHBoxLayout()
        add_rule_btn = QPushButton("Add App Rule")
        add_rule_btn.clicked.connect(self._add_app_rule)
        rm_rule_btn = QPushButton("Remove Selected Rule")
        rm_rule_btn.clicked.connect(self._remove_app_rule)
        rb.addWidget(add_rule_btn)
        rb.addWidget(rm_rule_btn)
        rb.addStretch(1)
        apv.addLayout(rb)
        layout.addWidget(grp_ap)

        # ---- 7. OLED Care & Smart TV Power Sync ----
        grp_oled = QGroupBox("OLED Care && Smart TV Wake/Sleep Sync")
        of = QFormLayout(grp_oled)
        self._oled_idle_en = QCheckBox("Enable OLED Idle Dimmer / Blackout (respects video playback inhibitors)")
        of.addRow("", self._oled_idle_en)
        idle_row = QHBoxLayout()
        self._oled_min = QSpinBox()
        self._oled_min.setRange(1, 120)
        self._oled_min.setSuffix(" min")
        self._oled_bri = QSpinBox()
        self._oled_bri.setRange(0, 50)
        self._oled_bri.setSuffix("%")
        idle_row.addWidget(QLabel("After:"))
        idle_row.addWidget(self._oled_min)
        idle_row.addWidget(QLabel("Dim Displays To:"))
        idle_row.addWidget(self._oled_bri)
        idle_row.addStretch(1)
        of.addRow("Idle Threshold:", idle_row)
        self._oled_tv_off = QCheckBox("Turn off paired LG webOS TV panel pixels while idle (keeps HDMI HPD alive)")
        of.addRow("", self._oled_tv_off)
        self._oled_rgb_off = QCheckBox("Turn off Desk && Accessory RGB while idle")
        of.addRow("", self._oled_rgb_off)
        self._oled_tv_sync = QCheckBox("Auto Wake (WoL + SSAP) && Sleep paired Smart TVs with PC Sleep / Lock")
        of.addRow("", self._oled_tv_sync)
        layout.addWidget(grp_oled)

        # ---- 7b. XR Glasses Face-Removal Automation ----
        grp_xr_wear = QGroupBox("XR Glasses Face-Removal Automation")
        xwf = QFormLayout(grp_xr_wear)
        self._xr_wear_en = QCheckBox("Enable XR proximity wear-off detection")
        xwf.addRow("", self._xr_wear_en)
        self._xr_wear_pause = QCheckBox("Pause media ONLY if playing full-screen on the XR glasses display")
        xwf.addRow("", self._xr_wear_pause)
        self._xr_wear_audio = QCheckBox("Restore previous default audio device if glasses were active default")
        xwf.addRow("", self._xr_wear_audio)
        resume_row = QHBoxLayout()
        self._xr_resume_en = QCheckBox("Resume media I paused when glasses are put back on, after")
        self._xr_resume_s = QDoubleSpinBox()
        self._xr_resume_s.setRange(0.0, 60.0)
        self._xr_resume_s.setSingleStep(0.5)
        self._xr_resume_s.setSuffix(" s")
        resume_row.addWidget(self._xr_resume_en)
        resume_row.addWidget(self._xr_resume_s)
        resume_row.addStretch(1)
        xwf.addRow("", resume_row)
        pause_row = QHBoxLayout()
        pause_row.addWidget(QLabel("Wait before pausing media:"))
        self._xr_pause_s = QDoubleSpinBox()
        self._xr_pause_s.setRange(0.0, 60.0)
        self._xr_pause_s.setSingleStep(0.5)
        self._xr_pause_s.setSuffix(" s")
        pause_row.addWidget(self._xr_pause_s)
        pause_row.addStretch(1)
        xwf.addRow("", pause_row)
        off_row = QHBoxLayout()
        self._xr_off_en = QCheckBox("Turn glasses off after being removed for")
        self._xr_off_min = QDoubleSpinBox()
        self._xr_off_min.setRange(0.1, 240.0)
        self._xr_off_min.setSingleStep(0.5)
        self._xr_off_min.setSuffix(" min")
        off_row.addWidget(self._xr_off_en)
        off_row.addWidget(self._xr_off_min)
        off_row.addStretch(1)
        xwf.addRow("", off_row)
        self._xr_on_en = QCheckBox("Turn glasses back on when worn again")
        xwf.addRow("", self._xr_on_en)
        self._xr_wear_status = QLabel("Waiting for XR glasses...")
        self._xr_wear_status.setProperty("muted", True)
        self._xr_wear_status.setWordWrap(True)
        xwf.addRow("Status:", self._xr_wear_status)
        layout.addWidget(grp_xr_wear)
        lay_auto.addStretch(1)

        # ---- 8. Home Assistant Bi-Directional MQTT Discovery ----
        layout = lay_net
        grp_hab = QGroupBox("Home Assistant Two-Way MQTT Discovery (Expose PC as HA Device)")
        hbf = QFormLayout(grp_hab)
        self._hab_en = QCheckBox("Expose LuxPane monitors, RGB, keyboard && scenes to Home Assistant via MQTT")
        hbf.addRow("", self._hab_en)
        hb_host_row = QHBoxLayout()
        self._hab_host = QLineEdit()
        self._hab_host.setPlaceholderText("192.168.1.20 or homeassistant.local")
        self._hab_port = QSpinBox()
        self._hab_port.setRange(1, 65535)
        self._hab_port.setValue(1883)
        hb_host_row.addWidget(self._hab_host, 1)
        hb_host_row.addWidget(QLabel("Port:"))
        hb_host_row.addWidget(self._hab_port)
        hbf.addRow("MQTT Broker:", hb_host_row)
        hb_auth_row = QHBoxLayout()
        self._hab_user = QLineEdit()
        self._hab_user.setPlaceholderText("MQTT Username (optional)")
        self._hab_pass = QLineEdit()
        self._hab_pass.setEchoMode(QLineEdit.EchoMode.Password)
        self._hab_pass.setPlaceholderText("MQTT Password (optional)")
        hb_auth_row.addWidget(self._hab_user, 1)
        hb_auth_row.addWidget(self._hab_pass, 1)
        hbf.addRow("Credentials:", hb_auth_row)
        self._hab_node = QLineEdit()
        self._hab_node.setPlaceholderText("desktop (auto-filled from hostname)")
        hbf.addRow("HA Device Node ID:", self._hab_node)
        self._hab_status = QLabel("Disabled")
        self._hab_status.setProperty("muted", True)
        hbf.addRow("Bridge Status:", self._hab_status)
        layout.addWidget(grp_hab)

        # ---- 9. PC Hardware & Peripherals RGB (RAM, GPU, Fans, Mice, Microphones) ----
        grp_pc = QGroupBox("PC Hardware && Peripherals RGB (RAM, GPU, Fans, Mice, Microphones)")
        pcv = QVBoxLayout(grp_pc)
        pcf = QFormLayout()
        self._pc_en = QCheckBox("Enable PC Hardware && Peripherals RGB Sync (via OpenRGB SDK Server)")
        pcf.addRow("", self._pc_en)

        pc_srv_row = QHBoxLayout()
        self._pc_host = QLineEdit("127.0.0.1")
        self._pc_host.setPlaceholderText("127.0.0.1")
        self._pc_port = QSpinBox()
        self._pc_port.setRange(1, 65535)
        self._pc_port.setValue(6742)
        self._pc_bri = QSpinBox()
        self._pc_bri.setRange(5, 100)
        self._pc_bri.setValue(85)
        self._pc_bri.setSuffix("%")
        scan_orgb_btn = QPushButton("Scan OpenRGB Devices")
        scan_orgb_btn.clicked.connect(self._scan_openrgb)
        pc_srv_row.addWidget(self._pc_host, 1)
        pc_srv_row.addWidget(QLabel("Port:"))
        pc_srv_row.addWidget(self._pc_port)
        pc_srv_row.addWidget(QLabel("Bri:"))
        pc_srv_row.addWidget(self._pc_bri)
        pc_srv_row.addWidget(scan_orgb_btn)
        pcf.addRow("OpenRGB SDK:", pc_srv_row)
        pcv.addLayout(pcf)

        cat_row1 = QHBoxLayout()
        self._pc_cat_ram = QCheckBox("RAM (DRAM)")
        self._pc_cat_gpu = QCheckBox("GPU")
        self._pc_cat_fans = QCheckBox("Fans / Coolers / Mobo / Case")
        cat_row1.addWidget(self._pc_cat_ram)
        cat_row1.addWidget(self._pc_cat_gpu)
        cat_row1.addWidget(self._pc_cat_fans)
        cat_row1.addStretch(1)
        pcv.addLayout(cat_row1)

        cat_row2 = QHBoxLayout()
        self._pc_cat_mice = QCheckBox("Mice && Mousemats")
        self._pc_cat_audio = QCheckBox("Microphones / Headsets / Speakers")
        self._pc_cat_kbd = QCheckBox("Keyboards")
        self._pc_cat_other = QCheckBox("Other")
        cat_row2.addWidget(self._pc_cat_mice)
        cat_row2.addWidget(self._pc_cat_audio)
        cat_row2.addWidget(self._pc_cat_kbd)
        cat_row2.addWidget(self._pc_cat_other)
        cat_row2.addStretch(1)
        pcv.addLayout(cat_row2)

        self._pc_dev_list = QListWidget()
        self._pc_dev_list.setMaximumHeight(82)
        pcv.addWidget(self._pc_dev_list)

        self._pc_status = QLabel("Start OpenRGB with SDK Server enabled (port 6742) and click Scan OpenRGB Devices")
        self._pc_status.setProperty("muted", True)
        pcv.addWidget(self._pc_status)
        layout.addWidget(grp_pc)
        lay_net.addStretch(1)

        # Bottom status + Save button bar
        bar = QHBoxLayout()
        self._status_lbl = QLabel("")
        self._status_lbl.setProperty("muted", True)
        web_btn = QPushButton("Webpage (16bit.io)")
        web_btn.clicked.connect(lambda: webbrowser.open("https://16bit.io/luxpane"))
        self._save_btn = QPushButton("Save && Apply Settings")
        self._save_btn.setObjectName("primaryBtn")
        self._save_btn.clicked.connect(self.save_config)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.close)
        bar.addWidget(self._status_lbl, 1)
        bar.addWidget(web_btn)
        bar.addWidget(self._save_btn)
        bar.addWidget(close_btn)
        outer.addLayout(bar)

    def _update_sched_fields(self) -> None:
        is_solar = self._sched_mode.currentData() == "solar"
        self._coord_w.setVisible(is_solar)
        self._time_w.setVisible(not is_solar)

    def _refresh_lists(self) -> None:
        self._acc_list.clear()
        for a in self._accessories:
            label = f"{a.get('name', a.get('id'))} [{a.get('type')}] - {a.get('host') or a.get('url', '')}"
            if not a.get("enabled", True):
                label += " (disabled)"
            self._acc_list.addItem(label)

        self._tv_list.clear()
        for t in self._tvs:
            mac_s = f" [MAC: {t['mac']}]" if t.get("mac") else ""
            self._tv_list.addItem(f"{t.get('name', t.get('id'))} [{t.get('type')}] - {t.get('host') or t.get('ip', '')}{mac_s}")

        self._rule_list.clear()
        for r in self._rules:
            fs_tag = " [Fullscreen]" if r.get("fullscreen_only") else ""
            self._rule_list.addItem(f"{r.get('name', 'Rule')}: /{r.get('match', '')}/{fs_tag} -> {r.get('action', 'focus')}")

    def _add_app_rule(self) -> None:
        pat = self._rule_match.text().strip()
        if not pat:
            self._status_lbl.setText("Enter an app class / title regex pattern first")
            return
        name = self._rule_name.text().strip() or pat
        self._rules.append(
            {
                "name": name,
                "match": pat,
                "fullscreen_only": self._rule_fs.isChecked(),
                "action": str(self._rule_act.currentData()),
            }
        )
        self._rule_name.clear()
        self._rule_match.clear()
        self._refresh_lists()

    def _remove_app_rule(self) -> None:
        row = self._rule_list.currentRow()
        if 0 <= row < len(self._rules):
            self._rules.pop(row)
            self._refresh_lists()

    def load_config(self) -> None:
        try:
            cfg = json.loads(str(self._iface().GetConfigJson()))
            self._set_pill(self._pill_daemon, "ok", "Daemon: Online")
        except Exception as exc:
            self._set_pill(self._pill_daemon, "warn", "Daemon: Unreachable")
            self._status_lbl.setText(f"Daemon error: {exc}")
            return

        kt = cfg.get("kbd_target", "external")
        idx = self._kbd_target.findData(kt)
        if idx >= 0:
            self._kbd_target.setCurrentIndex(idx)

        lid_str = "Lid Open" if cfg.get("lid_open", True) else "Lid Closed"
        has_int = "Backlight Detected" if cfg.get("internal_kbd_present") else "No Internal Backlight"
        self._lid_lbl.setText(f"{lid_str} | {has_int}")

        self._lock_auto.setChecked(bool(cfg.get("auto_off_on_lock", True)))
        st_idx = self._scroll_target.findData(str(cfg.get("scroll_target", "all")))
        if st_idx >= 0:
            self._scroll_target.setCurrentIndex(st_idx)
        self._scroll_rev.setChecked(bool(cfg.get("scroll_reverse", False)))
        self._ambient_fps.setValue(int(cfg.get("ambient_fps", 12)))
        self._resume_ms.setValue(int(cfg.get("resume_delay_ms", 1800)))

        sc = cfg.get("schedule") or {}
        self._sched_en.setChecked(bool(sc.get("enabled", False)))
        s_idx = self._sched_mode.findData(sc.get("mode", "solar"))
        if s_idx >= 0:
            self._sched_mode.setCurrentIndex(s_idx)
        self._lat.setValue(float(sc.get("latitude", 40.7128)))
        self._lon.setValue(float(sc.get("longitude", -74.0060)))
        self._day_time.setText(str(sc.get("day_time", "07:00")))
        self._night_time.setText(str(sc.get("night_time", "21:00")))
        self._day_bri.setValue(int(sc.get("day_brightness", 75)))
        self._night_bri.setValue(int(sc.get("night_brightness", 30)))
        self._ramp_min.setValue(int(sc.get("transition_minutes", 30)))
        self._warm_rgb.setChecked(bool(sc.get("warm_rgb_at_night", False)))
        self._sched_summary.setText(str(cfg.get("schedule_summary", "")))
        self._update_sched_fields()

        self._accessories = list(cfg.get("accessories") or [])
        self._tvs = list(cfg.get("tvs") or [])

        ap = cfg.get("auto_profiles") or {}
        self._ap_en.setChecked(bool(ap.get("enabled", False)))
        self._ap_hdr_en.setChecked(bool(ap.get("hdr_auto_enabled", True)) and bool(ap.get("hdr_bias_d65", True)))
        self._ap_hdr_bri.setValue(int(round(float(ap.get("hdr_bias_brightness", 0.35)) * 100)))
        fs_idx = self._ap_fs_scene.findData(str(ap.get("fullscreen_scene", "")))
        if fs_idx >= 0:
            self._ap_fs_scene.setCurrentIndex(fs_idx)
        self._ap_restore.setChecked(bool(ap.get("restore_on_exit", True)))
        self._rules = list(ap.get("rules") or [])

        oc = cfg.get("oled_care") or {}
        self._oled_idle_en.setChecked(bool(oc.get("idle_enabled", False)))
        self._oled_min.setValue(int(oc.get("idle_minutes", 5)))
        self._oled_bri.setValue(int(oc.get("idle_brightness", 5)))
        self._oled_tv_off.setChecked(bool(oc.get("idle_tv_screen_off", True)))
        self._oled_rgb_off.setChecked(bool(oc.get("idle_rgb_off", True)))
        self._oled_tv_sync.setChecked(bool(oc.get("tv_power_sync", False)))

        xw = cfg.get("xr_wear") or {}
        self._xr_wear_en.setChecked(bool(xw.get("enabled", True)))
        self._xr_wear_pause.setChecked(bool(xw.get("pause_fullscreen_media", True)))
        self._xr_wear_audio.setChecked(bool(xw.get("restore_previous_audio", True)))
        self._xr_resume_en.setChecked(bool(xw.get("resume_media_on_wear", True)))
        self._xr_resume_s.setValue(float(xw.get("resume_delay_s", 3.0)))
        self._xr_pause_s.setValue(float(xw.get("pause_delay_s", 0.0)))
        self._xr_off_en.setChecked(bool(xw.get("power_off_when_removed", True)))
        self._xr_off_min.setValue(float(xw.get("power_off_delay_min", 5.0)))
        self._xr_on_en.setChecked(bool(xw.get("power_on_when_worn", True)))
        worn_st = cfg.get("xr_wear_worn")
        worn_txt = "Worn" if worn_st is True else ("Off-head" if worn_st is False else "Not detected")
        prev_sink = str(xw.get("previous_audio_sink") or "Auto-detect")
        last_act = str(cfg.get("xr_wear_last_action") or "")
        st_parts = [f"State: {worn_txt}", f"Fallback audio: {prev_sink}"]
        if last_act:
            st_parts.append(f"Last action: {last_act}")
        self._xr_wear_status.setText(" | ".join(st_parts))

        hb = cfg.get("ha_bridge") or {}
        self._hab_en.setChecked(bool(hb.get("enabled", False)))
        self._hab_host.setText(str(hb.get("host", "")))
        self._hab_port.setValue(int(hb.get("port", 1883)))
        self._hab_user.setText(str(hb.get("username", "")))
        self._hab_pass.setText(str(hb.get("password", "")))
        self._hab_node.setText(str(hb.get("node_id", "")))
        if hb.get("enabled"):
            if cfg.get("ha_bridge_connected"):
                self._hab_status.setText(f"Connected to {hb.get('host')}:{hb.get('port')} (luxpane/{hb.get('node_id')})")
                self._set_pill(self._pill_ha, "ok", "HA MQTT: Connected")
            else:
                err_s = str(cfg.get("ha_bridge_error") or "Connecting...")
                self._hab_status.setText(f"Offline: {err_s}")
                self._set_pill(self._pill_ha, "warn", "HA MQTT: Offline")
        else:
            self._hab_status.setText("Disabled")
            self._set_pill(self._pill_ha, "off", "HA MQTT: Disabled")

        pc = cfg.get("pc_rgb") or {}
        self._pc_en.setChecked(bool(pc.get("enabled", False)))
        self._pc_host.setText(str(pc.get("host", "127.0.0.1")))
        self._pc_port.setValue(int(pc.get("port", 6742)))
        self._pc_bri.setValue(int(round(float(pc.get("brightness", 0.85)) * 100)))
        cats = pc.get("categories") or {}
        self._pc_cat_ram.setChecked(bool(cats.get("ram", True)))
        self._pc_cat_gpu.setChecked(bool(cats.get("gpu", True)))
        self._pc_cat_fans.setChecked(bool(cats.get("fans_case", True)))
        self._pc_cat_mice.setChecked(bool(cats.get("mice", True)))
        self._pc_cat_audio.setChecked(bool(cats.get("audio_mic", True)))
        self._pc_cat_kbd.setChecked(bool(cats.get("keyboards", False)))
        self._pc_cat_other.setChecked(bool(cats.get("other", True)))
        self._pc_dev_list.clear()
        pc_devs = cfg.get("pc_rgb_devices") or []
        for d in pc_devs:
            self._pc_dev_list.addItem(f"[{d.get('type_label', 'Device')}] {d.get('name')} ({d.get('leds', 0)} LEDs)")
        if pc.get("enabled"):
            if cfg.get("pc_rgb_connected"):
                self._pc_status.setText(f"Connected to OpenRGB SDK ({len(pc_devs)} device(s))")
                self._set_pill(self._pill_orgb, "ok", f"OpenRGB: {len(pc_devs)} dev")
            else:
                self._pc_status.setText(f"OpenRGB SDK offline: {cfg.get('pc_rgb_error') or 'Not connected'}")
                self._set_pill(self._pill_orgb, "warn", "OpenRGB: Offline")
        else:
            self._set_pill(self._pill_orgb, "off", "OpenRGB: Disabled")

        if cfg.get("hdr_active"):
            self._set_pill(self._pill_hdr, "ok", "HDR: Active")
        elif cfg.get("active_trigger"):
            self._set_pill(self._pill_hdr, "ok", f"Profile: {cfg.get('active_trigger')}")
        elif ap.get("enabled"):
            self._set_pill(self._pill_hdr, "off", "Auto-Profiles: Watching")
        else:
            self._set_pill(self._pill_hdr, "off", "Auto-Profiles: Off")

        self._refresh_lists()
        self._status_lbl.setText("Loaded settings from luxpane.service")

    def _start_lan_scan(self) -> None:
        self._scan_btn.setEnabled(False)
        self._status_lbl.setText("Scanning localhost and LAN for HyperHDR, WLED, HA, and Smart TVs...")

        def worker() -> None:
            try:
                bus = dbus.SessionBus()
                iface = dbus.Interface(bus.get_object(BUS_NAME, OBJ_PATH), IFACE_NAME)
                res = json.loads(str(iface.DiscoverLanDevicesJson()))
            except Exception:
                res = []
            self.lan_scan_done.emit(res)

        threading.Thread(target=worker, daemon=True).start()

    def _on_lan_scan_done(self, items: list) -> None:
        self._scan_btn.setEnabled(True)
        self._discovered = items
        self._disc_list.clear()
        for d in items:
            self._disc_list.addItem(f"{d.get('name')} [{d.get('type')}] - {d.get('detail', '')}")
        self._status_lbl.setText(f"Found {len(items)} device(s) on localhost/LAN")

    def _add_discovered_device(self) -> None:
        row = self._disc_list.currentRow()
        if row < 0 or row >= len(self._discovered):
            return
        d = self._discovered[row]
        kind = d.get("type", "")
        if kind in ("lg_webos", "samsung_tizen"):
            self._tvs.append({"id": d["id"], "name": d["name"], "type": kind, "host": d["host"], "enabled": True})
        elif kind == "philips_hue":
            self._hue_ip.setText(str(d.get("host", "")))
            self._status_lbl.setText(f"Filled Hue Bridge IP {d.get('host')} -- press link button and click Pair Bridge")
            return
        else:
            item = {
                "id": d["id"],
                "name": d["name"],
                "type": kind,
                "enabled": True,
                "host": d.get("host", ""),
                "port": int(d.get("port", 8090)),
                "sync": True,
                "power": True,
                "brightness": 0.8,
            }
            if d.get("url"):
                item["url"] = d["url"]
            self._accessories.append(item)
        self._refresh_lists()
        self._status_lbl.setText(f"Added {d.get('name')} (click Save & Apply)")

    def _add_accessory(self) -> None:
        kind = str(self._acc_type.currentData())
        host = self._acc_host.text().strip()
        if not host:
            self._status_lbl.setText("Host / URL is required")
            return
        name = self._acc_name.text().strip() or f"{kind} ({host})"
        acc_id = f"{kind}_{len(self._accessories) + 1}"
        item: dict = {
            "id": acc_id,
            "name": name,
            "type": kind,
            "enabled": True,
            "sync": True,
            "power": True,
            "brightness": 0.8,
        }
        if kind == "homeassistant_rest":
            item["url"] = host if host.startswith(("http://", "https://")) else f"http://{host}:8123"
            item["token"] = self._acc_token.text().strip()
            item["entity_id"] = self._acc_entity.text().strip()
        elif kind == "homeassistant_mqtt":
            item["host"] = host
            item["port"] = int(self._acc_port.value())
            item["topic"] = self._acc_entity.text().strip()
            item["username"] = self._acc_user.text().strip()
            item["password"] = self._acc_token.text().strip()
        elif kind == "wled":
            item["host"] = host
            item["segment"] = 0
        elif kind == "hyperhdr":
            item["host"] = host
            item["port"] = int(self._acc_port.value())
            item["token"] = self._acc_token.text().strip()
            item["priority"] = 50
        elif kind == "vobot_mini_dock":
            item["host"] = host
            item["port"] = 19520
        self._accessories.append(item)
        self._refresh_lists()
        self._status_lbl.setText(f"Added '{name}' (click Save & Apply)")

    def _on_accessory_selected(self, row: int) -> None:
        if row < 0 or row >= len(self._accessories):
            return
        a = self._accessories[row]
        t_idx = self._acc_type.findData(str(a.get("type", "")))
        if t_idx >= 0:
            self._acc_type.setCurrentIndex(t_idx)
        self._acc_name.setText(str(a.get("name", "")))
        self._acc_host.setText(str(a.get("url") or a.get("host") or ""))
        if a.get("port"):
            try:
                self._acc_port.setValue(int(a["port"]))
            except Exception:
                pass
        self._acc_entity.setText(str(a.get("entity_id") or a.get("topic") or ""))
        self._acc_token.setText(str(a.get("token") or a.get("password") or ""))
        self._acc_user.setText(str(a.get("username") or ""))

    def _update_accessory(self) -> None:
        row = self._acc_list.currentRow()
        if row < 0 or row >= len(self._accessories):
            self._status_lbl.setText("Select an accessory to update first")
            return
        old = dict(self._accessories[row])
        kind = str(self._acc_type.currentData())
        host = self._acc_host.text().strip()
        if not host:
            self._status_lbl.setText("Host / URL is required")
            return
        old["type"] = kind
        old["name"] = self._acc_name.text().strip() or old.get("name") or f"{kind} ({host})"
        if kind == "homeassistant_rest":
            old["url"] = host if host.startswith(("http://", "https://")) else f"http://{host}:8123"
            old["host"] = host
            old["token"] = self._acc_token.text().strip()
            old["entity_id"] = self._acc_entity.text().strip()
        elif kind == "homeassistant_mqtt":
            old["host"] = host
            old["port"] = int(self._acc_port.value())
            old["topic"] = self._acc_entity.text().strip()
            old["username"] = self._acc_user.text().strip()
            old["password"] = self._acc_token.text().strip()
        elif kind == "wled":
            old["host"] = host
        elif kind == "hyperhdr":
            old["host"] = host
            old["port"] = int(self._acc_port.value())
            old["token"] = self._acc_token.text().strip()
        elif kind == "vobot_mini_dock":
            old["host"] = host
            old["port"] = 19520
        self._accessories[row] = old
        self._refresh_lists()
        self._acc_list.setCurrentRow(row)
        self._status_lbl.setText(f"Updated '{old['name']}' (click Save & Apply)")

    def _toggle_accessory_enabled(self) -> None:
        row = self._acc_list.currentRow()
        if 0 <= row < len(self._accessories):
            cur = bool(self._accessories[row].get("enabled", True))
            self._accessories[row]["enabled"] = not cur
            self._refresh_lists()
            self._acc_list.setCurrentRow(row)
            state_lbl = "Enabled" if not cur else "Disabled"
            self._status_lbl.setText(f"{state_lbl} '{self._accessories[row].get('name')}' (click Save & Apply)")

    def _remove_accessory(self) -> None:
        row = self._acc_list.currentRow()
        if 0 <= row < len(self._accessories):
            self._accessories.pop(row)
            self._refresh_lists()

    def _on_tv_selected(self, row: int) -> None:
        if row < 0 or row >= len(self._tvs):
            return
        t = self._tvs[row]
        t_idx = self._tv_type.findData(str(t.get("type", "lg_webos")))
        if t_idx >= 0:
            self._tv_type.setCurrentIndex(t_idx)
        self._tv_name.setText(str(t.get("name", "")))
        self._tv_ip.setText(str(t.get("host") or t.get("ip") or ""))

    def _add_tv(self) -> None:
        ip = self._tv_ip.text().strip()
        if not ip:
            self._status_lbl.setText("TV LAN IP is required")
            return
        kind = str(self._tv_type.currentData())
        name = self._tv_name.text().strip() or f"{'LG webOS TV' if kind == 'lg_webos' else 'Samsung TV'} ({ip})"
        self._tvs.append({"id": f"tv_{kind}_{ip.replace('.', '_')}", "name": name, "type": kind, "host": ip, "enabled": True})
        self._refresh_lists()
        self._status_lbl.setText(f"Added '{name}' (click Save & Apply)")

    def _remove_tv(self) -> None:
        row = self._tv_list.currentRow()
        if 0 <= row < len(self._tvs):
            self._tvs.pop(row)
            self._refresh_lists()

    def _pair_tv(self) -> None:
        ip = self._tv_ip.text().strip()
        kind = str(self._tv_type.currentData())
        if not ip:
            row = self._tv_list.currentRow()
            if 0 <= row < len(self._tvs):
                ip = str(self._tvs[row].get("host", ""))
                kind = str(self._tvs[row].get("type", "lg_webos"))
        if not ip:
            self._status_lbl.setText("Enter or select a TV IP first")
            return
        self._status_lbl.setText(f"Pairing with {ip} -- accept the prompt on your TV screen...")

        def worker() -> None:
            try:
                bus = dbus.SessionBus()
                iface = dbus.Interface(bus.get_object(BUS_NAME, OBJ_PATH), IFACE_NAME)
                res = str(iface.PairTV(kind, ip))
            except Exception as exc:
                res = str(exc)
            self.pair_done.emit(res)

        threading.Thread(target=worker, daemon=True).start()

    def _wake_tv(self) -> None:
        ip = self._tv_ip.text().strip()
        mac = ""
        row = self._tv_list.currentRow()
        if not ip and 0 <= row < len(self._tvs):
            ip = str(self._tvs[row].get("host") or self._tvs[row].get("ip") or "")
            mac = str(self._tvs[row].get("mac", ""))
        elif 0 <= row < len(self._tvs) and str(self._tvs[row].get("host", "")) == ip:
            mac = str(self._tvs[row].get("mac", ""))
        if not ip:
            self._status_lbl.setText("Enter or select a TV IP first")
            return
        self._status_lbl.setText(f"Sending Wake-on-LAN magic packet for {ip}...")

        def worker() -> None:
            try:
                bus = dbus.SessionBus()
                iface = dbus.Interface(bus.get_object(BUS_NAME, OBJ_PATH), IFACE_NAME)
                res = str(iface.WakeTV(ip, mac))
            except Exception as exc:
                res = str(exc)
            self.pair_done.emit(res)

        threading.Thread(target=worker, daemon=True).start()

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

        def worker() -> None:
            try:
                bus = dbus.SessionBus()
                iface = dbus.Interface(bus.get_object(BUS_NAME, OBJ_PATH), IFACE_NAME)
                res = str(iface.OpenLGServiceMenu(ip, "inStart"))
            except Exception as exc:
                res = str(exc)
            self.pair_done.emit(res)

        threading.Thread(target=worker, daemon=True).start()

    def _on_pair_done(self, msg: str) -> None:
        self._status_lbl.setText(msg)

    def _fetch_ha_lights(self) -> None:
        url = self._acc_host.text().strip()
        tok = self._acc_token.text().strip()
        if not url or not tok:
            self._status_lbl.setText("Enter Home Assistant URL and Long-Lived Token first")
            return
        self._status_lbl.setText("Querying Home Assistant /api/states...")

        def worker() -> None:
            try:
                bus = dbus.SessionBus()
                iface = dbus.Interface(bus.get_object(BUS_NAME, OBJ_PATH), IFACE_NAME)
                data = json.loads(str(iface.GetHomeAssistantLightsJson(url, tok)))
            except Exception as exc:
                data = {"error": str(exc)}
            self.ha_lights_done.emit(data)

        threading.Thread(target=worker, daemon=True).start()

    def _on_ha_lights_done(self, data: object) -> None:
        if isinstance(data, dict) and data.get("error"):
            self._status_lbl.setText(f"HA error: {data['error']}")
            return
        lights = data if isinstance(data, list) else []
        self._ha_picker.blockSignals(True)
        self._ha_picker.clear()
        for item in lights:
            self._ha_picker.addItem(f"{item['name']} ({item['entity_id']})", item)
        self._ha_picker.blockSignals(False)
        if lights:
            self._on_ha_light_picked(0)
        self._status_lbl.setText(f"Loaded {len(lights)} Home Assistant light(s)")

    def _on_ha_light_picked(self, idx: int) -> None:
        item = self._ha_picker.itemData(idx)
        if isinstance(item, dict):
            self._acc_entity.setText(item["entity_id"])
            self._acc_name.setText(item["name"])
            if item.get("url"):
                self._acc_host.setText(item["url"])

    def _pair_hue(self) -> None:
        ip = self._hue_ip.text().strip()
        if not ip:
            self._status_lbl.setText("Enter Hue Bridge IP first")
            return
        self._status_lbl.setText(f"Pairing with Hue Bridge at {ip}...")

        def worker() -> None:
            try:
                bus = dbus.SessionBus()
                iface = dbus.Interface(bus.get_object(BUS_NAME, OBJ_PATH), IFACE_NAME)
                res = str(iface.PairHueBridge(ip))
            except Exception as exc:
                res = str(exc)
            self.pair_done.emit(res)

        threading.Thread(target=worker, daemon=True).start()

    def _load_hue_zones(self) -> None:
        ip = self._hue_ip.text().strip()
        if not ip:
            self._status_lbl.setText("Enter Hue Bridge IP first")
            return
        self._status_lbl.setText(f"Loading Hue Zones from {ip}...")

        def worker() -> None:
            try:
                bus = dbus.SessionBus()
                iface = dbus.Interface(bus.get_object(BUS_NAME, OBJ_PATH), IFACE_NAME)
                data = json.loads(str(iface.GetHueZonesJson(ip)))
            except Exception as exc:
                data = {"error": str(exc)}
            self.hue_zones_done.emit(data)

        threading.Thread(target=worker, daemon=True).start()

    def _on_hue_zones_done(self, data: object) -> None:
        if isinstance(data, dict) and data.get("error"):
            self._status_lbl.setText(f"Hue error: {data['error']}")
            return
        zones = data if isinstance(data, list) else []
        self._hue_zones = zones
        self._hue_zone_combo.clear()
        for z in zones:
            self._hue_zone_combo.addItem(str(z.get("name", z.get("id"))), z)
        self._status_lbl.setText(f"Loaded {len(zones)} Hue Zone(s)/Room(s)")

    def _add_hue_zone(self) -> None:
        z = self._hue_zone_combo.currentData()
        if not isinstance(z, dict):
            self._status_lbl.setText("Load and select a Hue Zone first")
            return
        self._accessories.append(
            {
                "id": z["id"],
                "name": f"Hue: {z['name']}",
                "type": "philips_hue",
                "enabled": True,
                "host": z["bridge_ip"],
                "grouped_light_id": z["grouped_light_id"],
                "sync": True,
                "power": True,
                "brightness": 0.8,
            }
        )
        self._refresh_lists()
        self._status_lbl.setText(f"Added Hue Zone '{z['name']}' (click Save & Apply)")

    def _scan_openrgb(self) -> None:
        host = self._pc_host.text().strip() or "127.0.0.1"
        port = int(self._pc_port.value())
        self._pc_status.setText(f"Scanning OpenRGB SDK at {host}:{port}...")

        def worker() -> None:
            try:
                bus = dbus.SessionBus()
                iface = dbus.Interface(bus.get_object(BUS_NAME, OBJ_PATH), IFACE_NAME)
                res = json.loads(str(iface.ProbeOpenRGBJson(host, port)))
            except Exception as exc:
                res = {"ok": False, "devices": [], "message": str(exc)}
            self.openrgb_done.emit(res)

        threading.Thread(target=worker, daemon=True).start()

    def _on_openrgb_done(self, data: object) -> None:
        if not isinstance(data, dict):
            return
        self._pc_dev_list.clear()
        for d in data.get("devices") or []:
            self._pc_dev_list.addItem(f"[{d.get('type_label', 'Device')}] {d.get('name')} ({d.get('leds', 0)} LEDs)")
        self._pc_status.setText(str(data.get("message", "")))

    def save_config(self) -> None:
        payload = {
            "kbd_target": str(self._kbd_target.currentData()),
            "auto_off_on_lock": self._lock_auto.isChecked(),
            "scroll_target": str(self._scroll_target.currentData()),
            "scroll_reverse": self._scroll_rev.isChecked(),
            "ambient_fps": int(self._ambient_fps.value()),
            "resume_delay_ms": int(self._resume_ms.value()),
            "schedule": {
                "enabled": self._sched_en.isChecked(),
                "mode": str(self._sched_mode.currentData()),
                "latitude": float(self._lat.value()),
                "longitude": float(self._lon.value()),
                "day_time": self._day_time.text().strip(),
                "night_time": self._night_time.text().strip(),
                "day_brightness": int(self._day_bri.value()),
                "night_brightness": int(self._night_bri.value()),
                "transition_minutes": int(self._ramp_min.value()),
                "warm_rgb_at_night": self._warm_rgb.isChecked(),
            },
            "accessories": self._accessories,
            "tvs": self._tvs,
            "auto_profiles": {
                "enabled": self._ap_en.isChecked(),
                "hdr_auto_enabled": self._ap_hdr_en.isChecked(),
                "hdr_bias_d65": self._ap_hdr_en.isChecked(),
                "hdr_bias_brightness": round(self._ap_hdr_bri.value() / 100.0, 2),
                "fullscreen_scene": str(self._ap_fs_scene.currentData()),
                "restore_on_exit": self._ap_restore.isChecked(),
                "rules": self._rules,
            },
            "oled_care": {
                "idle_enabled": self._oled_idle_en.isChecked(),
                "idle_minutes": int(self._oled_min.value()),
                "idle_brightness": int(self._oled_bri.value()),
                "idle_tv_screen_off": self._oled_tv_off.isChecked(),
                "idle_rgb_off": self._oled_rgb_off.isChecked(),
                "tv_power_sync": self._oled_tv_sync.isChecked(),
            },
            "xr_wear": {
                "enabled": self._xr_wear_en.isChecked(),
                "pause_fullscreen_media": self._xr_wear_pause.isChecked(),
                "restore_previous_audio": self._xr_wear_audio.isChecked(),
                "resume_media_on_wear": self._xr_resume_en.isChecked(),
                "resume_delay_s": float(self._xr_resume_s.value()),
                "pause_delay_s": float(self._xr_pause_s.value()),
                "power_off_when_removed": self._xr_off_en.isChecked(),
                "power_off_delay_min": float(self._xr_off_min.value()),
                "power_on_when_worn": self._xr_on_en.isChecked(),
            },
            "ha_bridge": {
                "enabled": self._hab_en.isChecked(),
                "host": self._hab_host.text().strip(),
                "port": int(self._hab_port.value()),
                "username": self._hab_user.text().strip(),
                "password": self._hab_pass.text(),
                "node_id": self._hab_node.text().strip(),
            },
            "pc_rgb": {
                "enabled": self._pc_en.isChecked(),
                "host": self._pc_host.text().strip() or "127.0.0.1",
                "port": int(self._pc_port.value()),
                "brightness": round(self._pc_bri.value() / 100.0, 2),
                "categories": {
                    "ram": self._pc_cat_ram.isChecked(),
                    "gpu": self._pc_cat_gpu.isChecked(),
                    "fans_case": self._pc_cat_fans.isChecked(),
                    "mice": self._pc_cat_mice.isChecked(),
                    "audio_mic": self._pc_cat_audio.isChecked(),
                    "keyboards": self._pc_cat_kbd.isChecked(),
                    "other": self._pc_cat_other.isChecked(),
                },
            },
        }
        self._save_btn.setEnabled(False)
        self._status_lbl.setText("Saving and applying settings...")
        raw_payload = json.dumps(payload)

        def worker() -> None:
            try:
                bus = dbus.SessionBus()
                iface = dbus.Interface(bus.get_object(BUS_NAME, OBJ_PATH), IFACE_NAME)
                err = str(iface.SaveConfigJson(raw_payload))
            except Exception as exc:
                err = f"D-Bus error: {exc}"
            self.save_done.emit(err)

        threading.Thread(target=worker, daemon=True).start()

    def _on_save_done(self, err: str) -> None:
        self._save_btn.setEnabled(True)
        if err:
            self._status_lbl.setText(f"Save error: {err}")
        else:
            self._status_lbl.setText("Settings saved and applied.")
            self.load_config()


def main() -> int:
    app = QApplication(sys.argv)
    app.setDesktopFileName("luxpane-settings")
    win = LuxPaneConfigWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
