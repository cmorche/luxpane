# SignalRGB Plugin for LG UltraGear Monitors

`LG_27GS95QE.js` is a custom SignalRGB HID plugin for controlling the rear Hexagon / Sphere RGB lighting on LG UltraGear monitors (`0x043E:0x9A8A`, Interface 1, Usage Page `0xFF01`).

## Installation (Windows)

1. Copy `LG_27GS95QE.js` into your SignalRGB user plugins folder:
   ```text
   %USERPROFILE%\Documents\WhirlwindFX\Plugins\LG_27GS95QE.js
   ```
2. Completely quit and relaunch SignalRGB.
3. Position the **LG UltraGear Monitor Rear RGB** device on your SignalRGB canvas, or switch its **Lighting Mode** parameter to **Forced** for a fixed color.

## Implementation Notes

- Uses `Validate(endpoint)` to bind strictly to `endpoint.interface === 1 && endpoint.usage_page === 0xFF01`, leaving Interface 0 (`0xFF00` HID-I2C DDC/CI) untouched so LG OnScreen Control or DDC utilities do not conflict.
- Precomputes a 256-entry CRC-8 lookup table (polynomial `0x101`) and suppresses duplicate `(R, G, B)` USB writes across frames to keep USB bus utilization minimal.
- Powers the rear LEDs off cleanly when Windows enters system suspend (`Shutdown(true)`), or applies the user-configured Shutdown Color when SignalRGB exits normally.
