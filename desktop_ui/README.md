# Universal PyQt6 Control Popover & System Tray Applet

`rgb_control_ui.py` provides the LuxPane single-pane desktop UI (Scene Presets, Display RGB, Ambient Mode, independent QMK keyboard, dynamic WLED / Home Assistant accessories, per-display brightness sliders, and Lock Auto-Off) for environments outside KDE Plasma and GNOME:

1. **Floating Popover Mode (`--toggle`):**
   - Ideal for **Waybar** (Hyprland, Sway, Niri, River), **Polybar**, **rofi/wofi** scripts, or WM keybindings.
   - Uses a per-user Unix domain socket (`$XDG_RUNTIME_DIR/luxpane-ui-<uid>.sock`) so invoking `--toggle` a second time closes the active popover immediately.
2. **System Tray Mode (`--tray`):**
   - Ideal for **XFCE**, **Cinnamon**, **MATE**, **COSMIC**, **Budgie**, **LXQt**, **i3**, and Waybar's `tray` module.
   - Renders a live dynamic StatusNotifier / XEmbed tray icon colored to match the active RGB state.
   - Left-click toggles the single-pane control window (with per-monitor brightness sliders and **Power On/Off toggle icons**); middle-click toggles RGB power; mouse wheel / trackpad scroll adjusts all display brightnesses with OSD; right-click opens a quick action menu.
3. **Settings GUI (`luxpane_config_ui.py` / `luxpane-settings`):**
   - Dedicated configuration window for Keyboard Target (External / Internal Lid-Aware / Both), Solar & Custom Brightness Schedules, LAN Auto-Discovery, 1-click **Fetch HA Lights** picker, Philips Hue Bridge & Zones, Vobot Mini Dock, Smart TV pairing & **Open LG Service Menu**, Per-App/Fullscreen/HDR Auto-Profiles, OLED Idle Dimmer & TV Wake/Sleep Sync, and Home Assistant Two-Way MQTT Discovery.

## Running or Auto-Starting Tray Mode

```bash
# Run manually:
python3 desktop_ui/rgb_control_ui.py --tray

# Or enable as a user systemd service:
./install.sh --tray
```
