/*
 * SignalRGB Custom HID Plugin for LG UltraGear Monitors (043E:9A8A, Usage Page 0xFF01)
 * Verified protocol for LG UltraGear 27GS95QE-B / 27GN950 / 38GN950 rear RGB lighting.
 *
 * Installation (Windows):
 *   Copy this file to: %USERPROFILE%\Documents\WhirlwindFX\Plugins\LG_27GS95QE.js
 *   Restart SignalRGB.
 */

export function Name() { return "LG UltraGear Monitor Rear RGB"; }
export function VendorId() { return 0x043E; }
export function ProductId() { return 0x9A8A; }
export function Publisher() { return "Community"; }
export function Documentation() { return "troubleshooting/brand"; }
export function Size() { return [1, 1]; }
export function DefaultPosition() { return [120, 120]; }
export function DefaultScale() { return 8.0; }
export function Type() { return "Hid"; }

export function ControllableParameters() {
    return [
        { "property": "shutdownColor", "group": "lighting", "label": "Shutdown Color", "min": "0", "max": "360", "type": "color", "default": "#000000" },
        { "property": "LightingMode", "group": "lighting", "label": "Lighting Mode", "type": "combobox", "values": ["Canvas", "Forced"], "default": "Canvas" },
        { "property": "forcedColor", "group": "lighting", "label": "Forced Color", "min": "0", "max": "360", "type": "color", "default": "#00d9ff" }
    ];
}

const vLedNames = ["Rear Hexagon LED"];
const vLedPositions = [[0, 0]];

export function LedNames() { return vLedNames; }
export function LedPositions() { return vLedPositions; }

let lastR = -1;
let lastG = -1;
let lastB = -1;

// Precompute 256-entry CRC-8 lookup table (polynomial 0x101) to avoid per-frame bit-shift loops.
const CRC8_TABLE = (() => {
    const tbl = new Array(256);
    for (let byte = 0; byte < 256; byte++) {
        let crc = byte;
        for (let b = 0; b < 8; b++) {
            crc <<= 1;
            if (crc & 0x100) {
                crc ^= 0x101;
            }
        }
        tbl[byte] = crc & 0xFF;
    }
    return tbl;
})();

function calcCrc(bytes) {
    let crc = 0;
    for (let i = 0; i < bytes.length; i++) {
        crc = CRC8_TABLE[(crc ^ bytes[i]) & 0xFF];
    }
    return crc;
}

function makePacket(payloadWithoutCrc) {
    const crc = calcCrc(payloadWithoutCrc);
    const pkt = new Array(65).fill(0x00); // Byte 0 is Report ID 0x00 for unnumbered HID reports
    for (let i = 0; i < payloadWithoutCrc.length; i++) {
        pkt[i + 1] = payloadWithoutCrc[i];
    }
    pkt[payloadWithoutCrc.length + 1] = crc;
    pkt[payloadWithoutCrc.length + 2] = 0x45; // 'E'
    pkt[payloadWithoutCrc.length + 3] = 0x44; // 'D'
    return pkt;
}

function sendColor(r, g, b, force = false) {
    r &= 0xFF;
    g &= 0xFF;
    b &= 0xFF;
    // Skip redundant USB writes when the sampled canvas color has not changed.
    if (!force && r === lastR && g === lastG && b === lastB) {
        return;
    }
    const pkt = makePacket([0x53, 0x43, 0xCD, 0x02, 0x04, 0x01, r, g, b]);
    device.write(pkt, 65);
    lastR = r;
    lastG = g;
    lastB = b;
}

export function Initialize() {
    lastR = -1;
    lastG = -1;
    lastB = -1;
    // Ensure rear LEDs are powered on: 53 43 CF 02 02 01 00 DE 45 44
    device.write(makePacket([0x53, 0x43, 0xCF, 0x02, 0x02, 0x01, 0x00]), 65);
    // Select static slot 1: 53 43 CA 02 02 03 01 D8 45 44
    device.write(makePacket([0x53, 0x43, 0xCA, 0x02, 0x02, 0x03, 0x01]), 65);
}

export function Render() {
    const col = (LightingMode === "Forced") ? hexToRgb(forcedColor) : device.color(0, 0);
    sendColor(col[0], col[1], col[2]);
}

export function Shutdown(SystemSuspending) {
    if (SystemSuspending) {
        // Power off LEDs on suspend: 53 43 CF 02 02 02 00 DD 45 44
        device.write(makePacket([0x53, 0x43, 0xCF, 0x02, 0x02, 0x02, 0x00]), 65);
        lastR = -1;
    } else {
        const col = hexToRgb(shutdownColor);
        if (col[0] === 0 && col[1] === 0 && col[2] === 0) {
            device.write(makePacket([0x53, 0x43, 0xCF, 0x02, 0x02, 0x02, 0x00]), 65);
            lastR = -1;
        } else {
            sendColor(col[0], col[1], col[2], true);
        }
    }
}

function hexToRgb(hex) {
    const res = /^#?([a-f\d]{2})([a-f\d]{2})([a-f\d]{2})$/i.exec(hex);
    return res ? [parseInt(res[1], 16), parseInt(res[2], 16), parseInt(res[3], 16)] : [0, 0, 0];
}

export function Validate(endpoint) {
    // 043E:9A8A exposes Interface 0 (0xFF00 HID-I2C) and Interface 1 (0xFF01 RGB Lighting).
    return endpoint.interface === 1 && endpoint.usage_page === 0xFF01;
}
