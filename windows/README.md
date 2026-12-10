# LuxPane for Windows (Twinkle Tray-Style Taskbar Flyout)

Native Windows 10 / Windows 11 system tray application that brings LuxPane's single-pane display brightness and desk RGB suite to the Windows taskbar.

## Features

- **Taskbar Flyout (Twinkle Tray style):** Left-click the tray icon to pop open a dark frameless flyout anchored cleanly above the Windows taskbar; middle-click toggles RGB power; right-click opens quick scenes, settings, and "Run at Windows Startup".
- **Multi-Display Brightness:**
  - External DDC/CI monitors via native Windows `dxva2.dll` (`GetMonitorBrightness` / `SetMonitorBrightness`).
  - Internal laptop panels via Windows WMI (`WmiMonitorBrightnessMethods`).
  - Configured **LG webOS (SSAP)** and **Samsung Tizen** Smart TVs over LAN.
- **USB HID Lighting (`hidapi`):**
  - **LG UltraGear Hexagon RGB** (`043e:9a8a` / `043e:9a57`, Usage Page `0xFF01`) with logarithmic saturation, swatches, Spectrum Fade, and **Windows Screen Ambient Mode**.
  - **QMK / VIA keyboards** (`Usage Page 0xFF60`, `Usage 0x61`) with independent power, color sync, and brightness.
- **Smart Desk Ecosystem:**
  - **Philips Hue Bridge & Zones (CLIP v2)** (link-button pairing + Zone RGB control).
  - **Home Assistant (REST & MQTT)**, **WLED**, and **HyperHDR / Hyperion / HyperK** (with LAN discovery).
- **Automation:**
  - One-click **Day / Night / Dark / Focus** scene presets.
  - **NOAA Sunrise/Sunset** or **Custom HH:MM** display dimming schedule.
  - **Auto-Off LEDs on Lock (`Win+L`)** via Windows `WTSRegisterSessionNotification` (`WM_WTSSESSION_CHANGE`).

## Download Compiled Windows Installer

Download the prebuilt Windows 10/11 (x64) installer **`LuxPane-Setup.exe`** (or portable **`LuxPane.exe`**) directly from:
- **GitHub Releases:** https://github.com/cmorche/luxpane/releases/latest
- **16bit.io Mirror:** https://16bit.io/downloads/LuxPane-Setup.exe

## Quick Start (From Source)

```powershell
cd luxpane
pip install -r windows\requirements.txt
pythonw windows\luxpane_win.py
```

## Building a Standalone `LuxPane.exe`

```powershell
pip install -r windows\requirements.txt pyinstaller
.\windows\build_exe.ps1
```

The resulting single-file binary is output to `dist\LuxPane.exe`. Settings are stored locally in `%APPDATA%\LuxPane\`.
