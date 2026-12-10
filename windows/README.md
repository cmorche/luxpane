# LuxPane for Windows (Twinkle Tray-Style Taskbar Flyout)

Native Windows 10 / Windows 11 system tray application that brings LuxPane's single-pane display brightness and desk RGB suite to the Windows taskbar.

## Features

- **Taskbar Flyout (Twinkle Tray style):** Left-click the tray icon to pop open a dark frameless flyout anchored cleanly above the Windows taskbar; middle-click toggles RGB power; **mouse wheel or Precision Touchpad two-finger scroll over the system tray** (or global **`Ctrl+Alt+Up` / `Ctrl+Alt+Down`** hotkeys) adjusts all active display brightnesses with a translucent Windows 11-style OSD pill.
- **Multi-Display Brightness & Per-Monitor Power:**
  - External DDC/CI monitors via native Windows `dxva2.dll` (`GetMonitorBrightness` / `SetMonitorBrightness` + `SetVCPFeature` `0xD6` power on/off icon).
  - Internal laptop panels via Windows WMI (`WmiMonitorBrightnessMethods`).
  - Configured **LG webOS (SSAP)** (including **Open LG Service Menu** button) and **Samsung Tizen** Smart TVs over LAN.
- **USB HID Lighting (`hidapi`):**
  - **LG UltraGear Hexagon RGB** (`043e:9a8a` / `043e:9a57`, Usage Page `0xFF01`) with logarithmic saturation, swatches, Spectrum Fade, and **Windows Screen Ambient Mode**.
  - **QMK / VIA keyboards** (`Usage Page 0xFF60`, `Usage 0x61`) with independent power, color sync, and brightness.
- **Smart Desk Ecosystem:**
  - **Philips Hue Bridge & Zones (CLIP v2)** (link-button pairing + Zone RGB control).
  - **Home Assistant (1-click Fetch HA Lights REST picker, outbound MQTT, and Bi-Directional MQTT Discovery)**, **Vobot Mini Dock (two-way LVGL screen & knob)**, **WLED**, and **HyperHDR / Hyperion / HyperK** (with LAN discovery).
- **Automation & OLED Care:**
  - One-click **Day / Night / Dark / Focus** scene presets.
  - **Per-App, Fullscreen & Windows HDR Auto-Profiles** (`DISPLAYCONFIG_GET_ADVANCED_COLOR_INFO` with D65 6500K OLED bias lighting).
  - **OLED Idle Dimmer** (`GetLastInputInfo` + `SHQueryUserNotificationState` video/game inhibitor check) and **Smart TV Wake/Sleep Sync** with PC lock.
  - **NOAA Sunrise/Sunset** or **Custom HH:MM** display dimming schedule.
  - **Auto-Off LEDs on Lock (`Win+L`)** via Windows `WTSRegisterSessionNotification` (`WM_WTSSESSION_CHANGE`).

## Quick Install (PowerShell)

Automatically downloads the latest Windows installer from GitHub Releases, installs LuxPane silently, adds it to your user `PATH`, and launches it:

```powershell
$tmp = "$env:TEMP\LuxPane-Setup.exe"
$dir = "$env:LOCALAPPDATA\Programs\LuxPane"
Invoke-WebRequest -Uri "https://github.com/cmorche/luxpane/releases/latest/download/LuxPane-Setup.exe" -OutFile $tmp
Start-Process -FilePath $tmp -ArgumentList "/VERYSILENT", "/NORESTART" -Wait
Remove-Item $tmp -Force
$p = [Environment]::GetEnvironmentVariable("Path", "User")
if ($p -notlike "*$dir*") { [Environment]::SetEnvironmentVariable("Path", "$p;$dir", "User") }
Start-Process "$dir\LuxPane.exe"
```

## Download Compiled Windows Installer

Download the prebuilt Windows 10/11 (x64) installer **`LuxPane-Setup.exe`** (or portable **`LuxPane.exe`**) directly from:
- **GitHub Releases:** https://github.com/cmorche/luxpane/releases/latest
- **Direct Installer Download:** https://github.com/cmorche/luxpane/releases/latest/download/LuxPane-Setup.exe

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
