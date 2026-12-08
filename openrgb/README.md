# OpenRGB Controller for LG UltraGear Monitors

`LGUltraGearMonitorController.cpp` is a self-contained C++ `RGBController` and `hidapi` detector implementation for LG UltraGear rear Hexagon / Sphere RGB lighting.

## Supported Hardware

- **VID `0x043E`, PID `0x9A8A` (Usage Page `0xFF01`, Usage `0x0001`):** LG UltraGear 27GS95QE-B, 27GR95QE-B, 27GN950, 38GN950, and compatible models exposing `LG Monitor Controls`.
- **VID `0x043E`, PID `0x9A57`:** LG UltraGear 38GL950G.

## Protocol Details

- 64-byte unnumbered HID Output reports (65 bytes passed to `hid_write` with leading `0x00` Report ID).
- Framing: `53 43` (`SC`) + opcode (`0xCF` power, `0xCA` select slot, `0xCD` set slot RGB) + length/args + 8-bit CRC (poly `0x101`) + `45 44` (`ED`), zero-padded.
- Exposes `Direct` mode (backed by Static Slot 1 with redundant-write suppression for OpenRGB Effects Plugin streaming), `Static Slot 1..4` modes, and `Off` mode.

## Integrating into an OpenRGB Build

1. Copy `LGUltraGearMonitorController.cpp` into `Controllers/LGUltraGearController/` inside an OpenRGB source checkout.
2. Add the `.cpp` file to OpenRGB's `CMakeLists.txt` (or `OpenRGB.pro` on qmake branches) alongside other HID controllers.
3. Build OpenRGB as usual (`cmake -B build && cmake --build build -j`).
4. On Linux, install `../udev/70-monitor-rgb.rules` so OpenRGB can open `/dev/hidraw*` without root privileges.
