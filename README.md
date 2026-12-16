# LuxPane

A unified, single-pane Linux desktop lighting and display brightness suite featuring zero-dependency hardware drivers, a session D-Bus daemon, native panel widgets for **KDE Plasma 6**, **GNOME Shell**, **Hyprland / Sway / Niri (Waybar)**, and **XFCE / Cinnamon / COSMIC / i3 (System Tray)**, plus **OpenRGB** and **SignalRGB** implementations.

- **Live Interactive Widget Demo (GitHub Pages):** https://cmorche.github.io/luxpane/
- **External Device Setup Guide (HA, Hue, Vobot, WLED, HyperHDR, Smart TVs):** [EXTERNAL_DEVICES.md](EXTERNAL_DEVICES.md)
- **Windows Setup Binary (`LuxPane-Setup.exe`):** https://github.com/cmorche/luxpane/releases/latest
- **Full Write-Up & Downloads:** https://16bit.io/luxpane
- **Repository:** https://github.com/cmorche/luxpane

## Screenshots

| Synced Display & Keyboard RGB | Independent Keyboard Color & Spectrum Fade |
|---|---|
| ![Synced RGB and Display Brightness](screenshots/widget-synced.png) | ![Independent Keyboard and Fade](screenshots/widget-independent.png) |

### Settings & External Device Configuration (Example Setup)

![LuxPane Settings GUI with example connections](screenshots/settings-example.png)

- **Single-Pane Control Widget** (KDE Plasma 6, GNOME Shell 45–48+, Waybar/Hyprland/Sway/Niri, Universal PyQt6, Windows 10/11 Tray Flyout) with **per-monitor brightness sliders**, **per-monitor power on/off toggle icons** (`VCP 0xD6` / LG webOS `turnOffScreen`), and **trackpad-friendly tray icon scroll** with native Brightness OSD.
- **Per-App, Fullscreen & HDR Auto-Profiles (`auto_profiles.py`):** Event-driven KDE KWin / Hyprland / Sway / Windows foreground window & fullscreen rules, plus HDR detection with automatic D65 6500K OLED bias lighting.
- **Two-Way Vobot Mini Dock Screen Widget (`vobot_mini_dock/`):** Live LVGL 9.1 status card on the Vobot's display + physical rotary encoder control (rotate knob to adjust PC display brightness, click to cycle LuxPane scenes over UDP `:19520`/`:19521`).
- **OLED Care & Smart TV Power Sync (`oled_care.py`):** Pure-Python Wayland `ext_idle_notifier_v1` (respecting video playback idle inhibitors) + Windows `GetLastInputInfo` OLED idle dimmer/panel blackout, plus automatic Wake-on-LAN & SSAP wake/sleep sync with PC suspend/lock.
- **Home Assistant Two-Way MQTT Discovery (`ha_mqtt_bridge.py`):** Exposes your PC's monitors, Desk RGB, Keyboard RGB, and Scenes as native Home Assistant `light`, `select`, and `number` entities with LWT availability.
- **PC Hardware & Peripherals RGB (`openrgb_sdk.py`):** Zero-dependency OpenRGB SDK v3 client in Settings with per-category toggles for **RAM**, **GPU**, **Fans / Coolers / Motherboard / Case**, **Mice & Mousemats**, **Microphones / Headsets / Speakers**, and other peripherals.

## Supported Hardware & Protocols

1. **LG UltraGear Rear Hexagon / Sphere RGB Lighting**
   - USB VID `0x043E`, PID `0x9A8A` (Interface 1, Usage Page `0xFF01`, 64-byte `SC...ED` frames with CRC-8) and PID `0x9A57` (38GL950G).
   - Verified on LG UltraGear 27GS95QE-B. Supports power control, static slots 1-4, software brightness scaling, perceptual logarithmic saturation (`log(1 + 20s) / log(21)`), and host-driven Spectrum Fade.
2. **QMK / VIA / Vial / SignalRGB Keyboards**
   - Auto-discovers any QMK Raw HID keyboard (`Usage Page 0xFF60`, `Usage 0x61`, e.g., Keychron K/Q/V Pro) without hardcoded VID/PIDs.
   - Auto-probes **VIA v11/v12 Custom Lighting** (RGB Matrix channel `0x03`, RGBlight `0x02`, Backlight `0x01`), **VialRGB**, **QMK SignalRGB Pass-Through**, and **VIA Legacy**.
   - Syncs hue/saturation/fade with the monitor while maintaining an **independent Keyboard Brightness** slider, and restores pre-sync QMK animations (or lets you pick hardware effects + save to EEPROM) when unsynced.
3. **Unified Multi-Backend Display Brightness & VCP Engine (`monitor_control.py`)**
   - **`ddcutil`** (`/dev/i2c-*`) -- batched VESA DDC/CI queries for any standard external monitor.
   - **LG USB HID-I2C** (`043e:9a8a` / `9a39` / `9a40`, Usage Page `0xFF00`) -- tunnels full DDC/CI over USB, bypassing DisplayPort MST hub and Thunderbolt dock limitations.
   - **Gigabyte USB Billboard** (`2109:8883`) -- USB control-transfer OSD/KVM driver for M-series panels (with automatic echo validation for pure Billboard `2109:8884` revisions).
   - **Device-Agnostic XR / AR Smart Glasses (`xr_glasses.py`)** -- capability-driven backend for **RayNeo Air / GT** (`1bbb:af50`, `3941:af50`: 21-step hardware OLED brightness, panel power, one-tap 2D/3D SBS and 60/120 Hz toggles, wear auto-sleep, face-removal automation (see `xr_wear.py`), hardware volume & Standard/Whisper audio mode), **XREAL Air family** (`3318:*`), **VITURE** (`35ca:*`), and **Rokid** (`04d2:162f`), paired with sysfs DRM EDID -> KScreen Wayland connector matching.
   - **KDE `org.kde.ScreenBrightness`**, **GNOME `org.gnome.SettingsDaemon.Power.Screen`**, and **`systemd-logind` / `brightnessctl`** -- seamless Wayland/HDR and internal panel brightness integration across every Linux desktop.
4. **Philips Hue Zones, Vobot Mini Dock, WLED, Home Assistant & HyperHDR / Hyperion / HyperK (`philips_hue.py`, `accessories.py`, `vobot_mini_dock/`)**
   - Zero-dependency **Philips Hue Bridge** link-button pairing and **CLIP v2 Zone / Room** RGB control (`PUT /clip/v2/resource/grouped_light/<rid>` with Wide RGB D65 CIE `xy` conversion).
   - **Vobot Mini Dock (ESP32-S3)** 14-LED ambient RGB strip over Wi-Fi UDP (`:19520`) via a lightweight background MicroPython companion app + zero-Thonny CLI uploader (see `vobot_mini_dock/README.md`).
   - Zero-dependency async clients for **WLED** (`POST /json/state`), **Home Assistant REST API** (`/api/services/light/turn_on|turn_off`), **Home Assistant / ESPHome MQTT JSON** lights (persistent stdlib MQTT 3.1.1 keep-alive TCP socket), and **HyperHDR / Hyperion.NG / HyperK** JSON-RPC (`POST /json-rpc` priority 50).
   - Every accessory supports **Sync with Display**, **manual Color (Hue)**, independent **Fade**, and independent **Brightness** directly in the widget, plus built-in localhost & LAN auto-discovery in **Settings** (`luxpane-settings`).
5. **Internal Laptop Keyboard Backlight (Lid-Aware) (`laptop_kbd.py`)**
   - Choose between **External QMK**, **Internal Laptop Keyboard (lid open only)**, or **Both** via `org.freedesktop.UPower.KbdBacklight` and `LidIsClosed` gating.
6. **Smart TVs Used as Monitors (`tv_control.py`)**
   - Zero-dependency RFC 6455 WebSocket clients for **LG webOS TVs** (LG Connect Apps / SSAP `ws://:3000` & `wss://:3001` with client-key persistence, OLED/backlight brightness, screen power) and **Samsung Tizen Smart TVs** (`wss://:8002` + optional SmartThings REST).
7. **Solar / Custom-Time Display Dimming & Config GUI (`schedule_solar.py`, `desktop_ui/luxpane_config_ui.py`)**
   - Pure-Python NOAA sunrise/sunset or custom `HH:MM` smooth display dimming schedule with automatic manual-override pause and optional warm night RGB shift.
   - Dedicated dark-themed **Settings GUI** (`luxpane-settings`) launched directly from the widget for configuring Home Assistant/MQTT, HyperHDR, Smart TVs, keyboard target, schedule, and daemon options.
8. **Wayland PipeWire Ambient Mode (`ambient_wayland.py`)**
   - Uses XDG Desktop Portal (`org.freedesktop.portal.ScreenCast` with `persist_mode=2` restore tokens) and GStreamer `pipewiresrc` downscaled to 32x18 RGB for low-CPU single-zone ambient bias lighting with exponential smoothing.
9. **Scene Presets & Automatic Lock-Screen / Sleep Recovery (`lg_rgb_daemon.py` + `luxpane_cli.py`)**
   - One-click **Day / Night / Dark / Focus** scene presets and automatic LED shutoff on screen lock + USB/QMK recovery on sleep wake, plus real-time KDE `org.kde.ScreenBrightness` hot-plug signal listening.

## Desktop Environments Supported

| Desktop / Compositor | Frontend Component | Install Command |
|---|---|---|
| **KDE Plasma 6** | Native QML Plasmoid (`plasmoid/`) | `./install.sh --kde` |
| **GNOME 45 - 48+** | Native ESM Shell Extension (`gnome-extension/`) | `./install.sh --gnome` |
| **Arch / Hyprland / Sway / Niri** | Waybar Module + Floating Popover (`waybar/` + `desktop_ui/`) | `./install.sh --waybar` |
| **XFCE / Cinnamon / MATE / COSMIC / i3** | StatusNotifier / XEmbed Tray (`desktop_ui/rgb_control_ui.py --tray`) | `./install.sh --tray` |
| **Windows 10 / 11** | Twinkle Tray-Style Taskbar Flyout (`windows/luxpane_win.py` + `build_exe.ps1`) | See `windows/README.md` |
| **OpenRGB (Linux / Windows)** | Native C++ `RGBController` (`openrgb/`) | See `openrgb/README.md` |
| **SignalRGB (Windows)** | Custom HID Plugin (`signalrgb/LG_27GS95QE.js`) | See `signalrgb/README.md` |

## Repository Structure

```text
.
|-- lg_rgb.py               # LG UltraGear USB HID RGB CLI & persistent device driver
|-- qmk_srgb.py             # Multi-protocol QMK / VIA / Vial / SignalRGB keyboard driver & CLI
|-- monitor_control.py      # Unified multi-backend display brightness & DDC/CI engine
|-- lg_monitor_ddc.py       # LG USB HID-to-I2C DDC/CI bridge CLI & driver
|-- gigabyte_m27q.py        # Gigabyte USB Billboard control-transfer CLI & driver
|-- xr_glasses.py           # Device-agnostic XR glasses driver (RayNeo / XREAL / VITURE / Rokid)
|-- xr_wear.py              # XR wear detection: fullscreen-on-glasses media pause/resume, audio restore, idle power-off
|-- rayneo_hid.py           # Backwards-compatible shim delegating to xr_glasses.py
|-- accessories.py          # Async WLED, Home Assistant REST/MQTT, HyperHDR, and Hue driver
|-- accessories.example.json# Sample ~/.config/luxpane/accessories.json configuration
|-- philips_hue.py          # Philips Hue Bridge pairing & CLIP v2 Zone/Room RGB controller
|-- tv_control.py           # LG webOS SSAP & Samsung Tizen Smart TV WebSocket controller
|-- laptop_kbd.py           # Lid-aware internal laptop keyboard backlight (UPower/sysfs)
|-- schedule_solar.py       # Pure-Python NOAA sunrise/sunset & custom-time dimming scheduler
|-- luxpane_paths.py        # Cross-platform config path helper (Linux ~/.config & Windows %APPDATA%)
|-- ambient_wayland.py      # XDG ScreenCast Portal + GStreamer PipeWire ambient color engine
|-- luxpane_cli.py          # D-Bus CLI for hotkeys (scenes, ambient mode, lock auto-off)
|-- lg_rgb_daemon.py        # Session D-Bus service (com.local.LGUltraGearRGB)
|-- plasmoid/               # KDE Plasma 6 single-pane panel applet
|-- gnome-extension/        # GNOME Shell 45-48+ top-bar extension
|-- waybar/                 # Waybar custom module & Hyprland/Sway window rules
|-- desktop_ui/             # Universal PyQt6 popover, system tray, and Settings GUI
|-- windows/                # Windows 10/11 Twinkle Tray-style taskbar app + Inno Setup installer
|-- openrgb/                # OpenRGB C++ controller reference implementation
|-- signalrgb/              # SignalRGB Windows JavaScript HID plugin
|-- udev/                   # Linux udev uaccess rules (hidraw, usb, i2c-dev)
|-- systemd/                # User systemd unit templates
`-- install.sh              # Cross-desktop installer script
```

## Quick Start

### Windows 10 / 11 (PowerShell)

Fetches the latest `LuxPane-Setup.exe` from GitHub Releases, installs silently, adds LuxPane to your user `PATH`, and launches it:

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

### Linux

1. **Install Linux udev rules** (grants non-root access to `/dev/hidraw*`, `/dev/bus/usb/*`, and `/dev/i2c-*`):
   ```bash
   sudo cp udev/70-monitor-rgb.rules /etc/udev/rules.d/70-monitor-rgb.rules
   sudo udevadm control --reload-rules
   sudo udevadm trigger --subsystem-match=hidraw --subsystem-match=usb --subsystem-match=i2c-dev
   ```
2. **Run the installer** (auto-detects `$XDG_CURRENT_DESKTOP`, or pass `--kde`, `--gnome`, `--waybar`, or `--tray`):
   ```bash
   chmod +x install.sh
   ./install.sh
   ```

## CLI Usage Examples

```bash
# LG UltraGear rear RGB lighting
python3 lg_rgb.py on
python3 lg_rgb.py off
python3 lg_rgb.py color 00d9ff --brightness 0.6
python3 lg_rgb.py fade --period 20 --brightness 0.8

# QMK / VIA / Vial / SignalRGB keyboards
python3 qmk_srgb.py list
python3 qmk_srgb.py info
python3 qmk_srgb.py color 00d9ff --brightness 0.7
python3 qmk_srgb.py effect rainbow_chevron --speed 0.5

# Unified display brightness & VCP controls
python3 monitor_control.py list
python3 monitor_control.py set <monitor_id> brightness 50

# LuxPane D-Bus CLI (ideal for hotkeys & scripts)
python3 luxpane_cli.py scene night
python3 luxpane_cli.py ambient toggle
python3 luxpane_cli.py lock-auto-off on
python3 accessories.py init-config
```

## Acknowledgments & Inspiration

LuxPane's clean-room drivers, desktop UX, and local protocol integrations were informed and inspired by the following open-source projects, documentation, and specifications:

- **[OpenRGB](https://gitlab.com/CalcProgrammer1/OpenRGB)** -- LG UltraGear USB HID (`043e:9a8a` / `9a57`) protocol research, CRC-8 framing reference, and the OpenRGB TCP SDK v3 specification for PC hardware RGB (RAM, GPU, fans, mice, microphones).
- **[Twinkle Tray](https://github.com/xanderfrangos/twinkle-tray)** -- Inspiration for the single-pane Windows taskbar flyout UX, tray scroll-wheel brightness control, and per-display sliders.
- **[ddcutil](https://github.com/rockowitz/ddcutil)** -- Linux VESA MCCS DDC/CI brightness and `VCP 0xD6` display power control.
- **[QMK Firmware](https://github.com/qmk/qmk_firmware), [VIA](https://www.caniusevia.com/), [Vial](https://github.com/vial-kb/vial-qmk) & [SignalRGB](https://signalrgb.com/)** -- Raw HID (`0xFF60`/`0x61`) keyboard lighting protocols and plugin documentation.
- **[bscpylgtv](https://github.com/chros73/bscpylgtv) & [ColorControl](https://github.com/Maassoft/ColorControl)** -- LG webOS SSAP picture brightness, `turnOffScreen`/`turnOnScreen`, and `com.webos.app.factorywin` Service Menu trigger documentation.
- **[Vobot Mini Dock SDK](https://doc.myvobot.com/)** -- Official MicroPython `peripherals.ambient_light` and LVGL 9.1 rotary encoder key-event documentation.
- **[WLED](https://kno.wled.ge/), [HyperHDR](https://github.com/awawa-dev/HyperHDR) / [Hyperion.NG](https://github.com/hyperion-project/hyperion.ng), [Philips Hue CLIP v2](https://developers.meethue.com/) & [Home Assistant MQTT Discovery](https://www.home-assistant.io/integrations/mqtt/)** -- Local JSON HTTP, JSON-RPC, CLIP v2, and MQTT Discovery specifications.
- **KDE Plasma 6 (`PowerDevil` / `KWin` / `ScreenBrightness`), GNOME Shell, Waybar, Wayland `ext-idle-notify-v1` & XDG Desktop Portal** -- Native Linux desktop brightness, OSD, touchpad `WheelHandler`, `ScreenCast`, and idle notification protocols.

## License

MIT License. See `LICENSE`.
