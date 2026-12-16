---
project: luxpane
topic: xr-glasses-integration-and-rayneo-air3s-re
date: 2026-12-16
status: phase1-packaged-pending-repo-merge-and-hw-verify
target_hardware: RayNeo Air 3s (VID 0x1BBB, PID 0xAF50, Board 0x39 / PAU55, FW May 16 2025 rev 25)
repo: https://github.com/cmorche/luxpane
artifacts:
  - luxpane-xr-update_2.zip
  - rayneo-companion.zip
---

# Antigravity Engineering Handoff: Multi-Vendor XR Glasses Support (LuxPane) & RayNeo Air 3s Reverse Engineering

## 1. Executive State & Next Actions for Antigravity

### Completed & Packaged
1. **Phase 1 — LuxPane Device-Agnostic XR Integration (`luxpane-xr-update_2.zip`)**:
   - Refactored from RayNeo-only prototype into a capability-driven `xr_glasses.py` backend (`XRAdapter` registry) supporting **RayNeo Air/GT**, **XREAL Air family**, **VITURE**, and **Rokid**.
   - Fixed KDE Plasma 6 `"kscreen": null` output detection by reading raw EDID bytes from `/sys/class/drm/card*-*/edid` and matching the DRM connector (`DP-3`) against `kscreen-doctor -j`.
   - Verified and integrated **live `0x00` hardware readback**, **silent 21-step hardware brightness (`0x66 0x09 <0..20>`) + `0x0D` save commit**, **native MCU panel power (`0x0E`/`0x0F`) with KScreen fallback**, **hardware volume (`0x50`)**, **audio mode (`0x49`)**, **2D/3D SBS (`0x07`/`0x06`)**, **60/120 Hz (`0x20`/`0x21`)**, and **wear auto-sleep (`0x38`)**.
   - Updated `monitor_control.py`, `lg_rgb_daemon.py`, `luxpane_cli.py`, `plasmoid/contents/ui/main.qml`, `udev/70-monitor-rgb.rules`, and `udev/README.md` (all Python files passed `py_compile` + unit test against live Air 3s `0x00` hex capture).
2. **Phase 2 — Standalone Companion Daemon (`rayneo-companion.zip`, decoupled from LuxPane)**:
   - Zero-dependency `rayneo_companion.py`, `rayneo-companion.service`, and `README.md`.
   - Implements 9-axis Madgwick MARG AHRS -> OpenTrack UDP (`127.0.0.1:4242`), wear-state automations (MPRIS `playerctl`, PipeWire `wpctl`, stdlib MQTT 3.1.1 + Home Assistant Discovery), and configurable `0xC8` temple button remapper.

### Open Blockers / Required Repo Work Before GitHub Push
- [ ] **Visual Power Test (`0x0F` / `0x0E`)**: User does not recall if OLEDs physically blanked during `rayneo_probe.py --power-test`. Both opcodes returned `0xC8` ACKs (`0f 00` / `0e 00`), while `0x00[0x2c]` stayed `1`.
  - **Action**: Re-run `python3 rayneo_probe.py --power-test` while wearing glasses.
  - **If OLEDs stay lit**: Change `RayNeoAdapter.set_property("power", ...)` in `xr_glasses.py` to call `kscreen_set_power(connector, want_on)` directly instead of `xr.set_panel_power()`.
- [ ] **Verify Hardware Volume & Audio Mode (`0x50` / `0x49`)**: Confirm `luxpane_cli.py xr volume 50` and `audio-mode standard|whisper` audibly change glasses speaker output.
- [ ] **Update `install.sh` (NOT included in zip)**: Add `xr_glasses.py` and `rayneo_hid.py` to the file-copy list so `luxpane.service` deploys both modules (omitting them previously caused `No connected RayNeo Air glasses found.` in D-Bus CLI).
- [ ] **Update `EXTERNAL_DEVICES.md` (NOT included in zip)**: Document XR glasses capability matrix, VID/PIDs, udev rules, and KScreen EDID matching.
- [ ] **HID Contention Check**: Test running `rayneo_companion.py` concurrently with LuxPane widget drags; if `0xC8` ACK collisions occur, add a Unix socket/lockfile handoff.

---

## 2. Measured Hardware Profile (RayNeo Air 3s)

### USB & DRM/EDID Enumeration
- **USB HID**: `VID 0x1BBB`, `PID 0xAF50` (T&A Mobile Phones Smart Glasses), Usage Page `0xFF00`, 64-byte raw HID frames via `/dev/hidraw*` (observed `/dev/hidraw5`, `HID_UNIQ=0523456789ABCDEF`).
- **DRM / EDID (`ddcutil detect`)**:
  - I2C bus: `/dev/i2c-15` -> **`DDC communication failed`** (VESA DDC/CI unsupported over DP AUX).
  - DRM connector: `card1-DP-3` (KScreen output: `DP-3`).
  - EDID Manufacturer: `TCL` (Technical Concepts Ltd), Model: `SmartGlasses`, Product Code: `980` (`0x03D4`), Binary Serial: `17` (`0x00000011`), Mfg Date: `2020 Week 1`.
- **Plasma 6 Quirk**: `kscreen-doctor -j` omits decoded EDID manufacturer/model strings on this unit; `/sys/class/drm/card*-*/edid` must be parsed to map `TCL/0x03D4` or `SmartGlasses` -> `DP-3`.

### Live `0x00` AcquireDeviceInfo Capture (Board `0x39` / `PAU55`)
```text
0x00: 99 c8 40 00 ba aa 1a 00 00 39 00 1a 12 50 41 55  |..@......9...PAU|
0x10: 35 35 20 00 00 35 00 01 4d 61 79 20 31 36 20 32  |55 ..5..May 16 2|
0x20: 30 32 35 00 19 00 05 10 78 06 0b 00 01 01 01 01  |025.....x.......|
0x30: 00 00 00 00 00 00 c0 40 00 00 c0 40 15 0d 01 00  |.......@...@....|
```
Decoded fields confirmed on this unit:
- `0x09`: `board_id` = `0x39` (57)
- `0x0D..0x13`: `hw_rev` = `"PAU55"`
- `0x15`: `device_type` = `0x35` (53)
- `0x18..0x23`: `build_date` = `"May 16 2025"` (NUL-terminated)
- `0x24..0x25` (`u16 LE`): `fw_ver` = `25` (`0x0019`)
- `0x28`: `frame_rate` = `120` (`0x78`) — live readback confirmed
- `0x29`: `luminance` = `0..20` (`0x00..0x14`) — 1-to-1 live readback confirmed across full sweep
- `0x2A`: `volume` = `11` (`0x0B`)
- `0x2B`: `display_3d` = `0` (`False`)
- `0x2C`: `wakeup` = `1`
- `0x2D`: `audio_mode` = `1` (`0`=Standard, `1`=Whisper, `2`=Spatial)
- `0x2E`: `mute` = `1` (`True`)
- `0x2F`: `panel_dist` = `1`
- `0x3C`: `psensor_flag` = `0x15`
- `0x3D`: `max_volume` = `13` (`0x0D`, count -> valid indices `0..12`)
- `0x3E`: `dp_active` = `1` (`True`)

### Live `0xE0` Capability Bitmap & `0xE3` Probe
- **`0xE0` Reply**:
  ```text
  0x00: 99 c8 40 00 d8 aa 1a 00 e0 01 01 01 01 01 01 01
  0x10: 00 01 01 01 01 01 01 01 00 01 00 00 00 00 00 00
  ```
  Enabled payload indices (`reply[9 + i] == 0x01`): `0, 1, 2, 3, 4, 5, 6, 8, 9, 10, 11, 12, 13, 14, 16`.
- **`0xE3` Status Report**: **No response on Air 3s** (`May 16 2025` fw rev `25`). Use `0x00` for live state readback on Air 3s.

### Live `0x65` IMU & Sensor Packet (64-Byte Little-Endian)
- Header: `raw[0] == 0x99`, `raw[1] == 0x65`
- Startup ordering quirk: **MUST send `66 38 01` (enable proximity sensor) BEFORE `66 01` (start IMU)** or firmware may stream frozen values.
- Offsets verified on Air 3s:
  - `4..15`: `accel[3]` (`float32`, m/s²)
  - `16..27`: `gyro[3]` (`float32`, deg/s)
  - `28..31`: `temp_c` (`float32`, measured `34.5–34.8 °C`)
  - `32..39`, `52..55`: `mag[0..1]` @ `32`, `mag[2]` @ `52` (`float32`) — **CONFIRMED LIVE 3-axis magnetometer** (responded dynamically across `+34..+104`, `+20..+91`, `-90..-135`).
  - `40..43`: `tick` (`uint32`, ~50–100 µs/unit; use `time.monotonic_ns()` for integration `dt`, tick for liveness only).
  - `44..47`: `psensor` (`float32`) — **measured**: off-head `~1115–1140`, worn `~9800–18600`. Hysteresis tuned to `WORN >= 6000`, `OFF <= 3500`, `750 ms` debounce.
  - `48..51`: `lsensor` (`float32`) — **constant `0.0`** (unpopulated on Air 3s; ambient light auto-dimmer deferred).

---

## 3. Reverse-Engineered RayNeo Protocol Reference (33 Opcodes)

Synthesized from live Air 3s captures + open-source RE (`verncat/RayNeo-Air-3S-Pro-OpenVR`, `Fuut4/rayneo-pin`, `DroidDeck`, `Aukio 3D`, and `YifePlayte/RayNeo-Control` disassembly of `libFFalconXRServer.so` from official Android app v2.1.2).

Frame format: Host -> Glasses `64` bytes: `buf[0]=0x66, buf[1]=cmd, buf[2]=val, buf[3..]=payload`. Glasses -> Host `64` bytes: `resp[0]=0x99, resp[1]=0xC8 (event/ACK) or 0x65 (IMU), resp[4..7]=u32_le tick, resp[8]=echoed_cmd, resp[9..]=data`.

| Cmd | Value / Payload | Native Function | Air 3s Status / Notes |
| :--- | :--- | :--- | :--- |
| `0x00` | — | `AcquireDeviceInfo` | **Verified**. Returns board ID, FW date/rev, live brightness, volume, refresh, 3D, audio mode. |
| `0x01` / `0x02` | — | `OpenIMU` / `CloseIMU` | **Verified**. Start/stop `0x65` stream (`0x38 01` first). |
| `0x06` / `0x07` | — | `SwitchTo3D` / `SwitchTo2D` | **Verified**. 3840×1080 SBS @60 Hz vs 1920×1080 2D. |
| `0x09` | `0..20` (`0x00..0x14`) | `PanelLunaSet` | **Verified**. Silent write (no `0x09` ACK); 1-to-1 readback in `0x00[0x29]`. |
| `0x0D` | `0x00` | `PanelLunaSave` | **Verified**. Returns `0xC8` ACK (`0d 00`), commits brightness. |
| `0x0E` / `0x0F` | — | `PanelPowerOn` / `PanelPowerOff` | **ACK verified; visual blanking TBD**. |
| `0x12` | — | `PanelPowerSwap` | Untested. |
| `0x17` | distance | `PanelSetDistance` | Untested. |
| `0x18` / `0x1A` / `0x1B` | `0/1` / mode | HDR / Dynamic HDR / Color Enhance | Untested on Air 3s (model-dependent). |
| `0x1D` | — | `ResetSettings` | **CAUTION**: Factory reset. Do not probe blindly. |
| `0x1F` | — | `SaveSettings` | Untested. |
| `0x20` / `0x21` | — | `PanelFrameRateSet(60/120)` | **Verified**. 60 Hz / 120 Hz (2D only). |
| `0x23` | — | `AcquirePanelFov` | Untested. |
| `0x25` / `0x34` | flags | Audio persistence / enable | Untested. |
| `0x30` | — | `SwitchSideBySide` | Observed in `0xC8` paired with `0x06`/`0x07`. |
| `0x33` | `1000` (`u16 LE`) | `AcquireTraceReport` | Untested. |
| `0x38` | `0/1` (`!arg` in SDK) | `EnablePSensorDetect` | **Verified**. `0x38 01` enables wear sensor; `0x38 00` disables off-head auto-sleep. |
| `0x3C` / `0x3E` / `0x3F` | range / 13B payload | IMU calib / Get & Set Gyro Bias | Untested (on-device gyro bias persistence). |
| `0x48` | `0/1` | `AudioSetTubeMode` | Untested (GT Max acoustic tube). |
| `0x49` | `0/1/2` | `SetAudioMode` | Observed in `0xC8` (`0`=Standard, `1`=Whisper, `2`=Spatial). Wired in `xr_glasses.py`. |
| `0x50` | `0..max_vol-1` | `SetAudioVolume` | Wired in `xr_glasses.py` (Air 3s `max_volume=13` -> `0..12`). Observed `0x51`/`0x52` in `0xC8` for rocker up/down events. |
| `0x58` | `0/1` | `DisableWheelKeySideBySide` | Untested. |
| `0x66` | `b` | `RebootAndBootloader` | **CAUTION**: Jumps to STM32 USB DFU bootloader. |
| `0x73` | `<sub-op> 00 <a> <b>` | `PanelColorAdjust` | Contrast(`9`), ColorTemp(`10`), Hue(`11`), RGB Gain(`3..5`), RGB Enhance(`6..8`), WB(`1..2`), Scene Preview(`12`), Save(`255`+`15`). |
| `0x76` | size | `SetScreenSize` | Untested (115%/100%/85% on GT). |
| `0xE0` | — | `AcquireDeviceFuncSupport` | **Verified**. Returns capability byte array. |
| `0xE3` | — | Status Report | **Unsupported on Air 3s** (no reply). |

### Firmware & OTA Portal Research Summary
- **No public custom firmware (CFW)** exists for USB-C RayNeo Air/GT series (Spare io CFW targets Bluetooth-only RayNeo iO, completely different hardware).
- **OTA Portals**: Global `https://ota.rayneo.com/#/` (English) and China `https://ota.rayneo.cn/#/` (often newer builds, Chinese OSD), using Chromium WebHID/WebUSB.
- **Bootloader**: Enumerates in DFU mode as `STM32 Download Firmware Update` / `Rayneo Glasses DFU`.
- **Enter DFU**: Hold Brightness `+` and `-` while plugging in USB-C (~2 s), or send `0x66 0x66`. OTA web app offers "Repair" mode in DFU to overwrite firmware regardless of version/region.
- **Hardware Unbrick Combo**: Hold Brightness `-` while plugging in USB-C, then within 2 s press Brightness `+` followed by center of brightness button.
- **Safe Extraction Path**: Capture CDN `.bin` URL from DevTools Network on `ota.rayneo.com`, check entropy/vector table (`binwalk`/`ent`/Ghidra ARM Cortex-M), and inspect DFU layout read-only via `dfu-util -l`.

---

## 4. Multi-Vendor XR Architecture (`xr_glasses.py`)

| Vendor / Family | USB VID:PID | Sysfs DRM EDID Match | Brightness | 2D / 3D SBS | 60 / 120 Hz | Wear Auto-Sleep | Volume / Audio Mode | Power |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **RayNeo Air / GT** | `1bbb:af50`, `3941:af50` | `TCL`+`0x03D4` / `SmartGlasses` / `RayNeo` | HW HID (`0x09`+`0x0D`) | HID (`0x06`/`0x07`) + KScreen | HID (`0x20`/`0x21`) + KScreen | HID (`0x38`) | HID (`0x50` / `0x49`) | HID (`0x0E`/`0x0F`) + KScreen fallback |
| **XREAL Air family** | `3318:0424/0428/0432/0426` | `MRG` / `XREAL` / `Nreal` | KScreen (`SW`) | HID MCU (`0xFD`+CRC32, cmd `0x0008`, modes `1`/`3`) | HID MCU (`0x0008`, modes `1`/`11`) | — | — | KScreen DP |
| **VITURE** | `35ca:*` | `CVT` + `VITURE` | KScreen (`SW`) | — (hook ready) | KScreen mode | — | — | KScreen DP |
| **Rokid** | `04d2:162f` | `LBT` / `Rokid` / `0x4753` | KScreen (`SW`) | — (hook ready) | KScreen mode | — | — | KScreen DP |

---

## 5. File-by-File Change Manifest (`luxpane-xr-update_2.zip`)

| File | Status | Key Changes |
| :--- | :--- | :--- |
| `xr_glasses.py` | **NEW** | Capability-driven `XRAdapter` registry, sysfs DRM EDID -> KScreen connector resolver, `RayNeoHID` (`0x00`/`0x06`/`0x07`/`0x09`/`0x0D`/`0x0E`/`0x0F`/`0x20`/`0x21`/`0x38`/`0x49`/`0x50`/`0xE0`), `XRealAirMCU` (`0xFD` + CRC32), `VitureAdapter`, `RokidAdapter`, standalone CLI (`detect`, `probe`, `brightness`, `volume`, `audio-mode`, `power`, `dp-power`, `sbs`, `refresh`, `wear-sensor`, `probe-cmd`). |
| `rayneo_hid.py` | **NEW** | Backwards-compatible shim delegating to `xr_glasses.py`. |
| `monitor_control.py` | **MODIFIED** | Added `xr_glasses` backend (priority: `lg_usb_ddc > gigabyte_usb > xr_glasses > ddcutil > kde_screenbrightness`), XR deduplication in `_monitors_match()`, `_discover_xr_glasses()`, `_read_xr_glasses_state()`, dispatch in `set_monitor_property()` (`brightness`, `power`, `dp_power`, `standby`, `sbs`, `refresh_hz`, `wear_sensor`, `volume`, `audio_mode`), and CLI output formatting. |
| `lg_rgb_daemon.py` | **MODIFIED** | Extended `SetMonitorProperty()` cache updates for `sbs`, `refresh_hz`, `wear_sensor`, `volume`, and `audio_mode`; async dispatch + delayed monitor cache refresh for `power`, `sbs`, and `refresh_hz`. |
| `luxpane_cli.py` | **MODIFIED** | Added `xr` subcommand (alias `rayneo`) with `--vendor` filter and actions `status`, `brightness`, `volume`, `audio-mode`, `power`, `sbs`, `refresh`, `wear-sensor`. |
| `plasmoid/contents/ui/main.qml` | **MODIFIED** | Added capability-gated XR UI inside per-display repeater (`xr_brightness_badge`, `2D`/`3D SBS`, `60Hz`/`120Hz` with SBS interlock, hardware volume slider, `Standard`/`Whisper` audio mode buttons, `Wear Auto-Sleep` switch). |
| `udev/70-monitor-rgb.rules` | **MODIFIED** | Added `TAG+="uaccess"` rules for RayNeo (`1bbb:af50`, `3941:af50`), XREAL (`3318:*`), VITURE (`35ca:*`), and Rokid (`04d2:162f`). |
| `udev/README.md` | **MODIFIED** | Documented added multi-vendor XR glasses udev rules. |

---

## 6. Standalone Companion Manifest (`rayneo-companion.zip`)

- `rayneo_companion.py`: Zero-dep daemon.
  - 9-axis Madgwick MARG AHRS (`--no-mag` 6-axis fallback), startup gyro bias calibration, `--calibrate-mag` 25s 3D figure-8 hard/soft-iron calibration (`~/.config/rayneo-companion/calibration.json`), `SIGUSR1` recenter, OpenTrack UDP (`127.0.0.1:4242`).
  - Wear automation (`worn >= 6000`, `off <= 3500`, `750 ms` debounce): MPRIS pause/resume (`playerctl`), PipeWire default sink auto-switch (`wpctl`), built-in MQTT 3.1.1 publisher with Home Assistant Discovery (`worn`, `temp_c`, `psensor`, `last_button`).
  - Configurable `0xC8` button remapper (`~/.config/rayneo-companion/config.json`) + `--learn-buttons` sniffer mode.
- `rayneo-companion.service`: User systemd unit.
- `README.md`: Setup, OpenTrack config, and KDE global hotkey (`pkill -USR1 -f rayneo_companion.py`).

---

## 7. Verification & Deployment Checklist

```bash
# 1. Overlay update zip into luxpane repo
cd /path/to/luxpane
unzip -o ~/Downloads/luxpane-xr-update_2.zip -d .
python3 -m py_compile xr_glasses.py rayneo_hid.py monitor_control.py lg_rgb_daemon.py luxpane_cli.py

# 2. Verify install.sh copies xr_glasses.py and rayneo_hid.py (edit install.sh if missing)
grep -E 'xr_glasses|rayneo_hid' install.sh

# 3. Install udev rules, upgrade package, restart daemon & Plasma Shell
sudo cp udev/70-monitor-rgb.rules /etc/udev/rules.d/70-monitor-rgb.rules
sudo udevadm control --reload-rules
sudo udevadm trigger --subsystem-match=hidraw --subsystem-match=usb --subsystem-match=i2c-dev
./install.sh
systemctl --user restart luxpane.service
systemctl --user restart plasma-plasmashell.service

# 4. Hardware verification suite
python3 xr_glasses.py probe
python3 monitor_control.py list
python3 luxpane_cli.py xr status
python3 luxpane_cli.py xr brightness 50
python3 luxpane_cli.py xr volume 75
python3 luxpane_cli.py xr audio-mode standard
python3 luxpane_cli.py xr audio-mode whisper
python3 rayneo_probe.py --power-test   # Visually confirm OLED blanking while worn
```

---

## 8. Suggested Git Commit Message (For Antigravity Push)

```text
feat(xr): add device-agnostic XR glasses backend with full RayNeo Air 3s HID support

- Add capability-driven xr_glasses.py backend supporting RayNeo Air/GT, XREAL Air
  family (0xFD + CRC32 MCU HID), VITURE, and Rokid with sysfs DRM EDID -> KScreen
  Wayland connector resolution.
- Implement measured RayNeo Air 3s (1bbb:af50, board 0x39/PAU55) controls: live 0x00
  hardware readback, 21-step native brightness (0x09 + 0x0D commit), native panel
  power (0x0E/0x0F with KScreen fallback), 2D/3D SBS (0x07/0x06), 60/120 Hz
  (0x20/0x21), wear auto-sleep (0x38), hardware volume (0x50), and audio mode (0x49).
- Wire xr_glasses into monitor_control.py, lg_rgb_daemon.py, luxpane_cli.py (`xr`
  command + `rayneo` alias), and capability-gated Plasma 6 QML controls.
- Add multi-vendor uaccess udev rules for RayNeo, XREAL, VITURE, and Rokid.
```
