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

## Notes

- Keep the `70-` numeric prefix. On systemd distributions (Fedora, Arch, Ubuntu, Debian, openSUSE), `TAG+="uaccess"` rules must sort lexicographically before `/usr/lib/udev/rules.d/73-seat-late.rules`.
- RayNeo Air 3s / 3s Pro / 4 Pro XR glasses (`1bbb:af50`) are included for rootless `/dev/hidraw*` hardware brightness, 3D SBS, 120 Hz, and wear-sensor control.
- For non-Keychron QMK keyboards, find your keyboard's Vendor ID via `lsusb` and add a matching `KERNEL=="hidraw*", ATTRS{idVendor}=="<vid>", MODE="0660", TAG+="uaccess"` line (or install the upstream `qmk-udev-rules` package).
- For `ddcutil`, ensure the `i2c-dev` kernel module is loaded (`sudo modprobe i2c-dev`).
