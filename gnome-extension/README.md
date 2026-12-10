# LuxPane GNOME Shell Extension (`luxpane@16bit.io`)

Native ESModule GNOME Shell extension targeting GNOME 45, 46, 47, and 48+.

## Features

- Adds a color-status icon + live RGB indicator dot to the GNOME Shell top bar:
  - **Middle-click:** Toggles RGB power on/off.
  - **Mouse wheel or two-finger trackpad scroll (`Clutter.ScrollDirection.SMOOTH`):** Adjusts all active display brightnesses together with GNOME Shell's native Brightness OSD.
- Single-pane popup menu matching the KDE Plasma 6 widget:
  - One-click **Day / Night / Dark / Focus** scene preset buttons.
  - Hexagon RGB master switch and `#RRGGBB` readout.
  - Hue, Monitor RGB Brightness, and logarithmic Saturation sliders.
  - 8 quick preset color swatches, **Spectrum Fade** toggle + Cycle Period slider, **Ambient Mode (Screen)**, and **Auto-Off LEDs on Lock**.
  - Independent QMK keyboard power/sync/color/brightness controls and standalone QMK Hardware Effect submenu (with EEPROM save).
  - Dynamic Screen Brightness slider rows with **per-monitor Power On/Off icon buttons** (`VCP 0xD6` / LG webOS screen power) for each active display.
- Uses asynchronous `Gio.DBus.session.call` requests against `com.local.LGUltraGearRGB` with single-in-flight throttling so the GNOME Shell compositor thread never blocks.

## Installation

From the repository root:

```bash
./install.sh --gnome
```

On Wayland GNOME sessions, log out and log back in once so GNOME Shell discovers the newly installed extension directory (`~/.local/share/gnome-shell/extensions/luxpane@16bit.io`), then enable it:

```bash
gnome-extensions enable luxpane@16bit.io
```
