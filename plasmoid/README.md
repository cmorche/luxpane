# KDE Plasma 6 Panel Widget (`com.local.lgultragearrgb`)

A streamlined, single-pane KDE Plasma 6 applet combining RGB lighting, QMK keyboard sync, and per-display screen brightness sliders in one popup:

- **Hexagon RGB Section:**
  - Master Power switch (also toggled by middle-clicking the panel icon).
  - Live `#RRGGBB` hex readout, hue angle, and rainbow Hue slider.
  - Monitor RGB Brightness slider and perceptual logarithmic Saturation slider (`log(1 + 20s) / log(21)`).
  - 8 quick preset color swatches and continuous **Spectrum Fade** mode with adjustable cycle speed.
- **QMK Keyboard Section:**
  - Auto-detected QMK Raw HID keyboard sync toggle with an independent **Keyboard Brightness** slider.
  - Standalone QMK hardware effect selector, effect speed slider, and EEPROM save button when color sync is disabled.
- **Active Display Brightness Sections:**
  - Appends a dedicated **Screen Brightness** slider section for each active external display discovered via `ddcutil`, LG USB HID-I2C, Gigabyte USB, or KDE `org.kde.ScreenBrightness`.
  - Additional VCP controls (inputs, contrast, volume, standby) remain available via the `monitor_control.py` and `lg_monitor_ddc.py` CLI tools when needed.

## Installation & Upgrade

Run `./install.sh` from the repository root, or install manually:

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
- `SetKeyboardSync(b enabled) -> s`
- `SetKeyboardBrightness(d brightness) -> s`
- `SetKeyboardEffect(i effect_id, d speed) -> s`
- `SaveKeyboardEEPROM() -> s`
- `GetAllMonitorsJson(b force_refresh) -> s`
- `SetMonitorProperty(s monitor_id, s prop, i val) -> s`
