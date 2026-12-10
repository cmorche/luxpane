# LuxPane KDE Plasma 6 Panel Widget (`com.local.lgultragearrgb`)

A streamlined, single-pane KDE Plasma 6 applet combining one-click Scene Presets, Display Ambient RGB, QMK keyboard lighting, WLED / Home Assistant accessories, and per-display screen brightness sliders in one popup:

- **Scene Presets:** One-click **Day**, **Night**, **Dark**, and **Focus** buttons (customizable via `luxpane_cli.py save-scene`).
- **Hexagon RGB Section:**
  - Master Power switch (also toggled by middle-clicking the panel icon).
  - Live `#RRGGBB` hex readout, hue angle, and rainbow Hue slider.
  - Monitor RGB Brightness slider and perceptual logarithmic Saturation slider (`log(1 + 20s) / log(21)`).
  - 8 quick preset color swatches, **Spectrum Fade** mode with adjustable cycle speed, and **Ambient Mode (Screen)** using Wayland PipeWire capture.
- **Independent QMK Keyboard & Network Accessories Sections:**
  - Independent power switch, color sync toggle, independent color/brightness sliders, standalone QMK hardware effect selector, and EEPROM save button.
  - Dynamic **WLED / Home Assistant** accessory rows (power, sync, debounced brightness) populated from `~/.config/luxpane/accessories.json`.
- **Panel Icon Gestures:**
  - **Left-click:** Opens/closes the single-pane control popup.
  - **Middle-click:** Toggles Display RGB power on/off.
  - **Mouse wheel or two-finger trackpad scroll over the icon:** Adjusts all active display brightnesses together with KDE's native Brightness OSD (`WheelHandler` with `PointerDevice.Mouse | PointerDevice.TouchPad`, Natural Scrolling `wheel.inverted` normalization, and fractional delta accumulation).
- **Active Display Brightness, Power & Screen Lock Auto-Off:**
  - Appends a dedicated **Screen Brightness** slider and **Power On/Off toggle icon** (`VCP 0xD6` Standby/Wake or LG webOS `turnOffScreen`/`turnOnScreen`) for each active display discovered via `ddcutil`, LG USB HID-I2C, Gigabyte USB, KDE `org.kde.ScreenBrightness`, or Smart TVs.
  - Toggleable **Auto-Off LEDs on Screen Lock** with automatic unlock recovery.

## Installation & Upgrade

Run `./install.sh --kde` from the repository root, or install manually:

```bash
kpackagetool6 -t Plasma/Applet -i plasmoid
# Or to upgrade an existing installation:
kpackagetool6 -t Plasma/Applet -u plasmoid
systemctl --user restart plasma-plasmashell.service
```

## Session D-Bus Interface

The widget talks to `com.local.LGUltraGearRGB` at `/com/local/LGUltraGearRGB` (`lg_rgb_daemon.py`):

- `GetStateJson() -> s`
- `SetPower(b enabled) -> s`
- `SetHSV(d hue, d saturation, d brightness) -> s`
- `SetFade(b enabled, d period, d brightness) -> s`
- `SetAmbient(b enabled) -> s`
- `SetAutoOffOnLock(b enabled) -> s`
- `GetScenesJson() -> s` / `ApplyScene(s scene_id) -> s` / `SaveScene(s scene_id, s label) -> s`
- `SetKeyboardPower(b enabled) -> s` / `SetKeyboardSync(b enabled) -> s`
- `SetKeyboardHSV(d hue, d saturation, d brightness) -> s` / `SetKeyboardBrightness(d brightness) -> s`
- `SetKeyboardEffect(i effect_id, d speed) -> s` / `SaveKeyboardEEPROM() -> s`
- `GetAccessoriesJson() -> s` / `ReloadAccessories() -> s`
- `SetAccessoryPower(s id, b on) -> s` / `SetAccessorySync(s id, b sync) -> s` / `SetAccessoryBrightness(s id, d bri) -> s`
- `GetAllMonitorsJson(b force_refresh) -> s`
- `SetMonitorProperty(s monitor_id, s prop, i val) -> s` (`brightness`, `power`)
- `AdjustAllMonitorsBrightness(i delta_pct, b show_osd) -> s` / `SetAllMonitorsBrightness(i pct, b show_osd) -> s`
- `GetConfigJson() -> s` / `SaveConfigJson(s json) -> s` / `DiscoverLanDevicesJson() -> s`
- `PairTV(s kind, s ip) -> s` / `OpenLGServiceMenu(s ip, s ir_key) -> s`
- `PairHueBridge(s ip) -> s` / `GetHueZonesJson(s ip) -> s` / `GetHomeAssistantLightsJson(s url, s token) -> s`
- `NotifyActiveWindow(s app_class, s title, b is_fullscreen)` (event-driven KWin Auto-Profiles hook)
