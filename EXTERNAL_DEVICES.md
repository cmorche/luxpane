# LuxPane External Device Setup Guide

Everything in LuxPane runs **100% locally on your device** (no cloud servers or accounts required). Every external accessory added below appears directly in the LuxPane widget with independent **Power**, **Sync with Display**, **Manual Color (Hue)**, **Independent Fade**, and **Brightness** controls.

Open the **Settings GUI** anytime via:
- **Linux:** Click **Settings (HA / Schedule / TV / LAN)** in the widget, or run `luxpane-settings`
- **Windows:** Right-click the LuxPane tray icon -> **Settings...** (or click **Settings** in the flyout)

---

## 1. Home Assistant (Simplified 1-Click Light Picker)

### Option A: REST API (Recommended -- Easiest)
1. In Home Assistant, click your **Profile** (bottom-left) -> **Security** tab -> scroll to **Long-Lived Access Tokens** -> **Create Token** (name it `LuxPane`) and copy it.
2. In **LuxPane Settings**:
   - Click **Scan Localhost & LAN** (or type your Home Assistant URL directly, e.g., `http://homeassistant.local:8123` or `192.168.1.10`).
   - Select Type: **Home Assistant REST**.
   - Paste your **Long-Lived Access Token** into **Token / Password**.
   - Click **Fetch HA Lights** -- LuxPane queries `/api/states` and populates the **HA Quick Picker** dropdown with every `light.*` entity in your Home Assistant instance (friendly name + entity ID).
   - Pick your lamp, strip, or light group from the dropdown, click **Add Accessory**, then **Save & Apply Settings**.

### Option B: Home Assistant / ESPHome / Zigbee2MQTT (MQTT -- Outbound)
LuxPane includes a zero-dependency persistent MQTT 3.1.1 keep-alive client (no `paho-mqtt` needed):
1. Select Type: **Home Assistant / ESPHome MQTT**.
2. Enter your MQTT broker IP (e.g. `192.168.1.10`), port `1883`, optional username/password, and the light's JSON command topic (e.g., `zigbee2mqtt/DeskLamp/set` or `homeassistant/light/desk_bias/set`).
3. LuxPane publishes standard Home Assistant MQTT JSON schema payloads:
   ```json
   {"state": "ON", "brightness": 204, "color": {"r": 0, "g": 217, "b": 255}}
   ```

### Option C: Bi-Directional Home Assistant MQTT Discovery (Expose PC as a Native HA Device)
In **LuxPane Settings -> Home Assistant Two-Way MQTT Discovery**, enable the bridge and enter your MQTT broker IP (plus optional credentials and Node ID). LuxPane publishes retained Home Assistant MQTT Discovery configs (`homeassistant/.../config`) with LWT availability (`luxpane/<node>/availability`) so your PC appears natively in **Settings -> Devices & Services -> MQTT** with:
- **Desk RGB (`light`):** On/off, RGB color, brightness, and effects (`Solid`, `Spectrum Fade`, `Ambient Mode`).
- **Keyboard RGB (`light`):** On/off, RGB color, and brightness.
- **Active Scene (`select`):** Trigger `day`, `night`, `dark`, `focus`, or custom scenes from HA automations or Zigbee buttons.
- **All Displays & Per-Monitor Brightness (`number`, `0..100%`):** Dim or brighten every connected monitor from Home Assistant.

---

## 2. Philips Hue Bridge & Zones (CLIP v2)

1. In **LuxPane Settings**, click **Scan Localhost & LAN** (or enter your Hue Bridge IP under **Philips Hue Bridge & Zone Control**).
2. Walk over and press the **physical round link button** on top of your Hue Bridge.
3. Within 30 seconds, click **Pair Bridge**. LuxPane saves the `hue-application-key` locally (`~/.config/luxpane/hue_keys.json` on Linux, `%APPDATA%\LuxPane\hue_keys.json` on Windows).
4. Click **Load Zones / Rooms**, pick any **Zone** or **Room** from the dropdown, click **Add Hue Zone**, then **Save & Apply Settings**.
   - LuxPane converts sRGB to Wide RGB D65 CIE 1931 `(x, y)` coordinates and controls the entire Zone in a single `PUT /clip/v2/resource/grouped_light/<rid>` call.

---

## 3. Vobot Mini Dock (ESP32-S3, Two-Way LVGL Screen & 14-LED Strip)

See [vobot_mini_dock/README.md](vobot_mini_dock/README.md) for full details. Quick summary:
1. On the dock: **Settings -> Miscellaneous -> Experimental Features -> Developer Mode = ON**, then **hard power-cycle** (unplug power until screen is completely black, wait 2 s, plug back in).
2. Connect the dock's **COMPUTER** USB-C port directly to your PC (avoid chaining behind both a Thunderbolt dock and a monitor hub during upload).
3. Upload the two-way LVGL + UDP companion app in ~5 seconds via MicroPython Raw REPL (no Thonny needed):
   ```bash
   python3 vobot_mini_dock/install_to_vobot.py /dev/ttyACM1
   ```
4. Re-connect the dock anywhere you like, open **LuxPane Settings**, select **Vobot Mini Dock (UDP :19520)**, enter its Wi-Fi IP (e.g. `192.168.68.60`), and click **Add Accessory -> Save & Apply**.
5. Opening **LuxPaneRGB** on the dock's screen displays your live Scene, RGB swatch, and PC Display Brightness bar. **Rotate the physical knob** to adjust PC display brightness (`+/- 5%`) and **click the knob** to cycle LuxPane Scenes (sent back over UDP `:19521`).

---

## 4. WLED (ESP8266 / ESP32 LED Strips)

1. Connect your WLED controller to your LAN.
2. In **LuxPane Settings**, click **Scan Localhost & LAN** (auto-discovers `_wled._tcp` via mDNS) -> **Add Selected Device**, OR manually choose Type **WLED**, enter the WLED IP (e.g. `192.168.1.50`), click **Add Accessory -> Save & Apply**.
3. LuxPane sends non-blocking JSON updates (`POST http://<ip>/json/state`) with rate limiting so Wi-Fi latency never stalls desktop sliders.

---

## 5. HyperHDR / Hyperion.NG / HyperK

1. Ensure the JSON-RPC server is enabled (default port `8090` on localhost or LAN).
2. In **LuxPane Settings**, click **Scan Localhost & LAN** -- LuxPane automatically probes `127.0.0.1:8090` / `8092` and scans mDNS (`_hyperhdr-json._tcp`, `_hyperiond-json._tcp`, `_hyperk._tcp`).
3. Select the discovered instance -> **Add Selected Device -> Save & Apply**.
   - Turning the accessory **ON** sets a solid color at priority `50` (`origin: "LuxPane"`).
   - Turning it **OFF** sends `{"command": "clear", "priority": 50}`, cleanly handing LED control back to HyperHDR/Hyperion screen capture!

---

## 6. Smart TVs Used as Monitors (LG webOS SSAP & Samsung Tizen)

### LG webOS TV (C1 / C2 / C3 / C4 / G-series / QNED)
1. On the TV: **Settings -> General -> External Devices -> TV Control Settings** (or **Network -> LG Connect Apps**) -> enable **LG Connect Apps / Network IP Control**.
2. In **LuxPane Settings**, click **Scan Localhost & LAN** (SSDP discovery) or enter the TV's LAN IP under **Smart TVs**.
3. Click **Pair TV (Accept on Screen)** and click **Yes / Accept** on the TV prompt with your remote. LuxPane saves the `client-key` locally so you never need to pair again.
4. Click **Save & Apply** -- your LG TV now appears as an active display brightness slider (`oledLight` + `backlight`) with a **Power On/Off toggle icon** (`turnOnScreen`/`turnOffScreen`, keeping HDMI HPD alive) right alongside your desktop monitors!
5. **LG Service Menu & Power Sync:**
   - Click **Open LG Service Menu** in **LuxPane Settings -> Smart TVs** to launch the LG InStart Service Menu over SSAP (`com.webos.app.factorywin`, default TV PIN `0413`) without an IR service remote.
   - Enable **Auto Wake (WoL + SSAP) & Sleep paired Smart TVs** under **OLED Care** to automatically learn your TV's MAC address from ARP and wake/sleep it in sync with PC suspend and screen lock.

### Samsung Smart TV (Tizen)
1. Enter your TV's LAN IP (or discover via **Scan Localhost & LAN**), select **Samsung Smart TV (Tizen WebSocket)**, and click **Pair TV** -> accept the prompt on screen.
2. Optional: for direct numeric brightness control on models that restrict local picture commands, you can add `smartthings_token` and `device_id` to `~/.config/luxpane/tvs.json`.

---

## 7. QMK / VIA / Vial Keyboards & Internal Laptop Backlight

- **External QMK Keyboards:** Plug in any VIA v11/v12, VialRGB, or QMK SignalRGB keyboard (e.g., Keychron K/Q/V Pro). On Linux, install `udev/70-monitor-rgb.rules` for non-root `/dev/hidraw*` access and sleep/resume recovery (`ATTR{power/persist}="0"`).
- **Internal Laptop Keyboard:** In **LuxPane Settings** (or the Plasma 6 widget Target dropdown), choose **External QMK**, **Internal Laptop Keyboard (Lid Open Only)**, or **Both**. Internal backlight changes are strictly skipped whenever the laptop lid is closed.

---

## 8. PC Hardware & Peripherals RGB (RAM, GPU, Fans, Mice, Microphones)

LuxPane includes a zero-dependency **OpenRGB TCP SDK v3** client (`openrgb_sdk.py`) that syncs internal PC hardware and USB peripherals on both Linux and Windows:
1. Install [OpenRGB](https://openrgb.org/) and start its **SDK Server** (GUI -> **SDK Server** tab -> **Start Server**, or run `openrgb --startminimized --server`, default port `6742`).
2. Open **LuxPane Settings -> PC Hardware & Peripherals RGB (RAM, GPU, Fans, Mice, Microphones)**.
3. Click **Scan OpenRGB Devices** to verify detected RAM sticks, GPUs, motherboard/case/cooler ARGB fans, mice/mousemats, microphones, headsets, and speakers.
4. Check **Enable PC Hardware & Peripherals RGB Sync**, choose which hardware categories you want LuxPane to control, adjust the independent brightness scale, and click **Save & Apply Settings**. All enabled categories automatically follow Display RGB, Scenes, Spectrum Fade, Ambient Mode, Lock Auto-Off, and OLED Idle!

---

## 9. XR / AR Smart Glasses (RayNeo, XREAL, VITURE, Rokid)

LuxPane includes a device-agnostic, capability-driven XR glasses backend (`xr_glasses.py` + backwards-compatible `rayneo_hid.py` shim) that automatically exposes only the controls supported by the connected headset inside the per-display widget section and `luxpane-cli xr`.

### Capability Matrix

| Vendor / Family | USB VID:PID | Sysfs DRM EDID Match | Brightness | 2D / 3D SBS | 60 / 120 Hz | Wear Auto-Sleep | Volume / Audio Mode | Power |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **RayNeo Air / GT** (`Air 2/2s/3/3s/3s Pro/4 Pro`, `GT / GT Max`) | `1bbb:af50`, `3941:af50` | `TCL`+`0x03D4` / `SmartGlasses` / `RayNeo` | **HW** HID (`0x09` + `0x0D` commit, 21 steps) | HID (`0x07`/`0x06`) + KScreen | HID (`0x20`/`0x21`) + KScreen | HID (`0x38`) | HID (`0x50` / `0x49` Standard/Whisper) | HID (`0x0E`/`0x0F`) + KScreen fallback |
| **XREAL Air family** (`Air`, `Air 2`, `Air 2 Pro`, `Air 2 Ultra`) | `3318:0424`, `3318:0428`, `3318:0432`, `3318:0426` | `MRG` / `XREAL` / `Nreal` | **SW** KScreen | HID MCU (`0xFD` + CRC32, cmd `0x0008`) | HID MCU (`0x0008`, 60/120 Hz) | -- | -- | KScreen DP |
| **VITURE** (`One`, `Pro`, `Luma`, `Beast`) | `35ca:*` | `CVT` + `VITURE` | **SW** KScreen | -- | KScreen mode | -- | -- | KScreen DP |
| **Rokid** (`Air`, `Max`, `Max 2`) | `04d2:162f` | `LBT` / `Rokid` / `0x4753` | **SW** KScreen | -- | KScreen mode | -- | -- | KScreen DP |

### Sysfs DRM EDID -> KScreen Wayland Connector Matching

Many XR glasses do not expose VESA DDC/CI over DisplayPort AUX, and `kscreen-doctor -j` on KDE Plasma 6 may omit decoded EDID manufacturer/model strings. LuxPane reads raw EDID bytes directly from `/sys/class/drm/card*-*/edid` for every connected DRM output, matches the headset's PNP ID, product code, or ASCII descriptor string to its exact DRM connector (e.g., `DP-3`), and pairs it with `kscreen-doctor` (automatically resolving `WAYLAND_DISPLAY` inside `luxpane.service`).

### Linux udev Rules & CLI Usage

1. Install the multi-vendor `uaccess` rules (`1bbb:af50`, `3941:af50`, `3318:*`, `35ca:*`, `04d2:162f`):
   ```bash
   sudo cp udev/70-monitor-rgb.rules /etc/udev/rules.d/70-monitor-rgb.rules
   sudo udevadm control --reload-rules
   sudo udevadm trigger --subsystem-match=hidraw --subsystem-match=usb --subsystem-match=i2c-dev
   ```
2. Control connected XR glasses via the Plasma 6 widget or CLI:
   ```bash
   luxpane-cli xr status
   luxpane-cli xr brightness 50
   luxpane-cli xr volume 75
   luxpane-cli xr audio-mode whisper      # or standard
   luxpane-cli xr sbs on                  # 3D SBS (3840x1080 @ 60 Hz) or off (2D)
   luxpane-cli xr refresh 120             # 60 or 120 Hz (2D mode)
   luxpane-cli xr wear-sensor off         # toggle proximity auto-sleep
   luxpane-cli xr power off               # panel standby / wake
   ```

### XR face-removal automation (RayNeo proximity sensor)

Configure under Settings -> Automation -> XR Glasses Face-Removal Automation (stored in `~/.config/luxpane/state.json` under `xr_wear`).

| Option | Default | Behavior |
|---|---|---|
| `pause_fullscreen_media` / `pause_delay_s` | on / 0 s | Pause MPRIS media only when its window is fullscreen on the glasses' output, after the delay. |
| `resume_media_on_wear` / `resume_delay_s` | on / 3 s | Resume only the players LuxPane paused, after the glasses stay on for the delay. |
| `restore_previous_audio` | on | If the glasses are the default audio sink, switch back to the previous sink. |
| `power_off_when_removed` / `power_off_delay_min` | on / 5 min | Power the glasses off after being off-head this long. |
| `power_on_when_worn` | on | Power back on when worn again (only if LuxPane powered them off). |

The glasses' audio sink is detected from the HDMI/DP ELD monitor name, because the PCM number changes with the GPU port. LuxPane keeps the sink labeled "RayNeo Air 3s" in `~/.config/wireplumber/wireplumber.conf.d/51-rayneo-audio.conf`.
