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
from PyQt6.QtCore import QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGridLayout,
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
    xr_status_done = pyqtSignal(list, object, str, str, bool)
    save_done = pyqtSignal(str)

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("LuxPane Settings")
        self.setMinimumSize(880, 680)
        self.resize(1000, 760)
        self._bus = dbus.SessionBus()
        self._accessories: list[dict] = []
        self._tvs: list[dict] = []
        self._rules: list[dict] = []
        self._discovered: list[dict] = []
        self._hue_zones: list[dict] = []
        self._xr_prev_sink: str = "Auto-detect"
        self._xr_poll_busy: bool = False

        self._apply_style()
        self._build_ui()
        self.lan_scan_done.connect(self._on_lan_scan_done)
        self.pair_done.connect(self._on_pair_done)
        self.hue_zones_done.connect(self._on_hue_zones_done)
        self.ha_lights_done.connect(self._on_ha_lights_done)
        self.openrgb_done.connect(self._on_openrgb_done)
        self.xr_status_done.connect(self._on_xr_status_done)
        self.save_done.connect(self._on_save_done)
        self.load_config()

        self._xr_poll_timer = QTimer(self)
        self._xr_poll_timer.setInterval(1200)
        self._xr_poll_timer.timeout.connect(self._poll_xr_status)
        self._xr_poll_timer.start()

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
            QPushButton:disabled {
                background-color: #1a1e28;
                color: #6b7280;
                border-color: #262c3a;
            }
            QToolTip {
                background-color: #1f2430;
                color: #e5e9f0;
                border: 1px solid #88c0d0;
                padding: 5px 8px;
                border-radius: 5px;
            }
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
        self._pill_daemon.setToolTip("Connection status to the background luxpane.service D-Bus daemon")
        self._pill_ha = QLabel("HA MQTT: Disabled")
        self._pill_ha.setToolTip("Home Assistant two-way MQTT Discovery bridge status")
        self._pill_orgb = QLabel("OpenRGB: Disabled")
        self._pill_orgb.setToolTip("OpenRGB SDK connection status for PC hardware & peripherals")
        self._pill_hdr = QLabel("Auto-Profiles: Idle")
        self._pill_hdr.setToolTip("Current Per-App, Fullscreen, or HDR Auto-Profile state")
        self._pill_xr = QLabel("XR Glasses: Disconnected")
        self._pill_xr.setToolTip("Live connection status of USB-C XR glasses (RayNeo, XREAL, Rokid, VITURE)")
        for p in (self._pill_daemon, self._pill_ha, self._pill_orgb, self._pill_hdr, self._pill_xr):
            p.setProperty("pill", "off")
            pill_bar.addWidget(p)
        pill_bar.addStretch(1)
        outer.addLayout(pill_bar)

        # Main split: left category sidebar + right stacked pages
        split = QHBoxLayout()
        split.setSpacing(12)

        self._nav = QListWidget()
        self._nav.setObjectName("navSidebar")
        self._nav.setFixedWidth(175)
        nav_items = (
            ("General & Schedule", "Keyboard targets, tray scroll behavior, and sunrise/sunset dimming"),
            ("Accessories & Hue", "LAN scan, Home Assistant, WLED, HyperHDR, Vobot, and Philips Hue"),
            ("Smart TVs", "LG webOS and Samsung Tizen TVs used as desktop monitors"),
            ("XR Glasses", "XR glasses connection status and face-removal wear automation"),
            ("Automation & OLED", "Per-app/HDR profiles and OLED idle care"),
            ("HA MQTT & PC RGB", "Expose PC to Home Assistant via MQTT and sync OpenRGB PC hardware"),
            ("About & Help", "Quick setup guide, udev permissions, project webpage, and GitHub links"),
        )
        for title, tip in nav_items:
            self._nav.addItem(title)
            self._nav.item(self._nav.count() - 1).setToolTip(tip)

        self._pages = QStackedWidget()
        self._nav.currentRowChanged.connect(self._pages.setCurrentIndex)
        split.addWidget(self._nav)
        split.addWidget(self._pages, 1)
        outer.addLayout(split, 1)

        page_gen, lay_gen = self._make_scroll_page()
        page_acc, lay_acc = self._make_scroll_page()
        page_tv, lay_tv = self._make_scroll_page()
        page_xr, lay_xr = self._make_scroll_page()
        page_auto, lay_auto = self._make_scroll_page()
        page_net, lay_net = self._make_scroll_page()
        page_help, lay_help = self._make_scroll_page()
        for pg in (page_gen, page_acc, page_tv, page_xr, page_auto, page_net, page_help):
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
        self._kbd_target.setToolTip("Choose which keyboard backlights LuxPane controls when changing scenes or colors")
        fg.addRow("Keyboard Lighting Target:", self._kbd_target)

        self._lid_lbl = QLabel("Checking lid status...")
        self._lid_lbl.setProperty("muted", True)
        self._lid_lbl.setToolTip("Live laptop lid state and internal keyboard backlight availability")
        fg.addRow("Laptop Lid / Backlight:", self._lid_lbl)

        self._lock_auto = QCheckBox("Auto-Off LEDs on Screen Lock (restore on unlock)")
        self._lock_auto.setToolTip("Turn off monitor, keyboard, and accessory LEDs when your desktop locks, and restore them on unlock")
        fg.addRow("", self._lock_auto)

        self._scroll_target = QComboBox()
        self._scroll_target.addItem("All Active Monitors (Default)", "all")
        self._scroll_target.addItem("Monitor Containing Scrolled Widget Only", "widget_screen")
        self._scroll_target.setToolTip("Choose whether scrolling on the panel icon adjusts all monitors or only the monitor holding that panel")
        fg.addRow("Tray Scroll Brightness Target:", self._scroll_target)

        self._scroll_rev = QCheckBox("Reverse tray scroll brightness direction")
        self._scroll_rev.setToolTip("Invert scroll-up/scroll-down brightness direction on the tray/panel widget")
        fg.addRow("", self._scroll_rev)

        self._ambient_fps = QSpinBox()
        self._ambient_fps.setRange(4, 30)
        self._ambient_fps.setSuffix(" fps")
        self._ambient_fps.setToolTip("Screen-sampling rate for Ambient lighting mode (higher is smoother, lower uses less CPU)")
        fg.addRow("Ambient Mode Capture Rate:", self._ambient_fps)

        self._resume_ms = QSpinBox()
        self._resume_ms.setRange(300, 10000)
        self._resume_ms.setSingleStep(100)
        self._resume_ms.setSuffix(" ms")
        self._resume_ms.setToolTip("Delay after waking from sleep before re-initializing USB HID monitors and keyboards")
        fg.addRow("Sleep/Resume USB Delay:", self._resume_ms)
        layout.addWidget(grp_gen)

        # ---- 2. Display Dimming Schedule ----
        grp_sched = QGroupBox("Display Brightness Schedule (Sunrise/Sunset or Custom)")
        fs = QFormLayout(grp_sched)
        self._sched_en = QCheckBox("Enable automatic display dimming schedule")
        self._sched_en.setToolTip("Smoothly transition monitor brightness between daytime and nighttime levels")
        fs.addRow("", self._sched_en)

        self._sched_mode = QComboBox()
        self._sched_mode.addItem("Sunrise / Sunset (Local Solar)", "solar")
        self._sched_mode.addItem("Custom Times (HH:MM)", "custom")
        self._sched_mode.setToolTip("Calculate sunrise/sunset from coordinates or use fixed 24-hour HH:MM times")
        self._sched_mode.currentIndexChanged.connect(self._update_sched_fields)
        fs.addRow("Schedule Mode:", self._sched_mode)

        self._lat = QDoubleSpinBox()
        self._lat.setRange(-90.0, 90.0)
        self._lat.setDecimals(4)
        self._lat.setToolTip("Geographic latitude in decimal degrees for solar sunrise/sunset calculation")
        self._lon = QDoubleSpinBox()
        self._lon.setRange(-180.0, 180.0)
        self._lon.setDecimals(4)
        self._lon.setToolTip("Geographic longitude in decimal degrees for solar sunrise/sunset calculation")
        coord_row = QHBoxLayout()
        coord_row.addWidget(QLabel("Lat:"))
        coord_row.addWidget(self._lat)
        coord_row.addWidget(QLabel("Lon:"))
        coord_row.addWidget(self._lon)
        self._coord_w = QWidget()
        self._coord_w.setLayout(coord_row)
        fs.addRow("Coordinates:", self._coord_w)

        self._day_time = QLineEdit("07:00")
        self._day_time.setToolTip("24-hour time (HH:MM) to begin ramping up to daytime brightness")
        self._night_time = QLineEdit("21:00")
        self._night_time.setToolTip("24-hour time (HH:MM) to begin ramping down to nighttime brightness")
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
        self._day_bri.setToolTip("Target display brightness during daytime hours")
        self._night_bri = QSpinBox()
        self._night_bri.setRange(0, 100)
        self._night_bri.setSuffix("%")
        self._night_bri.setToolTip("Target display brightness during nighttime hours")
        bri_row = QHBoxLayout()
        bri_row.addWidget(QLabel("Day:"))
        bri_row.addWidget(self._day_bri)
        bri_row.addWidget(QLabel("Night:"))
        bri_row.addWidget(self._night_bri)
        fs.addRow("Target Brightness:", bri_row)

        self._ramp_min = QSpinBox()
        self._ramp_min.setRange(1, 180)
        self._ramp_min.setSuffix(" min")
        self._ramp_min.setToolTip("Duration in minutes for smooth brightness transitions between day and night")
        fs.addRow("Transition Ramp:", self._ramp_min)

        self._warm_rgb = QCheckBox("Shift RGB lighting to warm amber at night")
        self._warm_rgb.setToolTip("Automatically warm up desk/keyboard RGB colors during the night schedule window")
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
        lan_hint = QLabel("Scan your network to find supported lights and TVs. Devices already in your config are marked [ALREADY ADDED].")
        lan_hint.setProperty("muted", True)
        lan_hint.setWordWrap(True)
        lv.addWidget(lan_hint)
        scan_bar = QHBoxLayout()
        self._scan_btn = QPushButton("Scan Localhost && LAN")
        self._scan_btn.setToolTip("Probe localhost and your local subnet for WLED, HyperHDR/Hyperion, Home Assistant, Hue, and Smart TVs")
        self._scan_btn.clicked.connect(self._start_lan_scan)
        self._add_disc_btn = QPushButton("Add Selected Device")
        self._add_disc_btn.setToolTip("Add the highlighted discovered device to your Accessories or Smart TVs list")
        self._add_disc_btn.clicked.connect(self._add_discovered_device)
        scan_bar.addWidget(self._scan_btn)
        scan_bar.addWidget(self._add_disc_btn)
        scan_bar.addStretch(1)
        lv.addLayout(scan_bar)
        self._disc_list = QListWidget()
        self._disc_list.setMaximumHeight(90)
        self._disc_list.setToolTip("Discovered LAN devices -- select one and click Add Selected Device")
        lv.addWidget(self._disc_list)
        layout.addWidget(grp_lan)

        # ---- 4. Home Assistant / MQTT / WLED / HyperHDR Accessories ----
        grp_acc = QGroupBox("External Lighting Accessories (Home Assistant, WLED, HyperHDR, Vobot)")
        av = QVBoxLayout(grp_acc)
        acc_hint = QLabel("1. Pick an accessory type below (only relevant fields are shown)  ->  2. Click Add Accessory  ->  3. Click Save && Apply.")
        acc_hint.setProperty("muted", True)
        acc_hint.setWordWrap(True)
        av.addWidget(acc_hint)
        self._acc_count_lbl = QLabel("No accessories configured yet.")
        self._acc_count_lbl.setProperty("muted", True)
        av.addWidget(self._acc_count_lbl)
        self._acc_list = QListWidget()
        self._acc_list.setMaximumHeight(90)
        self._acc_list.setToolTip("Configured accessories. Click an item to edit, enable/disable, or remove it.")
        self._acc_list.currentRowChanged.connect(self._on_accessory_selected)
        av.addWidget(self._acc_list)

        self._acc_mode_lbl = QLabel("Mode: Adding new accessory")
        self._acc_mode_lbl.setProperty("muted", True)
        av.addWidget(self._acc_mode_lbl)

        af = QFormLayout()
        self._acc_form = af
        self._acc_type = QComboBox()
        self._acc_type.addItem("Home Assistant REST (Control HA Lights)", "homeassistant_rest")
        self._acc_type.addItem("Home Assistant / ESPHome MQTT Light", "homeassistant_mqtt")
        self._acc_type.addItem("WLED (ESP8266/ESP32 Wi-Fi Strip)", "wled")
        self._acc_type.addItem("HyperHDR / Hyperion / HyperK", "hyperhdr")
        self._acc_type.addItem("Vobot Mini Dock (UDP :19520)", "vobot_mini_dock")
        self._acc_type.setToolTip("Select the protocol/device type; irrelevant fields are hidden automatically")
        self._acc_type.currentIndexChanged.connect(self._update_acc_fields)
        af.addRow("Type:", self._acc_type)
        self._acc_name = QLineEdit()
        self._acc_name.setPlaceholderText("Desk Lamp / HyperHDR / WLED Strip")
        self._acc_name.setToolTip("Friendly display name shown in the LuxPane tray menu and lists")
        af.addRow("Name:", self._acc_name)
        self._acc_host = QLineEdit()
        self._acc_host.setPlaceholderText("http://homeassistant.local:8123 or 192.168.1.50")
        self._acc_host.setToolTip("Device IP address, hostname, or full http(s):// URL")
        af.addRow("Host / URL:", self._acc_host)
        self._acc_port = QSpinBox()
        self._acc_port.setRange(1, 65535)
        self._acc_port.setValue(8090)
        self._acc_port.setToolTip("Network port (1883 for MQTT, 8090 for HyperHDR/Hyperion)")
        af.addRow("Port:", self._acc_port)
        self._acc_entity = QLineEdit()
        self._acc_entity.setPlaceholderText("light.desk_lamp or homeassistant/light/desk/set")
        self._acc_entity.setToolTip("Home Assistant entity ID (e.g. light.desk_lamp) or MQTT command topic")
        af.addRow("Entity ID / Topic:", self._acc_entity)
        self._acc_token = QLineEdit()
        self._acc_token.setEchoMode(QLineEdit.EchoMode.Password)
        self._acc_token.setPlaceholderText("HA Long-Lived Token / MQTT Password / Hyperion Token")
        self._acc_token.setToolTip("Authentication token or password (stored locally in LuxPane config)")
        af.addRow("Token / Password:", self._acc_token)
        self._ha_picker = QComboBox()
        self._ha_picker.setToolTip("Pick a discovered Home Assistant light.* entity to auto-fill Name and Entity ID")
        self._ha_picker.currentIndexChanged.connect(self._on_ha_light_picked)
        ha_fetch_btn = QPushButton("Fetch HA Lights")
        ha_fetch_btn.setToolTip("Test Home Assistant URL + Token and list all light.* entities")
        ha_fetch_btn.clicked.connect(self._fetch_ha_lights)
        ha_row = QHBoxLayout()
        ha_row.setContentsMargins(0, 0, 0, 0)
        ha_row.addWidget(ha_fetch_btn)
        ha_row.addWidget(self._ha_picker, 1)
        self._ha_row_w = QWidget()
        self._ha_row_w.setLayout(ha_row)
        af.addRow("HA Quick Picker:", self._ha_row_w)
        self._acc_user = QLineEdit()
        self._acc_user.setPlaceholderText("MQTT username (optional)")
        self._acc_user.setToolTip("Optional MQTT broker username")
        af.addRow("Username (MQTT):", self._acc_user)
        av.addLayout(af)

        ab1 = QHBoxLayout()
        add_acc_btn = QPushButton("Add Accessory")
        add_acc_btn.setToolTip("Add the form values as a new accessory (remember to click Save & Apply)")
        add_acc_btn.clicked.connect(self._add_accessory)
        self._upd_acc_btn = QPushButton("Update Selected")
        self._upd_acc_btn.setToolTip("Save edits from the form back to the currently selected accessory")
        self._upd_acc_btn.clicked.connect(self._update_accessory)
        self._new_acc_btn = QPushButton("Clear / New")
        self._new_acc_btn.setToolTip("Clear selection and reset the form to add a brand-new accessory")
        self._new_acc_btn.clicked.connect(self._clear_accessory_form)
        ab1.addWidget(add_acc_btn)
        ab1.addWidget(self._upd_acc_btn)
        ab1.addWidget(self._new_acc_btn)
        ab1.addStretch(1)
        av.addLayout(ab1)

        ab2 = QHBoxLayout()
        self._tog_acc_btn = QPushButton("Enable / Disable")
        self._tog_acc_btn.setToolTip("Toggle whether the selected accessory is active without deleting it")
        self._tog_acc_btn.clicked.connect(self._toggle_accessory_enabled)
        self._rm_acc_btn = QPushButton("Remove Selected")
        self._rm_acc_btn.setToolTip("Delete the selected accessory from your configuration")
        self._rm_acc_btn.clicked.connect(self._remove_accessory)
        ab2.addWidget(self._tog_acc_btn)
        ab2.addWidget(self._rm_acc_btn)
        ab2.addStretch(1)
        av.addLayout(ab2)
        layout.addWidget(grp_acc)

        # ---- 4b. Philips Hue Bridge & Zones ----
        grp_hue = QGroupBox("Philips Hue Bridge && Zone Control (CLIP v2)")
        hv = QVBoxLayout(grp_hue)
        hue_hint = QLabel("1. Enter Bridge IP (or Scan LAN above)  ->  2. Press Bridge link button && click Pair  ->  3. Load Zones && Add Hue Zone.")
        hue_hint.setProperty("muted", True)
        hue_hint.setWordWrap(True)
        hv.addWidget(hue_hint)
        hf = QFormLayout()
        hv.addLayout(hf)
        self._hue_ip = QLineEdit()
        self._hue_ip.setPlaceholderText("192.168.1.40 (or use Scan LAN above)")
        self._hue_ip.setToolTip("Local IP address of your Philips Hue Bridge")
        hf.addRow("Hue Bridge IP:", self._hue_ip)

        hue_btn_row = QHBoxLayout()
        pair_hue_btn = QPushButton("Pair Bridge (Press Link Button First)")
        pair_hue_btn.setToolTip("Press the physical round button on your Hue Bridge, then click within 30 seconds to pair")
        pair_hue_btn.clicked.connect(self._pair_hue)
        load_zones_btn = QPushButton("Load Zones / Rooms")
        load_zones_btn.setToolTip("Fetch Rooms and Entertainment/Lighting Zones from the paired Hue Bridge")
        load_zones_btn.clicked.connect(self._load_hue_zones)
        hue_btn_row.addWidget(pair_hue_btn)
        hue_btn_row.addWidget(load_zones_btn)
        hue_btn_row.addStretch(1)
        hf.addRow("", hue_btn_row)

        self._hue_zone_combo = QComboBox()
        self._hue_zone_combo.setToolTip("Select a Hue Room or Zone to control from LuxPane")
        add_hue_btn = QPushButton("Add Hue Zone")
        add_hue_btn.setToolTip("Add the selected Hue Room/Zone to your Accessories list above")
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
        tv_hint = QLabel("1. Enter TV IP && click Pair TV (accept prompt on TV)  ->  2. Click Add TV  ->  3. Click Save && Apply.")
        tv_hint.setProperty("muted", True)
        tv_hint.setWordWrap(True)
        tvv.addWidget(tv_hint)
        self._tv_count_lbl = QLabel("No Smart TVs configured yet.")
        self._tv_count_lbl.setProperty("muted", True)
        tvv.addWidget(self._tv_count_lbl)
        self._tv_list = QListWidget()
        self._tv_list.setMaximumHeight(95)
        self._tv_list.setToolTip("Configured Smart TVs. Select one to wake, pair, open service menu, enable/disable, or remove.")
        self._tv_list.currentRowChanged.connect(self._on_tv_selected)
        tvv.addWidget(self._tv_list)

        tf = QFormLayout()
        self._tv_type = QComboBox()
        self._tv_type.addItem("LG webOS TV (LG Connect Apps / SSAP)", "lg_webos")
        self._tv_type.addItem("Samsung Smart TV (Tizen WebSocket)", "samsung_tizen")
        self._tv_type.setToolTip("Select your TV's network control protocol")
        tf.addRow("TV Platform:", self._tv_type)
        self._tv_name = QLineEdit()
        self._tv_name.setPlaceholderText("LG OLED C3 / Samsung S90C")
        self._tv_name.setToolTip("Friendly display name shown in the LuxPane tray menu")
        tf.addRow("Display Name:", self._tv_name)
        self._tv_ip = QLineEdit()
        self._tv_ip.setPlaceholderText("192.168.1.80")
        self._tv_ip.setToolTip("Static/DHCP LAN IP address of the Smart TV")
        tf.addRow("TV LAN IP:", self._tv_ip)
        tvv.addLayout(tf)

        tb1 = QHBoxLayout()
        add_tv_btn = QPushButton("Add TV")
        add_tv_btn.setToolTip("Add this TV to your configured Smart TVs list")
        add_tv_btn.clicked.connect(self._add_tv)
        pair_tv_btn = QPushButton("Pair TV (Accept on Screen)")
        pair_tv_btn.setToolTip("Send pairing request to the TV; accept the on-screen prompt with your TV remote")
        pair_tv_btn.clicked.connect(self._pair_tv)
        self._tog_tv_btn = QPushButton("Enable / Disable")
        self._tog_tv_btn.setToolTip("Toggle whether the selected Smart TV is active without removing its pairing")
        self._tog_tv_btn.clicked.connect(self._toggle_tv_enabled)
        self._rm_tv_btn = QPushButton("Remove Selected")
        self._rm_tv_btn.setToolTip("Remove the selected Smart TV from your configuration")
        self._rm_tv_btn.clicked.connect(self._remove_tv)
        tb1.addWidget(add_tv_btn)
        tb1.addWidget(pair_tv_btn)
        tb1.addWidget(self._tog_tv_btn)
        tb1.addWidget(self._rm_tv_btn)
        tb1.addStretch(1)
        tvv.addLayout(tb1)

        tb2 = QHBoxLayout()
        wake_tv_btn = QPushButton("Wake TV (WoL)")
        wake_tv_btn.setToolTip("Send Wake-on-LAN magic packet to the TV's MAC address (resolved from IP/ARP)")
        wake_tv_btn.clicked.connect(self._wake_tv)
        svc_tv_btn = QPushButton("Open LG Service Menu")
        svc_tv_btn.setToolTip("Open LG webOS InStart Service Menu over LAN via SSAP (default PIN: 0413)")
        svc_tv_btn.clicked.connect(self._open_lg_service_menu)
        tb2.addWidget(wake_tv_btn)
        tb2.addWidget(svc_tv_btn)
        tb2.addStretch(1)
        tvv.addLayout(tb2)
        layout.addWidget(grp_tv)
        lay_tv.addStretch(1)

        # ---- 6. Per-App, Fullscreen & HDR Auto-Profiles ----
        layout = lay_auto
        grp_ap = QGroupBox("Per-App, Fullscreen && HDR Auto-Profiles")
        apv = QVBoxLayout(grp_ap)
        apf = QFormLayout()
        self._ap_en = QCheckBox("Enable automatic per-app, fullscreen && HDR profiles")
        self._ap_en.setToolTip("Automatically switch lighting scenes when specific apps, fullscreen windows, or HDR content are active")
        apf.addRow("", self._ap_en)
        self._ap_hdr_en = QCheckBox("Detect HDR mode && apply D65 6500K OLED reference bias light")
        self._ap_hdr_en.setToolTip("When a display enters HDR mode, set bias lighting to 6500K neutral white for better perceived contrast")
        apf.addRow("", self._ap_hdr_en)
        self._ap_hdr_bri = QSpinBox()
        self._ap_hdr_bri.setRange(5, 100)
        self._ap_hdr_bri.setSuffix("%")
        self._ap_hdr_bri.setToolTip("Brightness level for the D65 6500K bias light when HDR is active")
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
        self._ap_fs_scene.setToolTip("Scene to activate whenever any window goes fullscreen (unless overridden by a per-app rule)")
        apf.addRow("Any Fullscreen Window:", self._ap_fs_scene)
        self._ap_restore = QCheckBox("Restore previous lighting when exiting matched app/fullscreen")
        self._ap_restore.setToolTip("Return to the lighting state you had before the matched app or fullscreen window opened")
        apf.addRow("", self._ap_restore)
        apv.addLayout(apf)

        self._rule_list = QListWidget()
        self._rule_list.setMaximumHeight(82)
        self._rule_list.setToolTip("Custom per-app window class/title regex rules")
        apv.addWidget(self._rule_list)

        rf = QHBoxLayout()
        self._rule_name = QLineEdit()
        self._rule_name.setPlaceholderText("Rule Name (e.g. Games)")
        self._rule_name.setToolTip("Friendly label for this app rule")
        self._rule_match = QLineEdit()
        self._rule_match.setPlaceholderText("Regex (e.g. steam_app|mpv)")
        self._rule_match.setToolTip("Regular expression matched against window class or title (case-insensitive)")
        self._rule_act = QComboBox()
        for label, val in (
            ("Ambient", "ambient"),
            ("Focus", "focus"),
            ("Night", "night"),
            ("Dark", "dark"),
            ("Day", "day"),
        ):
            self._rule_act.addItem(label, val)
        self._rule_act.setToolTip("Lighting scene to apply when this app rule matches")
        self._rule_fs = QCheckBox("Fullscreen only")
        self._rule_fs.setToolTip("Only trigger this rule when the matched window is fullscreen")
        rf.addWidget(self._rule_name, 1)
        rf.addWidget(self._rule_match, 2)
        rf.addWidget(self._rule_act)
        rf.addWidget(self._rule_fs)
        apv.addLayout(rf)

        rb = QHBoxLayout()
        add_rule_btn = QPushButton("Add App Rule")
        add_rule_btn.setToolTip("Add this per-app regex rule to the list (click Save & Apply to persist)")
        add_rule_btn.clicked.connect(self._add_app_rule)
        rm_rule_btn = QPushButton("Remove Selected Rule")
        rm_rule_btn.setToolTip("Remove the selected app rule from the list")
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
        self._oled_idle_en.setToolTip("Dim displays after keyboard/mouse inactivity unless a video player or fullscreen inhibitor is active")
        of.addRow("", self._oled_idle_en)
        idle_row = QHBoxLayout()
        self._oled_min = QSpinBox()
        self._oled_min.setRange(1, 120)
        self._oled_min.setSuffix(" min")
        self._oled_min.setToolTip("Minutes of inactivity before OLED idle dimming kicks in")
        self._oled_bri = QSpinBox()
        self._oled_bri.setRange(0, 50)
        self._oled_bri.setSuffix("%")
        self._oled_bri.setToolTip("Target display brightness while idle")
        idle_row.addWidget(QLabel("After:"))
        idle_row.addWidget(self._oled_min)
        idle_row.addWidget(QLabel("Dim Displays To:"))
        idle_row.addWidget(self._oled_bri)
        idle_row.addStretch(1)
        of.addRow("Idle Threshold:", idle_row)
        self._oled_tv_off = QCheckBox("Turn off paired LG webOS TV panel pixels while idle (keeps HDMI HPD alive)")
        self._oled_tv_off.setToolTip("Blank the LG OLED panel via SSAP screenOff without disconnecting HDMI so your desktop layout stays intact")
        of.addRow("", self._oled_tv_off)
        self._oled_rgb_off = QCheckBox("Turn off Desk && Accessory RGB while idle")
        self._oled_rgb_off.setToolTip("Turn off monitor, keyboard, and accessory LEDs when idle dimming engages")
        of.addRow("", self._oled_rgb_off)
        self._oled_tv_sync = QCheckBox("Auto Wake (WoL + SSAP) && Sleep paired Smart TVs with PC Sleep / Lock")
        self._oled_tv_sync.setToolTip("Automatically wake paired TVs when your PC wakes/unlocks and power them off on PC sleep/lock")
        of.addRow("", self._oled_tv_sync)
        layout.addWidget(grp_oled)
        lay_auto.addStretch(1)

        # ---- 7b. XR Glasses Connection & Face-Removal Automation ----
        layout = lay_xr
        grp_xr_conn = QGroupBox("XR Glasses Connection Status")
        xcv = QVBoxLayout(grp_xr_conn)
        xc_top = QHBoxLayout()
        self._xr_conn_pill = QLabel("Disconnected")
        self._xr_conn_pill.setProperty("pill", "off")
        self._xr_conn_pill.setToolTip("Whether supported USB-C XR glasses are currently detected by LuxPane")
        self._xr_refresh_btn = QPushButton("Refresh Status")
        self._xr_refresh_btn.setToolTip("Re-probe connected USB-C XR glasses and proximity sensor state")
        self._xr_refresh_btn.clicked.connect(self._refresh_xr_status)
        xc_top.addWidget(self._xr_conn_pill)
        xc_top.addStretch(1)
        xc_top.addWidget(self._xr_refresh_btn)
        xcv.addLayout(xc_top)
        self._xr_conn_detail = QLabel("Checking XR glasses connection...")
        self._xr_conn_detail.setProperty("muted", True)
        self._xr_conn_detail.setWordWrap(True)
        xcv.addWidget(self._xr_conn_detail)
        layout.addWidget(grp_xr_conn)

        grp_xr_wear = QGroupBox("XR Glasses Face-Removal Automation")
        xwv = QVBoxLayout(grp_xr_wear)
        xwv.setSpacing(8)
        self._xr_wear_en = QCheckBox("Enable XR proximity wear-off detection")
        self._xr_wear_en.setToolTip("Use the XR glasses proximity sensor to detect when you take them off or put them back on")
        xwv.addWidget(self._xr_wear_en)
        self._xr_wear_pause = QCheckBox("Pause media ONLY if playing full-screen on the XR glasses display")
        self._xr_wear_pause.setToolTip("Pause MPRIS media players only when a fullscreen video window is on the XR glasses screen")
        xwv.addWidget(self._xr_wear_pause)
        self._xr_wear_audio = QCheckBox("Restore previous default audio device if glasses were active default")
        self._xr_wear_audio.setToolTip("Switch PulseAudio/PipeWire default sink back to your speakers/headphones when glasses are removed")
        xwv.addWidget(self._xr_wear_audio)
        resume_row = QHBoxLayout()
        self._xr_resume_en = QCheckBox("Resume media I paused when glasses are put back on, after")
        self._xr_resume_en.setToolTip("Automatically resume media that LuxPane paused once you put the glasses back on")
        self._xr_resume_s = QDoubleSpinBox()
        self._xr_resume_s.setRange(0.0, 60.0)
        self._xr_resume_s.setSingleStep(0.5)
        self._xr_resume_s.setSuffix(" s")
        self._xr_resume_s.setToolTip("Delay in seconds after wearing the glasses before resuming playback")
        resume_row.addWidget(self._xr_resume_en)
        resume_row.addWidget(self._xr_resume_s)
        resume_row.addStretch(1)
        xwv.addLayout(resume_row)
        pause_row = QHBoxLayout()
        pause_row.addWidget(QLabel("Wait before pausing media:"))
        self._xr_pause_s = QDoubleSpinBox()
        self._xr_pause_s.setRange(0.0, 60.0)
        self._xr_pause_s.setSingleStep(0.5)
        self._xr_pause_s.setSuffix(" s")
        self._xr_pause_s.setToolTip("Grace period after removing glasses before pausing media (0s = immediate)")
        pause_row.addWidget(self._xr_pause_s)
        pause_row.addStretch(1)
        xwv.addLayout(pause_row)
        off_row = QHBoxLayout()
        self._xr_off_en = QCheckBox("Turn glasses off after being removed for")
        self._xr_off_en.setToolTip("Power off the XR glasses micro-OLEDs if left off your face for this duration")
        self._xr_off_min = QDoubleSpinBox()
        self._xr_off_min.setRange(0.1, 240.0)
        self._xr_off_min.setSingleStep(0.5)
        self._xr_off_min.setSuffix(" min")
        self._xr_off_min.setToolTip("Minutes after removal before powering off the XR glasses display")
        off_row.addWidget(self._xr_off_en)
        off_row.addWidget(self._xr_off_min)
        off_row.addStretch(1)
        xwv.addLayout(off_row)
        self._xr_on_en = QCheckBox("Turn glasses back on when worn again")
        self._xr_on_en.setToolTip("Wake the XR glasses display automatically when the proximity sensor detects you wearing them again")
        xwv.addWidget(self._xr_on_en)
        wear_status_hdr = QLabel("Wear Status:")
        wear_status_hdr.setStyleSheet("font-weight: bold;")
        xwv.addWidget(wear_status_hdr)
        self._xr_wear_status = QLabel("Waiting for XR glasses...")
        self._xr_wear_status.setProperty("muted", True)
        self._xr_wear_status.setWordWrap(True)
        xwv.addWidget(self._xr_wear_status)
        layout.addWidget(grp_xr_wear)
        lay_xr.addStretch(1)

        # ---- 8. Home Assistant Bi-Directional MQTT Discovery ----
        layout = lay_net
        grp_hab = QGroupBox("Home Assistant Two-Way MQTT Discovery (Expose PC as HA Device)")
        hbv = QVBoxLayout(grp_hab)
        hab_hint = QLabel("Publishes your PC monitors, RGB scenes, and keyboard to Home Assistant over MQTT so HA automations can control them. (To control HA lights from LuxPane instead, use Accessories & Hue.)")
        hab_hint.setProperty("muted", True)
        hab_hint.setWordWrap(True)
        hbv.addWidget(hab_hint)
        hbf = QFormLayout()
        hbv.addLayout(hbf)
        self._hab_en = QCheckBox("Expose LuxPane monitors, RGB, keyboard && scenes to Home Assistant via MQTT")
        self._hab_en.setToolTip("Enable MQTT Discovery entities in Home Assistant for this PC")
        hbf.addRow("", self._hab_en)
        hb_host_row = QHBoxLayout()
        self._hab_host = QLineEdit()
        self._hab_host.setPlaceholderText("192.168.1.20 or homeassistant.local")
        self._hab_host.setToolTip("IP address or hostname of your Mosquitto / Home Assistant MQTT broker")
        self._hab_port = QSpinBox()
        self._hab_port.setRange(1, 65535)
        self._hab_port.setValue(1883)
        self._hab_port.setToolTip("MQTT broker port (default 1883)")
        hb_host_row.addWidget(self._hab_host, 1)
        hb_host_row.addWidget(QLabel("Port:"))
        hb_host_row.addWidget(self._hab_port)
        hbf.addRow("MQTT Broker:", hb_host_row)
        hb_auth_row = QHBoxLayout()
        self._hab_user = QLineEdit()
        self._hab_user.setPlaceholderText("MQTT Username (optional)")
        self._hab_user.setToolTip("Optional MQTT broker username")
        self._hab_pass = QLineEdit()
        self._hab_pass.setEchoMode(QLineEdit.EchoMode.Password)
        self._hab_pass.setPlaceholderText("MQTT Password (optional)")
        self._hab_pass.setToolTip("Optional MQTT broker password")
        hb_auth_row.addWidget(self._hab_user, 1)
        hb_auth_row.addWidget(self._hab_pass, 1)
        hbf.addRow("Credentials:", hb_auth_row)
        self._hab_node = QLineEdit()
        self._hab_node.setPlaceholderText("desktop (auto-filled from hostname)")
        self._hab_node.setToolTip("Unique MQTT node ID used in Home Assistant entity names (e.g. luxpane/<node_id>)")
        hbf.addRow("HA Device Node ID:", self._hab_node)
        self._hab_status = QLabel("Disabled")
        self._hab_status.setProperty("muted", True)
        hbf.addRow("Bridge Status:", self._hab_status)
        layout.addWidget(grp_hab)

        # ---- 9. PC Hardware & Peripherals RGB (RAM, GPU, Fans, Mice, Microphones) ----
        grp_pc = QGroupBox("PC Hardware && Peripherals RGB (RAM, GPU, Fans, Mice, Microphones)")
        pcv = QVBoxLayout(grp_pc)
        pc_hint = QLabel("Syncs internal PC components and USB peripherals via a local OpenRGB SDK server. Start OpenRGB -> SDK Server -> Start Server (port 6742).")
        pc_hint.setProperty("muted", True)
        pc_hint.setWordWrap(True)
        pcv.addWidget(pc_hint)
        pcf = QFormLayout()
        self._pc_en = QCheckBox("Enable PC Hardware && Peripherals RGB Sync (via OpenRGB SDK Server)")
        self._pc_en.setToolTip("Sync selected OpenRGB device categories with LuxPane colors, scenes, and ambient mode")
        pcf.addRow("", self._pc_en)

        pc_srv_row = QHBoxLayout()
        self._pc_host = QLineEdit("127.0.0.1")
        self._pc_host.setPlaceholderText("127.0.0.1")
        self._pc_host.setToolTip("OpenRGB SDK Server host (usually 127.0.0.1)")
        self._pc_port = QSpinBox()
        self._pc_port.setRange(1, 65535)
        self._pc_port.setValue(6742)
        self._pc_port.setToolTip("OpenRGB SDK Server port (default 6742)")
        self._pc_bri = QSpinBox()
        self._pc_bri.setRange(5, 100)
        self._pc_bri.setValue(85)
        self._pc_bri.setSuffix("%")
        self._pc_bri.setToolTip("Master brightness cap applied to OpenRGB hardware devices")
        scan_orgb_btn = QPushButton("Scan OpenRGB Devices")
        scan_orgb_btn.setToolTip("Connect to the OpenRGB SDK server and list detected RGB devices")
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
        self._pc_cat_ram.setToolTip("Include RGB memory sticks")
        self._pc_cat_gpu = QCheckBox("GPU")
        self._pc_cat_gpu.setToolTip("Include graphics card RGB")
        self._pc_cat_fans = QCheckBox("Fans / Coolers / Mobo / Case")
        self._pc_cat_fans.setToolTip("Include motherboard, AIO coolers, case strips, and fan hubs")
        cat_row1.addWidget(self._pc_cat_ram)
        cat_row1.addWidget(self._pc_cat_gpu)
        cat_row1.addWidget(self._pc_cat_fans)
        cat_row1.addStretch(1)
        pcv.addLayout(cat_row1)

        cat_row2 = QHBoxLayout()
        self._pc_cat_mice = QCheckBox("Mice && Mousemats")
        self._pc_cat_mice.setToolTip("Include gaming mice and RGB desk mats")
        self._pc_cat_audio = QCheckBox("Microphones / Headsets / Speakers")
        self._pc_cat_audio.setToolTip("Include USB microphones, headsets, and desktop speakers")
        self._pc_cat_kbd = QCheckBox("Keyboards")
        self._pc_cat_kbd.setToolTip("Include OpenRGB-managed keyboards (leave off if LuxPane already controls your QMK keyboard directly)")
        self._pc_cat_other = QCheckBox("Other")
        self._pc_cat_other.setToolTip("Include any other OpenRGB device categories")
        cat_row2.addWidget(self._pc_cat_mice)
        cat_row2.addWidget(self._pc_cat_audio)
        cat_row2.addWidget(self._pc_cat_kbd)
        cat_row2.addWidget(self._pc_cat_other)
        cat_row2.addStretch(1)
        pcv.addLayout(cat_row2)

        self._pc_dev_list = QListWidget()
        self._pc_dev_list.setMaximumHeight(82)
        self._pc_dev_list.setToolTip("Devices currently reported by the OpenRGB SDK server")
        pcv.addWidget(self._pc_dev_list)

        self._pc_status = QLabel("Start OpenRGB with SDK Server enabled (port 6742) and click Scan OpenRGB Devices")
        self._pc_status.setProperty("muted", True)
        pcv.addWidget(self._pc_status)
        layout.addWidget(grp_pc)
        lay_net.addStretch(1)

        # ---- 10. About & Help ----
        layout = lay_help
        grp_about = QGroupBox("About LuxPane && Links")
        abv = QVBoxLayout(grp_about)
        about_lbl = QLabel(
            "LuxPane unifies DDC/CI & USB HID monitor brightness, monitor bias RGB, QMK keyboards, "
            "XR glasses, Smart TVs, and LAN/smart-home lighting into one local desktop panel -- "
            "with zero cloud accounts or telemetry."
        )
        about_lbl.setWordWrap(True)
        abv.addWidget(about_lbl)
        links_grid = QGridLayout()
        links_grid.setSpacing(8)
        web_btn = QPushButton("Project Webpage (16bit.io)")
        web_btn.setToolTip("Open https://16bit.io/luxpane in your browser")
        web_btn.clicked.connect(lambda: webbrowser.open("https://16bit.io/luxpane"))
        gh_btn = QPushButton("GitHub Repository")
        gh_btn.setToolTip("Open https://github.com/cmorche/luxpane in your browser")
        gh_btn.clicked.connect(lambda: webbrowser.open("https://github.com/cmorche/luxpane"))
        ext_btn = QPushButton("External Devices Guide")
        ext_btn.setToolTip("Open EXTERNAL_DEVICES.md on GitHub")
        ext_btn.clicked.connect(lambda: webbrowser.open("https://github.com/cmorche/luxpane/blob/main/EXTERNAL_DEVICES.md"))
        udev_btn = QPushButton("Linux udev Rules Guide")
        udev_btn.setToolTip("Open udev/README.md on GitHub")
        udev_btn.clicked.connect(lambda: webbrowser.open("https://github.com/cmorche/luxpane/blob/main/udev/README.md"))
        links_grid.addWidget(web_btn, 0, 0)
        links_grid.addWidget(gh_btn, 0, 1)
        links_grid.addWidget(ext_btn, 1, 0)
        links_grid.addWidget(udev_btn, 1, 1)
        abv.addLayout(links_grid)
        layout.addWidget(grp_about)

        grp_guide = QGroupBox("Quick Setup Guide")
        gv = QVBoxLayout(grp_guide)
        udev_hdr = QLabel("1. Linux USB / Monitor HID Permissions (udev):")
        udev_hdr.setStyleSheet("font-weight: bold;")
        gv.addWidget(udev_hdr)
        udev_note = QLabel("Required once on Linux so LuxPane can talk to USB monitors, QMK keyboards, and XR glasses without root:")
        udev_note.setProperty("muted", True)
        udev_note.setWordWrap(True)
        gv.addWidget(udev_note)
        udev_cmd = QLineEdit("sudo cp udev/70-monitor-rgb.rules /etc/udev/rules.d/ && sudo udevadm control --reload-rules && sudo udevadm trigger")
        udev_cmd.setReadOnly(True)
        udev_cmd.setToolTip("Copy-paste this command in your LuxPane repo directory to install udev rules")
        gv.addWidget(udev_cmd)

        guide_text = QLabel(
            "<b>2. Accessories & Hue:</b> Click <i>Scan Localhost & LAN</i> to auto-detect WLED, HyperHDR, "
            "Home Assistant, Hue, and Smart TVs, or pick a device type manually. Only fields needed for the "
            "selected type are shown. Click <i>Add Accessory</i>, then <i>Save & Apply Settings</i>.<br><br>"
            "<b>3. Home Assistant REST vs. Two-Way MQTT:</b> Use <i>Accessories & Hue -> Home Assistant REST</i> "
            "to control HA lights from LuxPane. Use <i>HA MQTT & PC RGB -> Two-Way MQTT Discovery</i> to expose "
            "your PC monitors, scenes, and keyboard as entities inside Home Assistant.<br><br>"
            "<b>4. Smart TVs (LG webOS / Samsung):</b> Enable <i>LG Connect Apps</i> on the TV, enter its LAN IP "
            "under <i>Smart TVs</i>, click <i>Pair TV</i> and accept the TV prompt, then click <i>Add TV</i> and <i>Save & Apply</i>.<br><br>"
            "<b>5. PC Hardware RGB:</b> Open OpenRGB, start its <i>SDK Server</i> (port 6742), enable PC RGB under "
            "<i>HA MQTT & PC RGB</i>, and click <i>Scan OpenRGB Devices</i>."
        )
        guide_text.setWordWrap(True)
        gv.addWidget(guide_text)
        layout.addWidget(grp_guide)
        lay_help.addStretch(1)

        # Bottom status + Save button bar
        bar = QHBoxLayout()
        self._status_lbl = QLabel("")
        self._status_lbl.setProperty("muted", True)
        self._save_btn = QPushButton("Save && Apply Settings")
        self._save_btn.setObjectName("primaryBtn")
        self._save_btn.setToolTip("Persist all changes and apply them live to luxpane.service")
        self._save_btn.clicked.connect(self.save_config)
        close_btn = QPushButton("Close")
        close_btn.setToolTip("Close the settings window (unsaved edits are discarded)")
        close_btn.clicked.connect(self.close)
        bar.addWidget(self._status_lbl, 1)
        bar.addWidget(self._save_btn)
        bar.addWidget(close_btn)
        outer.addLayout(bar)
        self._update_acc_fields()
        self._update_acc_action_buttons()

    def _update_sched_fields(self) -> None:
        is_solar = self._sched_mode.currentData() == "solar"
        self._coord_w.setVisible(is_solar)
        self._time_w.setVisible(not is_solar)

    def _mark_dirty(self, msg: str) -> None:
        self._status_lbl.setText(f"{msg} -- Click Save & Apply Settings to persist")

    def _update_acc_fields(self, _idx: int = 0, preserve_port: bool = False) -> None:
        kind = str(self._acc_type.currentData() or "")
        show_port = kind in ("homeassistant_mqtt", "hyperhdr")
        show_entity = kind in ("homeassistant_rest", "homeassistant_mqtt")
        show_token = kind in ("homeassistant_rest", "homeassistant_mqtt", "hyperhdr")
        show_ha_picker = kind == "homeassistant_rest"
        show_user = kind == "homeassistant_mqtt"

        self._acc_form.setRowVisible(self._acc_port, show_port)
        self._acc_form.setRowVisible(self._acc_entity, show_entity)
        self._acc_form.setRowVisible(self._acc_token, show_token)
        self._acc_form.setRowVisible(self._ha_row_w, show_ha_picker)
        self._acc_form.setRowVisible(self._acc_user, show_user)

        if kind == "homeassistant_rest":
            self._acc_host.setPlaceholderText("http://homeassistant.local:8123")
            self._acc_entity.setPlaceholderText("light.desk_lamp (or click Fetch HA Lights)")
            self._acc_token.setPlaceholderText("Home Assistant Long-Lived Access Token")
        elif kind == "homeassistant_mqtt":
            self._acc_host.setPlaceholderText("192.168.1.20 or homeassistant.local")
            self._acc_entity.setPlaceholderText("homeassistant/light/desk/set")
            self._acc_token.setPlaceholderText("MQTT Broker Password (optional)")
            if not preserve_port:
                self._acc_port.setValue(1883)
        elif kind == "wled":
            self._acc_host.setPlaceholderText("192.168.1.60 (or wled-desk.local)")
        elif kind == "hyperhdr":
            self._acc_host.setPlaceholderText("127.0.0.1 or 192.168.1.50")
            self._acc_token.setPlaceholderText("Optional HyperHDR / Hyperion Auth Token")
            if not preserve_port:
                self._acc_port.setValue(8090)
        elif kind == "vobot_mini_dock":
            self._acc_host.setPlaceholderText("192.168.1.90 (UDP :19520 automatic)")
            if not preserve_port:
                self._acc_port.setValue(19520)

    def _clear_accessory_form(self) -> None:
        self._acc_list.blockSignals(True)
        self._acc_list.clearSelection()
        self._acc_list.setCurrentRow(-1)
        self._acc_list.blockSignals(False)
        self._acc_name.clear()
        self._acc_host.clear()
        self._acc_entity.clear()
        self._acc_token.clear()
        self._acc_user.clear()
        self._acc_mode_lbl.setText("Mode: Adding new accessory")
        self._update_acc_fields()
        self._update_acc_action_buttons()

    def _update_acc_action_buttons(self) -> None:
        row = self._acc_list.currentRow()
        has_sel = 0 <= row < len(self._accessories)
        is_hue = has_sel and self._accessories[row].get("type") == "philips_hue"
        self._upd_acc_btn.setEnabled(has_sel and not is_hue)
        self._tog_acc_btn.setEnabled(has_sel)
        self._rm_acc_btn.setEnabled(has_sel)

        tv_row = self._tv_list.currentRow()
        has_tv = 0 <= tv_row < len(self._tvs)
        self._tog_tv_btn.setEnabled(has_tv)
        self._rm_tv_btn.setEnabled(has_tv)

    @staticmethod
    def _norm_host(val: str) -> str:
        s = val.strip().lower()
        for prefix in ("http://", "https://"):
            if s.startswith(prefix):
                s = s[len(prefix):]
        return s.split("/")[0].split(":")[0]

    def _is_discovered_already_added(self, d: dict) -> bool:
        kind = str(d.get("type", ""))
        host = self._norm_host(str(d.get("host") or d.get("url") or ""))
        if not host:
            return False
        if kind in ("lg_webos", "samsung_tizen"):
            return any(
                t.get("type") == kind and self._norm_host(str(t.get("host") or t.get("ip") or "")) == host
                for t in self._tvs
            )
        if kind == "philips_hue":
            cur_hue = self._norm_host(self._hue_ip.text())
            return cur_hue == host or any(
                a.get("type") == "philips_hue" and self._norm_host(str(a.get("host", ""))) == host
                for a in self._accessories
            )
        return any(
            a.get("type") == kind and self._norm_host(str(a.get("host") or a.get("url") or "")) == host
            for a in self._accessories
        )

    def _refresh_discovered_list(self) -> None:
        self._disc_list.clear()
        for d in self._discovered:
            tag = "[ALREADY ADDED]" if self._is_discovered_already_added(d) else "[NEW]"
            self._disc_list.addItem(f"{tag} {d.get('name')} [{d.get('type')}] - {d.get('detail', '')}")

    def _refresh_lists(self) -> None:
        self._acc_list.clear()
        en_acc = 0
        for a in self._accessories:
            enabled = bool(a.get("enabled", True))
            if enabled:
                en_acc += 1
            state = "[ENABLED]" if enabled else "[DISABLED]"
            target = a.get("entity_id") or a.get("topic") or a.get("host") or a.get("url", "")
            host_s = a.get("host") or a.get("url", "")
            detail = f"{host_s} ({target})" if target and target != host_s else str(host_s)
            self._acc_list.addItem(f"{state} {a.get('name', a.get('id'))} [{a.get('type')}] - {detail}")
        if self._accessories:
            dis_acc = len(self._accessories) - en_acc
            self._acc_count_lbl.setText(f"Configured: {en_acc} enabled, {dis_acc} disabled")
        else:
            self._acc_count_lbl.setText("No accessories configured yet.")

        self._tv_list.clear()
        en_tv = 0
        for t in self._tvs:
            enabled = bool(t.get("enabled", True))
            if enabled:
                en_tv += 1
            state = "[ENABLED]" if enabled else "[DISABLED]"
            paired = " [PAIRED]" if (t.get("client_key") or t.get("token")) else ""
            mac_s = f" [MAC: {t['mac']}]" if t.get("mac") else ""
            self._tv_list.addItem(f"{state} {t.get('name', t.get('id'))} [{t.get('type')}] - {t.get('host') or t.get('ip', '')}{paired}{mac_s}")
        if self._tvs:
            dis_tv = len(self._tvs) - en_tv
            self._tv_count_lbl.setText(f"Configured: {en_tv} enabled, {dis_tv} disabled")
        else:
            self._tv_count_lbl.setText("No Smart TVs configured yet.")

        self._rule_list.clear()
        for r in self._rules:
            fs_tag = " [Fullscreen]" if r.get("fullscreen_only") else ""
            self._rule_list.addItem(f"{r.get('name', 'Rule')}: /{r.get('match', '')}/{fs_tag} -> {r.get('action', 'focus')}")

        self._refresh_discovered_list()
        self._update_acc_action_buttons()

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
        self._mark_dirty(f"Added app rule '{name}'")

    def _remove_app_rule(self) -> None:
        row = self._rule_list.currentRow()
        if 0 <= row < len(self._rules):
            removed = self._rules.pop(row)
            self._refresh_lists()
            self._mark_dirty(f"Removed app rule '{removed.get('name', 'Rule')}'")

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
        prev_sink = str(xw.get("previous_audio_sink") or "Auto-detect")
        last_act = str(cfg.get("xr_wear_last_action") or "")
        self._xr_prev_sink = prev_sink

        if "xr_devices" in cfg:
            xr_devs = list(cfg.get("xr_devices") or [])
        else:
            xr_devs = []
            try:
                mons = json.loads(str(self._iface().GetAllMonitorsJson(False)))
                xr_devs = [m for m in mons if isinstance(m, dict) and m.get("backend") == "xr_glasses"]
            except Exception:
                xr_devs = []
        self._update_xr_connection_ui(xr_devs, worn_st, prev_sink, last_act)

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
        self._refresh_discovered_list()
        new_cnt = sum(1 for d in items if not self._is_discovered_already_added(d))
        self._status_lbl.setText(f"Found {len(items)} device(s) on localhost/LAN ({new_cnt} new)")

    def _add_discovered_device(self) -> None:
        row = self._disc_list.currentRow()
        if row < 0 or row >= len(self._discovered):
            self._status_lbl.setText("Select a discovered device first")
            return
        d = self._discovered[row]
        kind = d.get("type", "")
        if kind == "philips_hue":
            self._hue_ip.setText(str(d.get("host", "")))
            self._refresh_discovered_list()
            self._status_lbl.setText(f"Filled Hue Bridge IP {d.get('host')} -- press link button and click Pair Bridge")
            return
        if self._is_discovered_already_added(d):
            self._status_lbl.setText(f"Already configured: {d.get('name')} ({d.get('host') or d.get('url', '')})")
            return
        if kind in ("lg_webos", "samsung_tizen"):
            self._tvs.append({"id": d["id"], "name": d["name"], "type": kind, "host": d["host"], "enabled": True})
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
        self._mark_dirty(f"Added {d.get('name')}")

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
        self._acc_list.setCurrentRow(len(self._accessories) - 1)
        self._mark_dirty(f"Added '{name}'")

    def _on_accessory_selected(self, row: int) -> None:
        self._update_acc_action_buttons()
        if row < 0 or row >= len(self._accessories):
            self._acc_mode_lbl.setText("Mode: Adding new accessory")
            return
        a = self._accessories[row]
        kind = str(a.get("type", ""))
        if kind == "philips_hue":
            self._acc_mode_lbl.setText(f"Selected Hue Zone: {a.get('name', a.get('id'))} (use Enable/Disable or Remove, or click Clear / New)")
            self._hue_ip.setText(str(a.get("host", "")))
            return
        self._acc_mode_lbl.setText(f"Editing: {a.get('name', a.get('id'))} (click Update Selected to apply edits, or Clear / New)")
        t_idx = self._acc_type.findData(kind)
        if t_idx >= 0:
            self._acc_type.blockSignals(True)
            self._acc_type.setCurrentIndex(t_idx)
            self._acc_type.blockSignals(False)
            self._update_acc_fields(preserve_port=True)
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
        if old.get("type") == "philips_hue":
            self._status_lbl.setText("Philips Hue zones cannot be edited here -- use Enable / Disable or Remove")
            return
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
        self._mark_dirty(f"Updated '{old['name']}'")

    def _toggle_accessory_enabled(self) -> None:
        row = self._acc_list.currentRow()
        if 0 <= row < len(self._accessories):
            cur = bool(self._accessories[row].get("enabled", True))
            self._accessories[row]["enabled"] = not cur
            self._refresh_lists()
            self._acc_list.setCurrentRow(row)
            state_lbl = "Enabled" if not cur else "Disabled"
            self._mark_dirty(f"{state_lbl} '{self._accessories[row].get('name')}'")

    def _remove_accessory(self) -> None:
        row = self._acc_list.currentRow()
        if 0 <= row < len(self._accessories):
            removed = self._accessories.pop(row)
            self._clear_accessory_form()
            self._refresh_lists()
            self._mark_dirty(f"Removed '{removed.get('name', removed.get('id'))}'")

    def _on_tv_selected(self, row: int) -> None:
        self._update_acc_action_buttons()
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
        if any(t.get("type") == kind and self._norm_host(str(t.get("host") or t.get("ip") or "")) == self._norm_host(ip) for t in self._tvs):
            self._status_lbl.setText(f"TV at {ip} ({kind}) is already in your list")
            return
        name = self._tv_name.text().strip() or f"{'LG webOS TV' if kind == 'lg_webos' else 'Samsung TV'} ({ip})"
        self._tvs.append({"id": f"tv_{kind}_{ip.replace('.', '_')}", "name": name, "type": kind, "host": ip, "enabled": True})
        self._refresh_lists()
        self._mark_dirty(f"Added '{name}'")

    def _toggle_tv_enabled(self) -> None:
        row = self._tv_list.currentRow()
        if 0 <= row < len(self._tvs):
            cur = bool(self._tvs[row].get("enabled", True))
            self._tvs[row]["enabled"] = not cur
            self._refresh_lists()
            self._tv_list.setCurrentRow(row)
            state_lbl = "Enabled" if not cur else "Disabled"
            self._mark_dirty(f"{state_lbl} '{self._tvs[row].get('name')}'")

    def _remove_tv(self) -> None:
        row = self._tv_list.currentRow()
        if 0 <= row < len(self._tvs):
            removed = self._tvs.pop(row)
            self._refresh_lists()
            self._mark_dirty(f"Removed '{removed.get('name', removed.get('id'))}'")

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
        self._mark_dirty(f"Added Hue Zone '{z['name']}'")

    def _update_xr_connection_ui(
        self,
        xr_devs: list[dict],
        worn_st: object,
        prev_sink: str = "",
        last_act: str = "",
    ) -> None:
        if prev_sink:
            self._xr_prev_sink = prev_sink
        if xr_devs:
            self._set_pill(self._xr_conn_pill, "ok", f"Connected ({len(xr_devs)})")
            if worn_st is True:
                self._set_pill(self._pill_xr, "ok", "XR Glasses: Worn")
            elif worn_st is False:
                self._set_pill(self._pill_xr, "ok", "XR Glasses: Off-head")
            else:
                self._set_pill(self._pill_xr, "ok", "XR Glasses: Connected")
            lines = []
            for d in xr_devs:
                parts = [str(d.get("name") or d.get("id") or "XR Glasses")]
                if d.get("connector"):
                    parts.append(f"Display: {d['connector']}")
                if isinstance(d.get("brightness"), (int, float)) and int(d["brightness"]) >= 0:
                    parts.append(f"Brightness: {int(d['brightness'])}%")
                if "power" in d:
                    parts.append("Power: On" if d.get("power") else "Power: Off")
                lines.append(" | ".join(parts))
            self._xr_conn_detail.setText("\n".join(lines))
        else:
            self._set_pill(self._xr_conn_pill, "off", "Disconnected")
            self._set_pill(self._pill_xr, "off", "XR Glasses: Disconnected")
            self._xr_conn_detail.setText(
                "No XR glasses detected. Connect supported USB-C XR glasses (RayNeo Air 3s, XREAL, Rokid, VITURE) "
                "and ensure Linux udev rules are installed (see About & Help)."
            )

        worn_txt = "Worn" if worn_st is True else ("Off-head" if worn_st is False else "Not detected")
        st_parts = [f"State: {worn_txt}", f"Fallback audio: {self._xr_prev_sink}"]
        if last_act:
            st_parts.append(f"Last action: {last_act}")
        self._xr_wear_status.setText("\n".join(st_parts))

    def _fetch_xr_status_async(self, force_refresh: bool, is_manual: bool) -> None:
        if self._xr_poll_busy:
            return
        self._xr_poll_busy = True

        def worker() -> None:
            xr_devs: list[dict] = []
            worn_st: object = None
            prev_sink = ""
            last_act = ""
            try:
                bus = dbus.SessionBus()
                iface = dbus.Interface(bus.get_object(BUS_NAME, OBJ_PATH), IFACE_NAME)
                if force_refresh:
                    mons = json.loads(str(iface.GetAllMonitorsJson(True)))
                    xr_devs = [m for m in mons if isinstance(m, dict) and m.get("backend") == "xr_glasses"]
                cfg = json.loads(str(iface.GetConfigJson()))
                worn_st = cfg.get("xr_wear_worn")
                xw = cfg.get("xr_wear") or {}
                prev_sink = str(xw.get("previous_audio_sink") or "Auto-detect")
                last_act = str(cfg.get("xr_wear_last_action") or "")
                if cfg.get("xr_devices") is not None:
                    xr_devs = list(cfg.get("xr_devices") or [])
                elif not force_refresh:
                    mons = json.loads(str(iface.GetAllMonitorsJson(False)))
                    xr_devs = [m for m in mons if isinstance(m, dict) and m.get("backend") == "xr_glasses"]
            except Exception:
                pass
            self.xr_status_done.emit(xr_devs, worn_st, prev_sink, last_act, is_manual)

        threading.Thread(target=worker, daemon=True).start()

    def _poll_xr_status(self) -> None:
        if not self.isVisible() or self.isMinimized():
            return
        self._fetch_xr_status_async(force_refresh=False, is_manual=False)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._xr_poll_timer.isActive():
            self._xr_poll_timer.start()

    def closeEvent(self, event) -> None:
        self._xr_poll_timer.stop()
        super().closeEvent(event)

    def _refresh_xr_status(self) -> None:
        self._xr_refresh_btn.setEnabled(False)
        self._status_lbl.setText("Refreshing XR glasses status...")
        self._fetch_xr_status_async(force_refresh=True, is_manual=True)

    def _on_xr_status_done(
        self,
        xr_devs: list,
        worn_st: object,
        prev_sink: str,
        last_act: str,
        is_manual: bool,
    ) -> None:
        self._xr_poll_busy = False
        self._xr_refresh_btn.setEnabled(True)
        self._update_xr_connection_ui(xr_devs, worn_st, prev_sink, last_act)
        if is_manual:
            self._status_lbl.setText(
                f"XR Glasses: {len(xr_devs)} connected" if xr_devs else "XR Glasses: Disconnected"
            )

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
