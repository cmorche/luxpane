#!/usr/bin/env python3
"""
USB HID RGB lighting controller for LG UltraGear monitors (VID 0x043E, PID 0x9A8A / 0x9A57).

Protocol summary:
- Targets the vendor-defined HID interface on Usage Page 0xFF01 (64-byte unnumbered reports).
- Output frames begin with ASCII 'SC' (0x53 0x43), followed by a command opcode (0xCA, 0xCD, 0xCF),
  length/register bytes, payload bytes, an 8-bit CRC (polynomial 0x101), and ASCII 'ED' (0x45 0x44),
  zero-padded to 64 bytes.
- Linux hidraw requires prepending a single 0x00 Report ID byte for unnumbered reports (65 bytes written).
- The monitor replies with a 64-byte ACK frame starting with ASCII 'R' (0x52) and the mirrored opcode.

Hardware compatibility notes (verified on LG 27GS95QE-B):
- Power On/Off (0xCF) and Static Color Slots 1-4 (0xCD set color, 0xCA select slot) are fully functional.
- Older Sphere Lighting 2.0 opcodes from scroll-wheel models (27GN950/38GN950) such as hardware brightness
  steps 1-12, dynamic/peaceful hardware cycling, and 48-LED video_sync are ACKed by 27GS95QE-B firmware
  but do not alter the rear Hexagon LEDs. Software brightness scaling and host-driven spectrum fading
  provide equivalent functionality across all models.

Zero external dependencies: uses only the Python standard library and Linux /dev/hidraw*.
"""

from __future__ import annotations

import argparse
import colorsys
import glob
import math
import os
import select
import sys
import time

LG_VID = "043E"
LG_LIGHTING_PIDS = ("9A8A", "9A57")
TARGET_USAGE_PAGE_PREFIX = bytes([0x06, 0x01, 0xFF])  # Usage Page (Vendor Defined 0xFF01)

# Default logarithmic saturation factor so mid-range slider values produce distinct pastels
# rather than washing out to white on high-intensity RGB LEDs.
SAT_LOG_K = 20.0

# Pre-encoded command bodies (between header '5343c' and footer '4544', including CRC-8).
CONTROL_COMMANDS: dict[str, str] = {
    "on": "f02020100de",
    "off": "f02020200dd",
    "color1": "a02020301d8",
    "color2": "a02020302db",
    "color3": "a02020303da",
    "color4": "a02020304dd",
    # Legacy Sphere Lighting 2.0 modes (27GN950/38GN950 only; ignored on 27GS95QE-B):
    "peaceful": "a02020305dc",
    "dynamic": "a02020306df",
    "video_sync": "a02020308d1",
}

# Legacy hardware brightness levels 1..12 (27GN950/38GN950 only; ignored on 27GS95QE-B).
BRIGHTNESS_COMMANDS: dict[int, str] = {
    1: "f02020101df",
    2: "f02020102dc",
    3: "f02020103dd",
    4: "f02020104da",
    5: "f02020105db",
    6: "f02020106d8",
    7: "f02020107d9",
    8: "f02020108d6",
    9: "f02020109d7",
    10: "f0202010ad4",
    11: "f0202010bd5",
    12: "f0202010cd2",
}


def _build_crc8_table() -> tuple[int, ...]:
    """Precompute 256-entry lookup table for CRC-8 with polynomial 0x01 (0x101)."""
    table = []
    for byte in range(256):
        crc = byte
        for _ in range(8):
            crc <<= 1
            if crc & 0x100:
                crc ^= 0x101
        table.append(crc & 0xFF)
    return tuple(table)


CRC8_TABLE = _build_crc8_table()


def calc_crc_bytes(data: bytes) -> int:
    """Compute 8-bit CRC over raw bytes using the precomputed lookup table."""
    crc = 0
    for b in data:
        crc = CRC8_TABLE[crc ^ b]
    return crc


def calc_crc(hex_data: str) -> str:
    """Compute 2-character lowercase hex CRC-8 over a hex string."""
    return f"{calc_crc_bytes(bytes.fromhex(hex_data)):02x}"


def log_saturation(s: float, k: float = SAT_LOG_K) -> float:
    """Map a linear 0.0..1.0 saturation input onto a logarithmic perceptual curve."""
    clamped = max(0.0, min(1.0, float(s)))
    if k <= 0.0:
        return clamped
    return math.log1p(k * clamped) / math.log1p(k)


def build_packet(cmd_hex: str) -> bytes:
    """Wrap a command payload (including CRC) with 'SCc' header, 'ED' footer, and 64-byte padding."""
    header = "5343c"
    footer = "4544"
    pad_len = 128 - len(header) - len(cmd_hex) - len(footer)
    if pad_len < 0:
        raise ValueError(f"Command payload exceeds 64-byte HID report size: {cmd_hex}")
    return bytes.fromhex(header + cmd_hex + footer + ("0" * pad_len))


def build_set_color_packet(slot: int, r: int, g: int, b: int) -> bytes:
    """Build a 64-byte static color update packet directly from integer RGB components."""
    if slot not in (1, 2, 3, 4):
        raise ValueError("Static color slot must be between 1 and 4")
    payload = bytes([0x53, 0x43, 0xCD, 0x02, 0x04, slot, r & 0xFF, g & 0xFF, b & 0xFF])
    crc = calc_crc_bytes(payload)
    pkt = bytearray(64)
    pkt[0 : len(payload)] = payload
    pkt[len(payload)] = crc
    pkt[len(payload) + 1] = 0x45  # 'E'
    pkt[len(payload) + 2] = 0x44  # 'D'
    return bytes(pkt)


def get_set_color_cmd(slot: int, rgb_hex: str) -> str:
    """Return the hex command body (with CRC) to set static slot 1..4 to a 6-digit RGB hex color."""
    if slot not in (1, 2, 3, 4):
        raise ValueError("slot must be 1..4")
    rgb_hex = rgb_hex.lstrip("#").lower()
    if len(rgb_hex) != 6 or any(c not in "0123456789abcdef" for c in rgb_hex):
        raise ValueError("color must be a 6-digit hex RGB string, e.g. ff0020")
    cmd = f"d02040{slot}{rgb_hex}"
    return cmd + calc_crc("5343c" + cmd)


def get_mode_cmd(mode_id: int) -> str:
    """Return the hex command body (with CRC) to select lighting mode mode_id."""
    cmd = f"a020203{mode_id & 0xFF:02x}"
    return cmd + calc_crc("5343c" + cmd)


def find_lg_hidraw() -> str:
    """Locate the /dev/hidrawX node for LG Monitor Controls RGB lighting (Usage Page 0xFF01)."""
    for sys_path in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
        uevent_path = os.path.join(sys_path, "device", "uevent")
        rdesc_path = os.path.join(sys_path, "device", "report_descriptor")
        try:
            with open(uevent_path, "r", encoding="utf-8") as f:
                uevent = f.read().upper()
            if not any(f"0000{LG_VID}:0000{pid}" in uevent for pid in LG_LIGHTING_PIDS):
                continue
            # PID 0x9A8A exposes two HID interfaces (0xFF00 and 0xFF01); lighting is on 0xFF01.
            with open(rdesc_path, "rb") as f:
                rdesc = f.read(3)
            if rdesc == TARGET_USAGE_PAGE_PREFIX or f"0000{LG_VID}:00009A57" in uevent:
                return "/dev/" + os.path.basename(sys_path)
        except OSError:
            continue
    raise FileNotFoundError(
        "Could not find LG UltraGear lighting HID interface (043e:9a8a Usage Page 0xFF01)."
    )


class LGRGBDevice:
    """
    Persistent HID connection to the LG UltraGear RGB controller.
    Keeps the file descriptor open across frames to avoid per-frame sysfs scans and open/close syscalls,
    and automatically reconnects if the monitor USB hub re-enumerates after sleep or wake.
    """

    def __init__(self, dev_path: str | None = None, verbose: bool = False):
        self._explicit_path = dev_path
        self.dev_path: str = dev_path or ""
        self.verbose = verbose
        self._fd: int | None = None

    def open(self, read_write: bool = False) -> str:
        if self._fd is not None:
            return self.dev_path
        self.dev_path = self._explicit_path or find_lg_hidraw()
        flags = (os.O_RDWR | os.O_NONBLOCK) if read_write else os.O_WRONLY
        self._fd = os.open(self.dev_path, flags)
        return self.dev_path

    def close(self) -> None:
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None

    def __enter__(self) -> "LGRGBDevice":
        self.open()
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def write_packet(self, payload64: bytes, read_reply: bool = False) -> bytes:
        """Write a 64-byte HID payload (prepending Report ID 0x00), reconnecting once on stale fd."""
        if len(payload64) != 64:
            raise ValueError("HID payload must be 64 bytes")
        frame = b"\x00" + payload64
        for attempt in range(2):
            try:
                self.open(read_write=read_reply)
                assert self._fd is not None
                if self.verbose:
                    print(f"TX {self.dev_path}: {payload64.hex()}")
                os.write(self._fd, frame)
                if read_reply:
                    rlist, _, _ = select.select([self._fd], [], [], 0.25)
                    if rlist:
                        reply = os.read(self._fd, 64)
                        if self.verbose:
                            print(f"RX {self.dev_path}: {reply.hex()}")
                        return reply
                return b""
            except OSError:
                self.close()
                if attempt == 1:
                    raise
        return b""

    def send_cmd(self, cmd_hex: str, read_reply: bool = False) -> bytes:
        return self.write_packet(build_packet(cmd_hex), read_reply=read_reply)

    def set_slot_rgb(self, slot: int, r: int, g: int, b: int) -> None:
        self.write_packet(build_set_color_packet(slot, r, g, b), read_reply=False)


def send_command(dev_path: str, cmd_hex: str, verbose: bool = False, read_reply: bool = False) -> bytes:
    """One-shot convenience wrapper around LGRGBDevice."""
    with LGRGBDevice(dev_path=dev_path, verbose=verbose) as dev:
        dev.close()
        dev.open(read_write=read_reply)
        return dev.send_cmd(cmd_hex, read_reply=read_reply)


def scale_rgb(rgb_hex: str, brightness: float) -> str:
    """Scale a 6-digit hex RGB color by a linear brightness factor in 0.0..1.0."""
    rgb_hex = rgb_hex.lstrip("#").lower()
    if len(rgb_hex) != 6 or any(c not in "0123456789abcdef" for c in rgb_hex):
        raise ValueError("color must be a 6-digit hex RGB string, e.g. ff0020")
    brightness = max(0.0, min(1.0, float(brightness)))
    r = int(round(int(rgb_hex[0:2], 16) * brightness))
    g = int(round(int(rgb_hex[2:4], 16) * brightness))
    b = int(round(int(rgb_hex[4:6], 16) * brightness))
    return f"{r:02x}{g:02x}{b:02x}"


def send_video_sync_frame(dev_path: str, colors_hex: list[str], verbose: bool = False) -> None:
    """Send a 48-LED per-LED frame (3x 64-byte packets, legacy 27GN950/38GN950 Sphere Lighting 2.0)."""
    if len(colors_hex) != 48:
        raise ValueError("video_sync requires exactly 48 RGB hex strings")

    # Clamp each RGB channel to >= 0x01; 0x00 bytes in video_sync frames can freeze older LG MCUs.
    sanitized = []
    for c in colors_hex:
        c = c.lstrip("#").lower()
        r = max(1, int(c[0:2], 16))
        g = max(1, int(c[2:4], 16))
        b = max(1, int(c[4:6], 16))
        sanitized.append(f"{r:02x}{g:02x}{b:02x}")

    frame = "5343c1029100" + "".join(sanitized)
    frame += calc_crc(frame) + "4544"
    packets = [
        bytes.fromhex(frame[0:128]),
        bytes.fromhex(frame[128:256]),
        bytes.fromhex(frame[256:].ljust(128, "0")),
    ]
    with LGRGBDevice(dev_path=dev_path, verbose=verbose) as dev:
        for pkt in packets:
            dev.write_packet(pkt)


def run_unknown_tests(dev_path: str, verbose: bool = False) -> None:
    """Guided hardware test suite that exercises optional opcodes and logs 64-byte HID ACK replies."""
    def step(label: str, action) -> None:
        print(f"\n==> {label}")
        reply = action()
        if reply:
            print(f"    HID reply ({len(reply)}B): {reply.hex()}")
        else:
            print("    HID reply: (none)")
        time.sleep(2.5)

    print(f"Running hardware feature test suite on {dev_path} (observe rear LEDs)...")

    step("1. Static slot 1 = bright white (#ffffff)", lambda: (
        send_command(dev_path, get_set_color_cmd(1, "ffffff"), verbose, True),
        send_command(dev_path, CONTROL_COMMANDS["color1"], verbose, True),
    )[-1])
    step("2. Legacy hardware brightness = 1 (min)", lambda:
        send_command(dev_path, BRIGHTNESS_COMMANDS[1], verbose, True))
    step("3. Legacy hardware brightness = 12 (max)", lambda:
        send_command(dev_path, BRIGHTNESS_COMMANDS[12], verbose, True))
    step("4. Static slot 2 = green (#00ff00)", lambda: (
        send_command(dev_path, get_set_color_cmd(2, "00ff00"), verbose, True),
        send_command(dev_path, CONTROL_COMMANDS["color2"], verbose, True),
    )[-1])
    step("5. Static slot 3 = blue (#0040ff)", lambda: (
        send_command(dev_path, get_set_color_cmd(3, "0040ff"), verbose, True),
        send_command(dev_path, CONTROL_COMMANDS["color3"], verbose, True),
    )[-1])
    step("6. Static slot 4 = yellow (#ffff00)", lambda: (
        send_command(dev_path, get_set_color_cmd(4, "ffff00"), verbose, True),
        send_command(dev_path, CONTROL_COMMANDS["color4"], verbose, True),
    )[-1])
    step("7. Hardware mode 0x05 (peaceful)", lambda:
        send_command(dev_path, get_mode_cmd(0x05), verbose, True))
    step("8. Hardware mode 0x07 (probe)", lambda:
        send_command(dev_path, get_mode_cmd(0x07), verbose, True))
    step("9. Hardware mode 0x09 (probe)", lambda:
        send_command(dev_path, get_mode_cmd(0x09), verbose, True))

    def test_video_sync() -> bytes:
        reply = send_command(dev_path, CONTROL_COMMANDS["video_sync"], verbose, True)
        rainbow = []
        for i in range(48):
            rf, gf, bf = colorsys.hsv_to_rgb(i / 48.0, 1.0, 1.0)
            rainbow.append(f"{max(1, int(rf * 255)):02x}{max(1, int(gf * 255)):02x}{max(1, int(bf * 255)):02x}")
        send_video_sync_frame(dev_path, rainbow, verbose)
        return reply

    step("10. Video sync mode (0x08) + 48-LED rainbow frame", test_video_sync)
    step("11. Restoring static slot 1 = cyan (#00e5ff)", lambda: (
        send_command(dev_path, get_set_color_cmd(1, "00e5ff"), verbose, True),
        send_command(dev_path, CONTROL_COMMANDS["color1"], verbose, True),
    )[-1])
    print("\nTest suite finished.")


def run_spectrum_fade(
    dev_path: str,
    slot: int = 1,
    period: float = 15.0,
    fps: float = 15.0,
    brightness: float = 1.0,
    saturation: float = 1.0,
    verbose: bool = False,
) -> None:
    """Continuously cycle through the HSV color wheel on a static slot until interrupted."""
    brightness = max(0.0, min(1.0, brightness))
    eff_sat = log_saturation(saturation)
    period = max(0.5, period)
    interval = 1.0 / max(1.0, fps)

    print(
        f"Fading through spectrum on {dev_path} (slot {slot}, period={period}s, "
        f"fps={fps}, brightness={brightness:.0%}). Press Ctrl+C to stop."
    )
    with LGRGBDevice(dev_path=dev_path, verbose=verbose) as dev:
        dev.send_cmd(CONTROL_COMMANDS[f"color{slot}"])

        start = time.monotonic()
        last_rgb: tuple[int, int, int] | None = None
        is_tty = sys.stdout.isatty()
        try:
            while True:
                elapsed = time.monotonic() - start
                hue = (elapsed % period) / period
                rf, gf, bf = colorsys.hsv_to_rgb(hue, eff_sat, brightness)
                rgb = (int(round(rf * 255)), int(round(gf * 255)), int(round(bf * 255)))
                if rgb != last_rgb:
                    r, g, b = rgb
                    dev.set_slot_rgb(slot, r, g, b)
                    last_rgb = rgb
                    rgb_hex = f"{r:02x}{g:02x}{b:02x}"
                    hue_deg = int(hue * 360)
                    swatch = f"\033[48;2;{r};{g};{b}m  \033[0m " if is_tty else ""
                    status = (
                        f"{swatch}Color: #{rgb_hex}  RGB({r:3d}, {g:3d}, {b:3d})  "
                        f"Hue: {hue_deg:3d} deg  Brightness: {brightness:4.0%}"
                    )
                    if verbose or not is_tty:
                        print(status, flush=True)
                    else:
                        print(f"\r{status}  ", end="", flush=True)
                time.sleep(interval)
        except KeyboardInterrupt:
            print("\nStopped.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Control LG UltraGear RGB lighting over USB HID.")
    parser.add_argument("--device", help="Explicit /dev/hidrawX path (auto-detected if omitted)")
    parser.add_argument("-v", "--verbose", action="store_true", help="Print raw hex packets")
    sub = parser.add_subparsers(dest="action", required=True)

    sub.add_parser("detect", help="Find the LG UltraGear lighting HID device path")
    sub.add_parser("on", help="Turn lighting on")
    sub.add_parser("off", help="Turn lighting off")

    p_mode = sub.add_parser("mode", help="Select static slot (color1..color4) or legacy mode")
    p_mode.add_argument("name", choices=list(CONTROL_COMMANDS.keys()))

    p_bri = sub.add_parser("brightness", help="Send legacy hardware brightness step (1-12, 27GN950/38GN950)")
    p_bri.add_argument("level", type=int, choices=range(1, 13))

    p_col = sub.add_parser("color", help="Set static color slot (1-4) to RRGGBB and activate it")
    p_col.add_argument("rgb", help="Hex RGB color, e.g. ff0040 or #00e0ff")
    p_col.add_argument("--slot", type=int, default=1, choices=[1, 2, 3, 4], help="Static slot (default: 1)")
    p_col.add_argument(
        "--brightness",
        type=float,
        default=1.0,
        help="Software brightness scale 0.0-1.0 (default: 1.0)",
    )

    p_fade = sub.add_parser(
        "fade",
        aliases=["spectrum", "rainbow"],
        help="Smoothly fade through the full RGB color spectrum",
    )
    p_fade.add_argument("--slot", type=int, default=1, choices=[1, 2, 3, 4], help="Static slot (default: 1)")
    p_fade.add_argument("--period", type=float, default=15.0, help="Seconds per full rainbow cycle (default: 15)")
    p_fade.add_argument("--fps", type=float, default=15.0, help="Updates per second (default: 15)")
    p_fade.add_argument("--brightness", type=float, default=1.0, help="Brightness 0.0-1.0 (default: 1.0)")
    p_fade.add_argument("--saturation", type=float, default=1.0, help="Logarithmic saturation 0.0-1.0 (default: 1.0)")

    sub.add_parser("test-unknown", help="Run guided hardware feature and reply test suite")

    args = parser.parse_args()
    dev_path = args.device or find_lg_hidraw()

    if args.action == "detect":
        print(dev_path)
        return 0

    try:
        if args.action in ("on", "off"):
            send_command(dev_path, CONTROL_COMMANDS[args.action], args.verbose)
        elif args.action == "mode":
            send_command(dev_path, CONTROL_COMMANDS[args.name], args.verbose)
        elif args.action == "brightness":
            send_command(dev_path, BRIGHTNESS_COMMANDS[args.level], args.verbose)
        elif args.action == "color":
            scaled = scale_rgb(args.rgb, args.brightness)
            with LGRGBDevice(dev_path=dev_path, verbose=args.verbose) as dev:
                dev.send_cmd(get_set_color_cmd(args.slot, scaled))
                dev.send_cmd(CONTROL_COMMANDS[f"color{args.slot}"])
        elif args.action in ("fade", "spectrum", "rainbow"):
            run_spectrum_fade(
                dev_path,
                slot=args.slot,
                period=args.period,
                fps=args.fps,
                brightness=args.brightness,
                saturation=args.saturation,
                verbose=args.verbose,
            )
        elif args.action == "test-unknown":
            run_unknown_tests(dev_path, args.verbose)
    except PermissionError:
        print(
            f"Permission denied opening {dev_path}.\n"
            f"Install udev/70-monitor-rgb.rules or run with sudo.",
            file=sys.stderr,
        )
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
