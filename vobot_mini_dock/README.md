# Vobot Mini Dock Ambient RGB Bridge for LuxPane

Controls the Vobot Mini Dock's built-in RGB ambient light strip over Wi-Fi (UDP port `19520`) in sync with LuxPane on Linux or Windows, even while your clock/weather/other apps stay on screen.

## Setup (One-Time, ~1 Minute)

The stock Vobot Mini Dock firmware does not expose a network RGB API out of the box, so LuxPane uses a tiny (~3 KB) MicroPython companion app via the official `peripherals.ambient_light` SDK:

1. On the Vobot Mini Dock, enable **Developer Mode** (`Settings -> Miscellaneous -> Experimental Features -> Developer Mode`).
2. Unplug power until the screen turns dark, connect a USB-C data cable to the **COMPUTER** port, and power it back on.
3. Upload `/apps/LuxPaneRGB` using either:
   - **Included CLI uploader:**
     ```bash
     python3 vobot_mini_dock/install_to_vobot.py /dev/ttyACM1   # or COM4 on Windows
     ```
   - **Or Thonny IDE:** Open `View -> Files` and copy `vobot_mini_dock/LuxPaneRGB/` into `/apps/LuxPaneRGB/` on the device, then press `Ctrl+D`.
4. In **LuxPane Settings** (`luxpane-settings` on Linux or `Settings...` on Windows), add a **Vobot Mini Dock (UDP)** accessory with your dock's IP (e.g., `192.168.68.60`) and port `19520`.
