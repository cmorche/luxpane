# Udev Rules Setup

Linux restricts `/dev/hidraw*`, `/dev/bus/usb/*`, and `/dev/i2c-*` nodes to `root` by default. Installing `70-monitor-rgb.rules` grants the active desktop user non-root read/write access via systemd's `uaccess` ACL mechanism.

## Installation

```bash
sudo cp udev/70-monitor-rgb.rules /etc/udev/rules.d/70-monitor-rgb.rules
sudo udevadm control --reload-rules
sudo udevadm trigger --subsystem-match=hidraw --subsystem-match=usb --subsystem-match=i2c-dev
```

Verify ACL permissions with `getfacl`:

```bash
getfacl /dev/hidraw*
```

## Covered Devices

- **Monitors & DDC/CI:**
  - LG UltraGear / UltraFine USB RGB & HID-I2C (`043e:9a8a`, `9a57`, `9a39`, `9a40`)
  - Gigabyte M-series USB Billboard OSD/KVM (`2109:8883`, `8884`)
  - Standard I2C DDC/CI display buses (`/dev/i2c-*`; ensure `sudo modprobe i2c-dev` is loaded)
- **XR Smart Glasses:**
  - RayNeo Air / GT (`1bbb:af50`, `3941:af50`), XREAL Air family (`3318:*`), VITURE (`35ca:*`), and Rokid Air / Max (`04d2:162f`)
- **QMK / VIA / Vial Keyboards:**
  - **Framework Laptop 16** input modules (`32ac`: RGB Keyboard `0012`, RGB Macropad `0013`, Numpad `0014`, White Keyboard `0018`)
  - **Keychron** (`3434`, includes `power/persist=0` so USB re-enumerates cleanly after `s2idle` suspend)
  - **Other QMK/VIA/Vial brands:** Glorious (`320f`, `258a`), NuPhy (`19f5`), Wooting (`31e3`), ZSA (`3297`), System76 (`3384`), Drop (`359b`), Akko/MonsGeek (`3151`), Epomaker (`36b0`), QMK Community (`feed`), CannonKeys (`cb10`), and Kinesis (`29ea`)
- **RGB Gaming Keyboards (OpenRGB SDK / HID sync):**
  - Razer (`1532`), Corsair (`1b1c`), Logitech (`046d`), SteelSeries (`1038`), ASUS ROG (`0b05`), HyperX (`0951`), and Ducky (`04d9`, `3233`)
- **Vobot Mini Dock (ESP32-S3):**
  - `303a:1001` (`ID_MM_DEVICE_IGNORE=1` prevents ModemManager from probing the MicroPython serial port)

## Notes

- Keep the `70-` numeric prefix. On systemd distributions (Fedora, Arch, Ubuntu, Debian, openSUSE), `TAG+="uaccess"` rules must sort lexicographically before `/usr/lib/udev/rules.d/73-seat-late.rules`.
- For unlisted keyboards or USB devices, find your Vendor ID via `lsusb` and add a matching `KERNEL=="hidraw*", ATTRS{idVendor}=="<vid>", MODE="0660", TAG+="uaccess"` line (or install the upstream `qmk-udev-rules` package).
- For `ddcutil`, ensure the `i2c-dev` kernel module is loaded (`sudo modprobe i2c-dev`).
