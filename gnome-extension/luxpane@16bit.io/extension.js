/*
 * LuxPane GNOME Shell 45-48+ Extension for Display Ambient RGB, QMK Keyboards, and Display Brightness.
 * Communicates asynchronously with com.local.LGUltraGearRGB on the session D-Bus.
 */
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import GObject from 'gi://GObject';
import St from 'gi://St';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';
import {Slider} from 'resource:///org/gnome/shell/ui/slider.js';

const BUS_NAME = 'com.local.LGUltraGearRGB';
const OBJ_PATH = '/com/local/LGUltraGearRGB';
const IFACE_NAME = 'com.local.LGUltraGearRGB';

const SWATCH_PRESETS = [
    {h: 0,   s: 0.0, hex: '#ffffff'},
    {h: 0,   s: 1.0, hex: '#ff2020'},
    {h: 30,  s: 1.0, hex: '#ff8000'},
    {h: 120, s: 1.0, hex: '#00e040'},
    {h: 190, s: 1.0, hex: '#00d9ff'},
    {h: 230, s: 1.0, hex: '#2050ff'},
    {h: 280, s: 1.0, hex: '#a020ff'},
    {h: 330, s: 1.0, hex: '#ff0060'},
];

const QMK_EFFECTS = [
    {id: 1,  label: 'Solid Color'},
    {id: 2,  label: 'Breathing'},
    {id: 7,  label: 'Cycle All'},
    {id: 8,  label: 'Cycle Left-Right'},
    {id: 10, label: 'Rainbow Chevron'},
    {id: 11, label: 'Cycle Out-In'},
    {id: 13, label: 'Jellybean Raindrops'},
    {id: 0,  label: 'Off'},
];

function logSat(s) {
    const clamped = Math.max(0.0, Math.min(1.0, s));
    return Math.log(1.0 + 20.0 * clamped) / Math.log(21.0);
}

function hsvToHex(hDeg, sSlider, v) {
    const h = (((hDeg % 360) + 360) % 360) / 60.0;
    const s = logSat(sSlider);
    const c = v * s;
    const x = c * (1.0 - Math.abs((h % 2) - 1.0));
    const m = v - c;
    let r = 0, g = 0, b = 0;
    if (h < 1)      { r = c; g = x; b = 0; }
    else if (h < 2) { r = x; g = c; b = 0; }
    else if (h < 3) { r = 0; g = c; b = x; }
    else if (h < 4) { r = 0; g = x; b = c; }
    else if (h < 5) { r = x; g = 0; b = c; }
    else            { r = c; g = 0; b = x; }
    const toHex = n => {
        const byte = Math.max(0, Math.min(255, Math.round((n + m) * 255)));
        return (byte < 16 ? '0' : '') + byte.toString(16);
    };
    return toHex(r) + toHex(g) + toHex(b);
}

const LGRGBIndicator = GObject.registerClass(
class LGRGBIndicator extends PanelMenu.Button {
    _init() {
        super._init(0.0, 'LuxPane', false);

        this._power = true;
        this._hue = 190.0;
        this._saturation = 1.0;
        this._brightness = 1.0;
        this._fading = false;
        this._period = 15.0;
        this._kbdPower = true;
        this._syncKbd = false;
        this._kbdHue = 190.0;
        this._kbdSat = 1.0;
        this._kbdBrightness = 0.7;
        this._kbdPresent = false;
        this._kbdName = 'QMK Keyboard';
        this._hexColor = '00d9ff';
        this._syncingUi = false;

        this._hsvInFlight = false;
        this._hsvPending = false;
        this._kbdHsvInFlight = false;
        this._kbdHsvPending = false;
        this._kbdBriInFlight = false;
        this._kbdBriPending = false;
        this._timers = new Set();

        // Top panel icon + color indicator dot
        const panelBox = new St.BoxLayout({style_class: 'lg-rgb-panel-box'});
        this._icon = new St.Icon({
            icon_name: 'preferences-color-symbolic',
            style_class: 'system-status-icon',
        });
        this._dot = new St.Widget({style_class: 'lg-rgb-panel-dot'});
        panelBox.add_child(this._icon);
        panelBox.add_child(this._dot);
        this.add_child(panelBox);

        this._buildMenu();

        // Middle-click toggles RGB power; mouse wheel or smooth trackpad two-finger scroll adjusts all display brightnesses
        this._scrollAccum = 0.0;
        this._scrollInFlight = false;
        this._scrollPending = 0;
        this.connect('event', (_actor, event) => {
            const etype = event.type();
            if (etype === Clutter.EventType.BUTTON_PRESS && event.get_button() === 2) {
                this._setPower(!this._power);
                return Clutter.EVENT_STOP;
            }
            if (etype === Clutter.EventType.SCROLL) {
                const dir = event.get_scroll_direction();
                if (dir === Clutter.ScrollDirection.SMOOTH) {
                    const [dx, dy] = event.get_scroll_delta();
                    // Clutter SMOOTH: negative dy is scroll up (brighter); positive dx is scroll right
                    const delta = (dy !== 0 ? -dy : dx) * 5.0;
                    this._scrollAccum += delta;
                    const step = Math.trunc(this._scrollAccum);
                    if (step !== 0) {
                        this._scrollAccum -= step;
                        this._queueMonitorScroll(step);
                    }
                } else if (dir === Clutter.ScrollDirection.UP || dir === Clutter.ScrollDirection.RIGHT) {
                    this._queueMonitorScroll(5);
                } else if (dir === Clutter.ScrollDirection.DOWN || dir === Clutter.ScrollDirection.LEFT) {
                    this._queueMonitorScroll(-5);
                }
                return Clutter.EVENT_STOP;
            }
            return Clutter.EVENT_PROPAGATE;
        });

        this.menu.connect('open-state-changed', (_menu, isOpen) => {
            if (isOpen) {
                this._refreshState();
                this._refreshMonitors(true);
                this._addTimeout(450, () => {
                    this._refreshMonitors(false);
                    return GLib.SOURCE_REMOVE;
                });
            }
        });

        this._refreshState();
        this._refreshMonitors(false);

        this._stateSubId = Gio.DBus.session.signal_subscribe(
            BUS_NAME,
            IFACE_NAME,
            'StateChanged',
            OBJ_PATH,
            null,
            Gio.DBusSignalFlags.NONE,
            () => {
                if (!this._hsvInFlight && !this._kbdHsvInFlight) {
                    this._refreshState();
                }
            }
        );
        this._monSubId = Gio.DBus.session.signal_subscribe(
            BUS_NAME,
            IFACE_NAME,
            'MonitorsChanged',
            OBJ_PATH,
            null,
            Gio.DBusSignalFlags.NONE,
            () => {
                if (!this._scrollInFlight) {
                    this._refreshMonitors(false);
                }
            }
        );
    }

    _queueMonitorScroll(stepPct) {
        this._scrollPending += stepPct;
        if (this._scrollInFlight || this._scrollPending === 0) return;
        const delta = this._scrollPending;
        this._scrollPending = 0;
        this._scrollInFlight = true;
        this._dbusCall('AdjustMonitorsBrightness', '(ibs)', [delta, false, ''], resJson => {
            this._scrollInFlight = false;
            try {
                const parsed = JSON.parse(resJson);
                const avg = typeof parsed.average === 'number' ? parsed.average : null;
                if (avg !== null && Main.osdWindowManager) {
                    const icon = Gio.ThemedIcon.new('display-brightness-symbolic');
                    try {
                        // GNOME 45-48 signature variants
                        if (Main.osdWindowManager.showAll) {
                            Main.osdWindowManager.showAll(icon, `Displays (${avg}%)`, avg / 100.0, 1.0);
                        } else {
                            Main.osdWindowManager.show(-1, icon, `Displays (${avg}%)`, avg / 100.0);
                        }
                    } catch (_osdErr) {}
                }
            } catch (_e) {}
            if (this._scrollPending !== 0) {
                this._queueMonitorScroll(0);
            }
        });
    }

    _addTimeout(ms, callback) {
        const id = GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => {
            this._timers.delete(id);
            return callback();
        });
        this._timers.add(id);
        return id;
    }

    _dbusCall(method, variantType, paramsTuple, onSuccess) {
        Gio.DBus.session.call(
            BUS_NAME,
            OBJ_PATH,
            IFACE_NAME,
            method,
            paramsTuple ? new GLib.Variant(variantType, paramsTuple) : null,
            new GLib.VariantType('(s)'),
            Gio.DBusCallFlags.NONE,
            2500,
            null,
            (conn, res) => {
                try {
                    const reply = conn.call_finish(res);
                    const [strVal] = reply.deepUnpack();
                    if (onSuccess) onSuccess(strVal);
                } catch (e) {
                    this._setError(e.message || 'D-Bus service unreachable');
                }
            }
        );
    }

    _buildSliderRow(titleText, initialVal, onChanged) {
        const colItem = new PopupMenu.PopupBaseMenuItem({activate: false});
        const vbox = new St.BoxLayout({vertical: true, x_expand: true});
        const header = new St.BoxLayout({x_expand: true});
        const title = new St.Label({text: titleText, style_class: 'lg-rgb-section-label', x_expand: true});
        const valLabel = new St.Label({text: '', style_class: 'lg-rgb-mono-label'});
        header.add_child(title);
        header.add_child(valLabel);

        const slider = new Slider(initialVal);
        slider.x_expand = true;
        slider.connect('notify::value', () => {
            if (!this._syncingUi) onChanged(slider.value, valLabel);
        });

        vbox.add_child(header);
        vbox.add_child(slider);
        colItem.add_child(vbox);
        return {item: colItem, slider, title, valLabel};
    }

    _buildMenu() {
        // 0. Scene Presets row
        const sceneItem = new PopupMenu.PopupBaseMenuItem({activate: false});
        const sceneBox = new St.BoxLayout({style_class: 'lg-rgb-swatch-box', x_expand: true});
        for (const sc of [
            {id: 'day', label: 'Day'},
            {id: 'night', label: 'Night'},
            {id: 'dark', label: 'Dark'},
            {id: 'focus', label: 'Focus'},
        ]) {
            const btn = new St.Button({
                label: sc.label,
                style_class: 'button',
                x_expand: true,
                can_focus: true,
            });
            btn.connect('clicked', () => {
                this._dbusCall('ApplyScene', '(s)', [sc.id], err => {
                    this._setError(err);
                    this._addTimeout(250, () => {
                        this._refreshState();
                        this._refreshMonitors(false);
                        return GLib.SOURCE_REMOVE;
                    });
                });
            });
            sceneBox.add_child(btn);
        }
        sceneItem.add_child(sceneBox);
        this.menu.addMenuItem(sceneItem);

        // 1. Power switch + Hex readout
        this._powerSwitch = new PopupMenu.PopupSwitchMenuItem('Hexagon RGB', true);
        this._powerSwitch.label.add_style_class_name('lg-rgb-header-label');
        this._statusLabel = new St.Label({text: '#00D9FF', style_class: 'lg-rgb-mono-label'});
        this._powerSwitch.add_child(this._statusLabel);
        this._powerSwitch.connect('toggled', (_item, state) => {
            if (!this._syncingUi) this._setPower(state);
        });
        this.menu.addMenuItem(this._powerSwitch);

        // 2. Hue slider
        this._hueRow = this._buildSliderRow('Color (Hue)', 190 / 359, val => {
            this._hue = Math.round(val * 359);
            this._flushHSV();
        });
        this.menu.addMenuItem(this._hueRow.item);

        // 3. Monitor RGB Brightness slider
        this._briRow = this._buildSliderRow('Monitor RGB Brightness', 1.0, val => {
            this._brightness = Math.max(0.02, val);
            if (this._fading) this._sendFade(true);
            else this._flushHSV();
        });
        this.menu.addMenuItem(this._briRow.item);

        // 4. Logarithmic Saturation slider
        this._satRow = this._buildSliderRow('Saturation', 1.0, val => {
            this._saturation = val;
            this._flushHSV();
        });
        this.menu.addMenuItem(this._satRow.item);

        // 5. Swatch presets
        const swatchItem = new PopupMenu.PopupBaseMenuItem({activate: false});
        const swatchBox = new St.BoxLayout({style_class: 'lg-rgb-swatch-box', x_expand: true});
        for (const preset of SWATCH_PRESETS) {
            const btn = new St.Button({
                style_class: 'lg-rgb-swatch-btn',
                style: `background-color: ${preset.hex};`,
                x_expand: true,
            });
            btn.connect('clicked', () => {
                this._hue = preset.h;
                this._saturation = preset.s;
                this._syncSlidersLocal();
                this._flushHSV();
            });
            swatchBox.add_child(btn);
        }
        swatchItem.add_child(swatchBox);
        this.menu.addMenuItem(swatchItem);

        // 6. Spectrum Fade + Cycle Period
        this._fadeSwitch = new PopupMenu.PopupSwitchMenuItem('Spectrum Fade', false);
        this._fadeSwitch.connect('toggled', (_item, state) => {
            if (!this._syncingUi) this._sendFade(state);
        });
        this.menu.addMenuItem(this._fadeSwitch);

        this._periodRow = this._buildSliderRow('Cycle Period', (15 - 5) / 55, val => {
            this._period = Math.round(5 + val * 55);
            this._periodRow.valLabel.text = `${this._period}s`;
            this._sendFade(true);
        });
        this._periodRow.item.visible = false;
        this.menu.addMenuItem(this._periodRow.item);

        // 6b. Wayland PipeWire Ambient Mode + Lock Auto-Off
        this._ambientSwitch = new PopupMenu.PopupSwitchMenuItem('Ambient Mode (Screen)', false);
        this._ambientSwitch.connect('toggled', (_item, state) => {
            if (!this._syncingUi) {
                this._dbusCall('SetAmbient', '(b)', [state], err => this._setError(err));
            }
        });
        this.menu.addMenuItem(this._ambientSwitch);

        this._lockAutoSwitch = new PopupMenu.PopupSwitchMenuItem('Auto-Off LEDs on Lock', true);
        this._lockAutoSwitch.connect('toggled', (_item, state) => {
            if (!this._syncingUi) {
                this._dbusCall('SetAutoOffOnLock', '(b)', [state], () => {});
            }
        });
        this.menu.addMenuItem(this._lockAutoSwitch);

        // 7. Independent QMK Keyboard section
        this._kbdSep = new PopupMenu.PopupSeparatorMenuItem();
        this.menu.addMenuItem(this._kbdSep);

        this._kbdPowerSwitch = new PopupMenu.PopupSwitchMenuItem('QMK Keyboard', true);
        this._kbdPowerSwitch.label.add_style_class_name('lg-rgb-header-label');
        this._kbdPowerSwitch.connect('toggled', (_item, state) => {
            if (!this._syncingUi) {
                this._kbdPower = state;
                this._syncSlidersLocal();
                this._dbusCall('SetKeyboardPower', '(b)', [state], err => this._setError(err));
            }
        });
        this.menu.addMenuItem(this._kbdPowerSwitch);

        this._kbdSyncSwitch = new PopupMenu.PopupSwitchMenuItem('Sync Color with Display', false);
        this._kbdSyncSwitch.connect('toggled', (_item, state) => {
            if (!this._syncingUi) {
                this._syncKbd = state;
                this._syncSlidersLocal();
                this._dbusCall('SetKeyboardSync', '(b)', [state], err => this._setError(err));
            }
        });
        this.menu.addMenuItem(this._kbdSyncSwitch);

        this._kbdHueRow = this._buildSliderRow('Keyboard Color (Hue)', 190 / 359, val => {
            this._kbdHue = Math.round(val * 359);
            this._kbdHueRow.valLabel.text = `${this._kbdHue} deg`;
            this._flushKbdHSV();
        });
        this.menu.addMenuItem(this._kbdHueRow.item);

        this._kbdBriRow = this._buildSliderRow('Keyboard Brightness', 0.7, val => {
            this._kbdBrightness = val;
            this._kbdBriRow.valLabel.text = `${Math.round(val * 100)}%`;
            this._flushKbdBrightness();
        });
        this.menu.addMenuItem(this._kbdBriRow.item);

        this._kbdEffectSub = new PopupMenu.PopupSubMenuMenuItem('QMK Hardware Effect');
        for (const eff of QMK_EFFECTS) {
            this._kbdEffectSub.menu.addAction(eff.label, () => {
                this._dbusCall('SetKeyboardEffect', '(id)', [eff.id, 0.5], err => this._setError(err));
            });
        }
        this._kbdEffectSub.menu.addAction('Save Current to Keyboard EEPROM', () => {
            this._dbusCall('SaveKeyboardEEPROM', null, null, err => this._setError(err));
        });
        this.menu.addMenuItem(this._kbdEffectSub);

        // 7b. Dynamic Network Accessories container (Vobot, Hue, WLED, HA, HyperHDR)
        this._accSection = new PopupMenu.PopupMenuSection();
        this.menu.addMenuItem(this._accSection);
        this._accSignature = '';

        // 8. Dynamic Active Display Brightness container
        this._dispSection = new PopupMenu.PopupMenuSection();
        this.menu.addMenuItem(this._dispSection);
        this._monRows = new Map();
        this._monEditTs = new Map();

        // 8b. Settings GUI launcher
        this.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());
        const settingsItem = new PopupMenu.PopupMenuItem('Settings (Hue / Vobot / HA / Schedule / TV)');
        settingsItem.connect('activate', () => {
            try {
                GLib.spawn_command_line_async('luxpane-settings');
            } catch (e) {
                this._setError(`Could not launch luxpane-settings: ${e.message}`);
            }
        });
        this.menu.addMenuItem(settingsItem);

        // 9. Error banner
        this._errorItem = new PopupMenu.PopupBaseMenuItem({activate: false});
        this._errorLabel = new St.Label({text: '', style_class: 'lg-rgb-error-label'});
        this._errorItem.add_child(this._errorLabel);
        this._errorItem.visible = false;
        this.menu.addMenuItem(this._errorItem);
    }

    _setError(msg) {
        const clean = (msg || '').trim();
        this._errorLabel.text = clean;
        this._errorItem.visible = clean.length > 0;
    }

    _updateIndicatorDot() {
        const col = this._power ? `#${this._hexColor}` : '#555555';
        this._dot.style = `background-color: ${col};`;
        this._icon.opacity = this._power ? 255 : 110;
        this._statusLabel.text = this._power ? `#${this._hexColor.toUpperCase()}` : 'OFF';
    }

    _syncSlidersLocal() {
        this._syncingUi = true;
        this._powerSwitch.setToggleState(this._power);
        this._fadeSwitch.setToggleState(this._fading);
        this._periodRow.item.visible = this._fading;
        this._periodRow.slider.value = Math.max(0, Math.min(1, (this._period - 5) / 55));
        this._periodRow.valLabel.text = `${Math.round(this._period)}s`;

        this._hueRow.slider.value = Math.max(0, Math.min(1, this._hue / 359));
        this._hueRow.valLabel.text = `${Math.round(this._hue)} deg`;
        this._briRow.slider.value = Math.max(0, Math.min(1, this._brightness));
        this._briRow.valLabel.text = `${Math.round(this._brightness * 100)}%`;
        this._satRow.slider.value = Math.max(0, Math.min(1, this._saturation));
        this._satRow.valLabel.text = `${Math.round(this._saturation * 100)}%`;

        this._kbdSep.actor.visible = this._kbdPresent;
        this._kbdPowerSwitch.actor.visible = this._kbdPresent;
        this._kbdPowerSwitch.label.text = this._kbdName;
        this._kbdPowerSwitch.setToggleState(this._kbdPower);
        this._kbdSyncSwitch.actor.visible = this._kbdPresent && this._kbdPower;
        this._kbdSyncSwitch.setToggleState(this._syncKbd);
        this._kbdHueRow.item.visible = this._kbdPresent && this._kbdPower && !this._syncKbd;
        this._kbdHueRow.slider.value = Math.max(0, Math.min(1, this._kbdHue / 359));
        this._kbdHueRow.valLabel.text = `${Math.round(this._kbdHue)} deg`;
        this._kbdBriRow.item.visible = this._kbdPresent && this._kbdPower;
        this._kbdBriRow.slider.value = Math.max(0, Math.min(1, this._kbdBrightness));
        this._kbdBriRow.valLabel.text = `${Math.round(this._kbdBrightness * 100)}%`;
        this._kbdEffectSub.actor.visible = this._kbdPresent && this._kbdPower && !this._syncKbd;

        this._updateIndicatorDot();
        this._syncingUi = false;
    }

    _refreshState() {
        this._dbusCall('GetStateJson', null, null, jsonStr => {
            try {
                const st = JSON.parse(jsonStr);
                this._kbdPresent = Boolean(st.kbd_present);
                if (st.kbd_name) this._kbdName = st.kbd_name;
                if (!this._hsvInFlight && !this._hsvPending) {
                    this._power = Boolean(st.power);
                    this._hue = Number(st.hue || 0);
                    this._saturation = Number(st.saturation ?? 1.0);
                    this._brightness = Number(st.brightness ?? 1.0);
                    this._fading = Boolean(st.fading);
                    this._period = Number(st.period || 15);
                    this._hexColor = st.hex || hsvToHex(this._hue, this._saturation, this._brightness);
                }
                if (!this._kbdHsvInFlight && !this._kbdHsvPending) {
                    this._kbdPower = st.kbd_power !== undefined ? Boolean(st.kbd_power) : true;
                    this._syncKbd = Boolean(st.sync_keyboard);
                    if (st.kbd_hue !== undefined) this._kbdHue = Number(st.kbd_hue);
                    if (st.kbd_saturation !== undefined) this._kbdSat = Number(st.kbd_saturation);
                }
                if (st.kbd_brightness !== undefined && !this._kbdBriInFlight && !this._kbdBriPending) {
                    this._kbdBrightness = Number(st.kbd_brightness);
                }
                this._setError(st.error || '');
                if (this._ambientSwitch) {
                    this._ambientSwitch.visible = st.ambient_available !== false;
                    this._ambientSwitch.setToggleState(Boolean(st.ambient));
                }
                if (this._lockAutoSwitch) {
                    this._lockAutoSwitch.setToggleState(st.auto_off_on_lock !== false);
                }
                this._rebuildAccessoriesSection(st.accessories || []);
                this._syncSlidersLocal();
            } catch (e) {
                this._setError('Invalid JSON from daemon');
            }
        });
    }

    _refreshMonitors(force) {
        this._dbusCall('GetAllMonitorsJson', '(b)', [Boolean(force)], jsonStr => {
            try {
                const monitors = JSON.parse(jsonStr);
                this._rebuildMonitorsSection(monitors);
            } catch (_e) {}
        });
    }

    _rebuildAccessoriesSection(accList) {
        const sig = Array.isArray(accList) ? accList.map(a => `${a.id}:${a.power}:${a.sync}:${a.fading}`).join('|') : '';
        if (sig === this._accSignature) return;
        this._accSignature = sig;
        this._accSection.removeAll();
        if (!Array.isArray(accList) || accList.length === 0) return;

        for (const acc of accList) {
            this._accSection.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());
            const pwr = new PopupMenu.PopupSwitchMenuItem(acc.name || acc.id, Boolean(acc.power));
            pwr.label.add_style_class_name('lg-rgb-header-label');
            pwr.connect('toggled', (_i, s) => this._dbusCall('SetAccessoryPower', '(sb)', [acc.id, s], () => this._refreshState()));
            this._accSection.addMenuItem(pwr);

            if (!acc.power) continue;
            const syncSw = new PopupMenu.PopupSwitchMenuItem('Sync with Display', Boolean(acc.sync));
            syncSw.connect('toggled', (_i, s) => this._dbusCall('SetAccessorySync', '(sb)', [acc.id, s], () => this._refreshState()));
            this._accSection.addMenuItem(syncSw);

            if (!acc.sync) {
                const fadeSw = new PopupMenu.PopupSwitchMenuItem('Independent Fade', Boolean(acc.fading));
                fadeSw.connect('toggled', (_i, s) => this._dbusCall('SetAccessoryFade', '(sb)', [acc.id, s], () => this._refreshState()));
                this._accSection.addMenuItem(fadeSw);

                if (!acc.fading) {
                    const hInit = Number(acc.hue || 190) / 359.0;
                    const hRow = this._buildSliderRow('Color (Hue)', hInit, (val, lbl) => {
                        const deg = Math.round(val * 359);
                        lbl.text = `${deg} deg`;
                        this._dbusCall('SetAccessoryHSV', '(sddd)', [acc.id, deg, 1.0, Number(acc.brightness || 0.8)], () => {});
                    });
                    hRow.valLabel.text = `${Math.round(Number(acc.hue || 190))} deg`;
                    this._accSection.addMenuItem(hRow.item);
                }
            }

            const bInit = Math.max(0.05, Number(acc.brightness || 0.8));
            const bRow = this._buildSliderRow('Brightness', bInit, (val, lbl) => {
                const pct = Math.round(val * 100);
                lbl.text = `${pct}%`;
                this._dbusCall('SetAccessoryBrightness', '(sd)', [acc.id, Math.max(0.05, val)], () => {});
            });
            bRow.valLabel.text = `${Math.round(bInit * 100)}%`;
            this._accSection.addMenuItem(bRow.item);
        }
    }

    _rebuildMonitorsSection(monitors) {
        if (!Array.isArray(monitors) || monitors.length === 0) {
            this._dispSection.removeAll();
            this._monRows.clear();
            return;
        }
        const ids = monitors.map(m => String(m.id || ''));
        const curIds = Array.from(this._monRows.keys());
        const same = ids.length === curIds.length && ids.every((id, i) => id === curIds[i]);
        const now = Date.now();
        if (same) {
            this._syncingUi = true;
            for (const mon of monitors) {
                const mid = String(mon.id || '');
                const entry = this._monRows.get(mid);
                if (!entry) continue;
                const recent = this._monEditTs.has(mid) && (now - this._monEditTs.get(mid)) < 1200;
                if (!recent) {
                    const pct = (mon.brightness !== undefined && mon.brightness >= 0) ? mon.brightness : 50;
                    entry.row.slider.value = pct / 100.0;
                    entry.row.valLabel.text = `${pct}%`;
                    const monOn = mon.power !== undefined ? Boolean(mon.power) : true;
                    entry.setMonOn(monOn);
                }
            }
            this._syncingUi = false;
            return;
        }

        this._dispSection.removeAll();
        this._monRows.clear();

        for (const mon of monitors) {
            this._dispSection.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());
            const initPct = (mon.brightness !== undefined && mon.brightness >= 0) ? mon.brightness : 50;
            const mid = String(mon.id || '');
            let debounceId = 0;
            const row = this._buildSliderRow(mon.name || 'Display', initPct / 100.0, (val, label) => {
                const pct = Math.round(val * 100);
                this._monEditTs.set(mid, Date.now());
                label.text = `${pct}%`;
                if (debounceId) {
                    GLib.source_remove(debounceId);
                    this._timers.delete(debounceId);
                }
                debounceId = this._addTimeout(75, () => {
                    debounceId = 0;
                    this._monEditTs.set(mid, Date.now());
                    this._dbusCall('SetMonitorProperty', '(ssi)', [mid, 'brightness', pct], err => {
                        if (err) this._setError(err);
                    });
                    return GLib.SOURCE_REMOVE;
                });
            });
            row.title.add_style_class_name('lg-rgb-header-label');
            row.valLabel.text = `${initPct}%`;
            let monOn = mon.power !== undefined ? Boolean(mon.power) : true;
            const pwrIcon = new St.Icon({icon_name: 'system-shutdown-symbolic', icon_size: 14});
            const pwrBtn = new St.Button({
                child: pwrIcon,
                style_class: 'button',
                can_focus: true,
                opacity: monOn ? 255 : 120,
            });
            const setMonOn = state => {
                monOn = Boolean(state);
                pwrBtn.opacity = monOn ? 255 : 120;
            };
            pwrBtn.connect('clicked', () => {
                setMonOn(!monOn);
                this._monEditTs.set(mid, Date.now());
                this._dbusCall('SetMonitorProperty', '(ssi)', [mid, 'power', monOn ? 1 : 0], err => {
                    if (err) this._setError(err);
                });
            });
            row.valLabel.get_parent().add_child(pwrBtn);
            this._dispSection.addMenuItem(row.item);
            this._monRows.set(mid, {row, setMonOn});
        }
    }

    _setPower(val) {
        this._power = Boolean(val);
        this._hsvPending = false;
        this._syncSlidersLocal();
        this._dbusCall('SetPower', '(b)', [this._power], err => this._setError(err));
    }

    _flushHSV() {
        this._fading = false;
        this._power = true;
        this._hexColor = hsvToHex(this._hue, this._saturation, this._brightness);
        this._hueRow.valLabel.text = `${Math.round(this._hue)} deg`;
        this._briRow.valLabel.text = `${Math.round(this._brightness * 100)}%`;
        this._satRow.valLabel.text = `${Math.round(this._saturation * 100)}%`;
        this._updateIndicatorDot();

        if (this._hsvInFlight) {
            this._hsvPending = true;
            return;
        }
        this._hsvInFlight = true;
        this._dbusCall('SetHSV', '(ddd)', [this._hue, this._saturation, this._brightness], err => {
            this._hsvInFlight = false;
            this._setError(err);
            if (this._hsvPending) {
                this._hsvPending = false;
                this._flushHSV();
            }
        });
    }

    _sendFade(enabled) {
        this._fading = Boolean(enabled);
        if (this._fading) this._power = true;
        this._syncSlidersLocal();
        this._dbusCall('SetFade', '(bdd)', [this._fading, this._period, this._brightness], err => {
            this._setError(err);
        });
    }

    _flushKbdHSV() {
        this._syncKbd = false;
        this._kbdPower = true;
        if (this._kbdHsvInFlight) {
            this._kbdHsvPending = true;
            return;
        }
        this._kbdHsvInFlight = true;
        this._dbusCall('SetKeyboardHSV', '(ddd)', [this._kbdHue, this._kbdSat, this._kbdBrightness], err => {
            this._kbdHsvInFlight = false;
            this._setError(err);
            if (this._kbdHsvPending) {
                this._kbdHsvPending = false;
                this._flushKbdHSV();
            }
        });
    }

    _flushKbdBrightness() {
        if (this._kbdBriInFlight) {
            this._kbdBriPending = true;
            return;
        }
        this._kbdBriInFlight = true;
        this._dbusCall('SetKeyboardBrightness', '(d)', [this._kbdBrightness], err => {
            this._kbdBriInFlight = false;
            this._setError(err);
            if (this._kbdBriPending) {
                this._kbdBriPending = false;
                this._flushKbdBrightness();
            }
        });
    }

    destroy() {
        if (this._stateSubId) {
            Gio.DBus.session.signal_unsubscribe(this._stateSubId);
            this._stateSubId = 0;
        }
        if (this._monSubId) {
            Gio.DBus.session.signal_unsubscribe(this._monSubId);
            this._monSubId = 0;
        }
        for (const id of this._timers) {
            GLib.source_remove(id);
        }
        this._timers.clear();
        super.destroy();
    }
});

export default class LGUltraGearRGBExtension extends Extension {
    enable() {
        this._indicator = new LGRGBIndicator();
        Main.panel.addToStatusArea(this.uuid, this._indicator);
    }

    disable() {
        if (this._indicator) {
            this._indicator.destroy();
            this._indicator = null;
        }
    }
}
