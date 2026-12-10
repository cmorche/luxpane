# Arch Linux / Hyprland / Sway / Niri (Waybar Integration)

Native setup for Wayland tiling compositors commonly used on Arch Linux (**Hyprland**, **Sway**, **Niri**, **River**) paired with **Waybar**.

## Arch Linux Dependencies

```bash
sudo pacman -S python python-dbus python-gobject python-pyqt6 ddcutil
sudo modprobe i2c-dev
```

## Installation

1. Install the udev rules and D-Bus daemon + generated Waybar config snippet:
   ```bash
   sudo cp udev/70-monitor-rgb.rules /etc/udev/rules.d/70-monitor-rgb.rules
   sudo udevadm control --reload-rules && sudo udevadm trigger
   ./install.sh --waybar
   ```
2. Merge `~/.config/luxpane/waybar-config.jsonc` into `~/.config/waybar/config.jsonc` and add `"custom/lg-rgb"` to `modules-right`.
3. Optional: append `waybar/waybar-style.snippet.css` to `~/.config/waybar/style.css`.
4. Add the floating popover window rules from `waybar/compositor-rules.snippet.conf` to `~/.config/hypr/hyprland.conf` (or `~/.config/sway/config`).

## Bar Interactions

- **Left-click:** Toggles the frameless dark PyQt6 single-pane control popover (`desktop_ui/rgb_control_ui.py --toggle`). Pressing `Escape`, clicking outside, or left-clicking the module again closes it cleanly.
- **Middle-click:** Toggles Hexagon RGB (and synced QMK keyboard) power on/off.
- **Right-click:** Toggles Spectrum Fade mode on/off.
- **Scroll wheel / trackpad two-finger scroll up / down:** Adjusts all active display brightnesses proportionally with native OSD (`smooth-scrolling-threshold: 1.0`).
