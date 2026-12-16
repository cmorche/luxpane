# Vobot Mini Dock Two-Way Screen Widget & Ambient RGB Guide

Controls the Vobot Mini Dock's built-in 14-LED ambient RGB strip over Wi-Fi (UDP port `19520`) in sync with LuxPane on Linux or Windows — or independently with its own manual color slider, brightness slider, or standalone spectrum fade — while keeping your clock, weather, Home Assistant, or `nvtop` apps on screen.

When you open the **LuxPaneRGB** app on the Vobot Mini Dock's screen, it also acts as a **two-way LVGL 9.1 desk controller**:
- **Live Card Dashboard:** Displays a live connection status dot (green = active, amber = waiting), color-coded Scene pill (`DAY` / `NIGHT` / `FOCUS` / `AMBIENT` / `DARK`), a Desk RGB card (glowing swatch, `#RRGGBB` readout, and RGB brightness bar), and a PC Displays brightness card.
- **Physical Rotary Encoder Knob (`UDP :19521` back to PC):**
  - **Rotate Knob:** Adjusts all active PC monitor brightnesses (`+/- 5%`) with native desktop Brightness OSD.
  - **Single Click (`1x`):** Cycles LuxPane Scene presets (`Day` -> `Night` -> `Focus` -> `Dark`).
  - **Double Click (`2x`):** Toggles Desk RGB Power On/Off.
  - **Press ESC:** Exits cleanly back to your clock/launcher while background RGB UDP sync keeps running.

## Step 1: Enable Developer Mode on the Vobot Mini Dock

1. On the Vobot Mini Dock screen, open **Settings -> Miscellaneous -> Experimental Features -> Developer Mode** and toggle it **ON**.
2. **Hard power-cycle** the dock: unplug power completely until the screen turns black, wait 2 seconds, then plug power back in.

## Step 2: Connect the USB-C Data Cable (One-Time Setup)

1. Connect a USB-C **data** cable from your computer to the side port labeled **COMPUTER** on the Vobot Mini Dock.
   - *USB Hub Nesting Note:* The Vobot Mini Dock contains two internal USB hubs. If you chain it behind a Thunderbolt dock **and** a monitor USB hub, Linux may hit the USB 2.0 5-hub nesting limit and block the internal ESP32-S3 (`303a:1001`) from enumerating. Plug it directly into your computer (or one tier shallower) just for this 5-second upload; afterward you can plug it right back into your monitor hub because LuxPane controls it over Wi-Fi.
2. On Fedora / Linux with `ModemManager`, make sure you installed `udev/70-monitor-rgb.rules` (includes `ENV{ID_MM_DEVICE_IGNORE}="1"` for `303a:1001` so `ModemManager` does not send AT probes to the ESP32-S3):
   ```bash
   sudo cp udev/70-monitor-rgb.rules /etc/udev/rules.d/70-monitor-rgb.rules
   sudo udevadm control --reload-rules && sudo udevadm trigger --subsystem-match=tty --subsystem-match=usb
   ```

## Step 3: Upload `/apps/LuxPaneRGB` (Zero-Thonny CLI, ~5 Seconds)

Find the Vobot's ESP32-S3 serial port (`303a:1001`, typically `/dev/ttyACM0` or `/dev/ttyACM1`) and run:

```bash
python3 vobot_mini_dock/install_to_vobot.py /dev/ttyACM1
```

The script interrupts MicroPython cleanly with `Ctrl+C`, enters Raw REPL (`Ctrl+A`), streams `/apps/LuxPaneRGB/__init__.py` and `/apps/LuxPaneRGB/manifest.yml` in 512-byte base64 chunks, verifies exact byte count on flash, and performs a clean hardware RTS reset so `APP_MGR` loads `LuxPaneRGB[0]: on_boot` without hitting LVGL soft-reboot `MemoryError`.

## Step 4: Add to LuxPane

1. Open **LuxPane Settings** (`luxpane-settings` on Linux, or **Settings...** in the Windows tray menu).
2. Under **Accessories**, choose **Vobot Mini Dock (UDP :19520)**, enter your dock's LAN IP (e.g. `192.168.68.60`), click **Add Accessory**, then **Save & Apply Settings**.
3. In the LuxPane widget, you can now:
   - Leave **Sync** checked to mirror Display RGB, Scenes, Spectrum Fade, Ambient Mode, and Lock Auto-Off.
   - Uncheck **Sync** to pick a **manual Color (Hue)** or enable an independent **Fade** directly on the Vobot Mini Dock while keeping its own brightness slider.
