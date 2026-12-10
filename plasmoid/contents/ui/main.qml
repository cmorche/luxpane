/*
 * KDE Plasma 6 Applet: Single-Pane RGB, Keyboard, and Active Display Brightness Controls
 * Communicates with the com.local.LGUltraGearRGB session D-Bus service.
 */
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Window
import org.kde.plasma.plasmoid
import org.kde.plasma.core as PlasmaCore
import org.kde.plasma.components as PlasmaComponents
import org.kde.kirigami as Kirigami
import org.kde.plasma.plasma5support as Plasma5Support

PlasmoidItem {
    id: root

    // RGB & QMK Keyboard lighting state
    property bool hasLgRgb: true
    property bool powerOn: true
    property real hue: 190
    property real saturation: 1.0
    property real brightness: 1.0
    property bool fading: false
    property real period: 15.0
    property bool ambientOn: false
    property bool ambientAvailable: true
    property bool autoOffOnLock: true
    property string activeScene: ""
    property var scenes: [
        { id: "day", label: "Day" },
        { id: "night", label: "Night" },
        { id: "dark", label: "Dark" },
        { id: "focus", label: "Focus" }
    ]
    property var accessories: []
    property string hexColor: "00d9ff"

    property bool kbdPresent: false
    property string kbdName: "QMK Keyboard"
    property string kbdProtocol: ""
    property string kbdTarget: "external"
    property bool internalKbdPresent: false
    property bool lidOpen: true
    property bool kbdPower: true
    property bool syncKeyboard: false
    property real kbdHue: 190
    property real kbdSaturation: 1.0
    property real kbdBrightness: 0.7
    property int kbdEffect: 1
    property real kbdSpeed: 0.5
    property string errorMsg: ""

    // Active external displays list (brightness only)
    property var monitors: []
    property bool monDragActive: false
    property string monError: ""

    // Single-in-flight guards to prevent command pile-up during continuous slider drags
    property bool hsvInFlight: false
    property bool hsvPending: false
    property bool kbdHsvInFlight: false
    property bool kbdHsvPending: false
    property bool kbdBriInFlight: false
    property bool kbdBriPending: false
    property bool scrollBriInFlight: false
    property int scrollBriPending: 0
    property string scrollScreenHint: ""
    property var osdMonitors: []
    property string bridgeUrl: ""
    property string bridgeToken: ""
    property int cmdSeq: 0

    readonly property var qmkEffectsModel: [
        { id: 1,  label: "Solid Color" },
        { id: 2,  label: "Breathing" },
        { id: 7,  label: "Cycle All" },
        { id: 8,  label: "Cycle Left-Right" },
        { id: 9,  label: "Cycle Up-Down" },
        { id: 10, label: "Rainbow Chevron" },
        { id: 11, label: "Cycle Out-In" },
        { id: 13, label: "Jellybean Raindrops" },
        { id: 0,  label: "Off" }
    ]

    switchWidth: Kirigami.Units.gridUnit * 14
    switchHeight: Kirigami.Units.gridUnit * 14

    function logSat(s) {
        var clamped = Math.max(0.0, Math.min(1.0, s))
        return Math.log(1.0 + 20.0 * clamped) / Math.log(21.0)
    }

    function hsvColor(h, s, v) {
        return Qt.hsva((((h % 360) + 360) % 360) / 360.0, logSat(s), v, 1.0)
    }

    function colorHex(h, s, v) {
        var c = hsvColor(h, s, v)
        function toHex(x) {
            var n = Math.max(0, Math.min(255, Math.round(x * 255)))
            return (n < 16 ? "0" : "") + n.toString(16)
        }
        return toHex(c.r) + toHex(c.g) + toHex(c.b)
    }

    function quoteShellArg(str) {
        return "'" + String(str).replace(/'/g, "'\\''") + "'"
    }

    Plasma5Support.DataSource {
        id: exec
        engine: "executable"
        connectedSources: []

        onNewData: function(sourceName, data) {
            var stdout = (data["stdout"] || "").trim()
            var stderr = (data["stderr"] || "").trim()
            disconnectSource(sourceName)

            if (sourceName.indexOf("local_bridge.json") !== -1) {
                if (stdout.length > 0) {
                    try {
                        var bc = JSON.parse(stdout)
                        if (bc && bc.url && bc.token) {
                            root.bridgeUrl = bc.url
                            root.bridgeToken = bc.token
                        }
                    } catch (e) {}
                }
                return
            }

            if (sourceName.indexOf("GetStateJson") !== -1 && stdout.length > 0) {
                try {
                    var wrapper = JSON.parse(stdout)
                    root.applyStatePayload(wrapper.data[0])
                } catch (e) {
                    root.errorMsg = "Daemon state parse error"
                }
                return
            }

            if (sourceName.indexOf("GetAllMonitorsJson") !== -1 && stdout.length > 0) {
                try {
                    var mw = JSON.parse(stdout)
                    root.applyMonitorsPayload(mw.data[0])
                } catch (e) {
                    root.monError = "Monitor list parse error"
                }
                return
            }

            if (sourceName.indexOf("AdjustMonitorsBrightness") !== -1 || sourceName.indexOf("AdjustAllMonitorsBrightness") !== -1) {
                var sData = ""
                if (stdout.length > 0) {
                    try { sData = JSON.parse(stdout).data[0] } catch (e) {}
                }
                root.handleRpcReply("AdjustMonitorsBrightness", sData, stderr)
                return
            }

            var methodTag = ""
            if (sourceName.indexOf("SetMonitorProperty") !== -1) methodTag = "SetMonitorProperty"
            else if (sourceName.indexOf("SetHSV ") !== -1) methodTag = "SetHSV"
            else if (sourceName.indexOf("SetKeyboardHSV") !== -1) methodTag = "SetKeyboardHSV"
            else if (sourceName.indexOf("SetKeyboardBrightness") !== -1) methodTag = "SetKeyboardBrightness"

            var outData = ""
            if (stderr.length === 0 && stdout.length > 0 && sourceName.indexOf("busctl") !== -1) {
                try {
                    var res = JSON.parse(stdout)
                    outData = (res.data && res.data[0]) ? res.data[0] : ""
                } catch (e) {}
            }
            root.handleRpcReply(methodTag, outData, stderr)
        }

        function run(cmd) {
            root.cmdSeq += 1
            connectSource(cmd + " # " + root.cmdSeq)
        }
    }

    function applyStatePayload(rawJson) {
        try {
            var st = JSON.parse(rawJson)
            root.hasLgRgb = st.has_lg_rgb !== false
            root.kbdPresent = !!st.kbd_present
            if (st.kbd_name) root.kbdName = st.kbd_name
            root.kbdProtocol = st.kbd_protocol || ""
            root.kbdTarget = st.kbd_target || "external"
            root.internalKbdPresent = !!st.internal_kbd_present
            root.lidOpen = st.lid_open !== false

            if (!root.hsvInFlight && !root.hsvPending) {
                root.powerOn = st.power
                root.hue = st.hue
                root.saturation = st.saturation
                root.brightness = st.brightness
                root.fading = st.fading
                root.period = st.period
                root.ambientOn = !!st.ambient
                root.ambientAvailable = st.ambient_available !== false
                root.autoOffOnLock = st.auto_off_on_lock !== false
                root.activeScene = st.active_scene || ""
                if (st.scenes && st.scenes.length > 0) root.scenes = st.scenes
                if (st.accessories) root.accessories = st.accessories
                root.hexColor = st.hex || root.colorHex(st.hue, st.saturation, st.brightness)
            }
            if (!root.kbdHsvInFlight && !root.kbdHsvPending) {
                root.kbdPower = st.kbd_power !== undefined ? !!st.kbd_power : true
                root.syncKeyboard = !!st.sync_keyboard
                if (st.kbd_hue !== undefined) root.kbdHue = st.kbd_hue
                if (st.kbd_saturation !== undefined) root.kbdSaturation = st.kbd_saturation
                root.kbdEffect = st.kbd_effect !== undefined ? st.kbd_effect : 1
                root.kbdSpeed = st.kbd_speed !== undefined ? st.kbd_speed : 0.5
            }
            if (st.kbd_brightness !== undefined && !root.kbdBriInFlight && !root.kbdBriPending) {
                root.kbdBrightness = st.kbd_brightness
            }
            root.errorMsg = st.error || ""
        } catch (e) {
            root.errorMsg = "Daemon state parse error"
        }
    }

    function applyMonitorsPayload(rawJson) {
        if (!root.monDragActive) {
            try {
                root.monitors = JSON.parse(rawJson)
            } catch (e) {
                root.monError = "Monitor list parse error"
            }
        }
    }

    function handleRpcReply(method, dataStr, errStr) {
        if (method === "GetStateJson") {
            if (dataStr && dataStr.length > 0) root.applyStatePayload(dataStr)
            return
        }
        if (method === "GetAllMonitorsJson") {
            if (dataStr && dataStr.length > 0) root.applyMonitorsPayload(dataStr)
            return
        }
        if (method === "AdjustMonitorsBrightness" || method === "AdjustAllMonitorsBrightness") {
            root.scrollBriInFlight = false
            if (!root.monDragActive && dataStr && dataStr.length > 0) {
                try {
                    var sp = JSON.parse(dataStr)
                    if (sp && sp.monitors && sp.monitors.length > 0) {
                        root.monitors = sp.monitors
                        root.showMultiDisplayOsd(sp.monitors)
                    }
                } catch (e) {}
            }
            if (root.scrollBriPending !== 0) {
                scrollFlushTimer.restart()
            }
            return
        }

        var msg = (errStr && errStr.length > 0) ? errStr : (dataStr || "")
        if (method === "SetMonitorProperty") {
            root.monError = msg
        } else {
            root.errorMsg = msg
        }

        if (method === "SetHSV") {
            root.hsvInFlight = false
            if (root.hsvPending) {
                root.hsvPending = false
                root.flushHSV()
            }
        } else if (method === "SetKeyboardHSV") {
            root.kbdHsvInFlight = false
            if (root.kbdHsvPending) {
                root.kbdHsvPending = false
                root.flushKeyboardHSV()
            }
        } else if (method === "SetKeyboardBrightness") {
            root.kbdBriInFlight = false
            if (root.kbdBriPending) {
                root.kbdBriPending = false
                root.flushKeyboardBrightness()
            }
        }
    }

    function loadBridgeConfig() {
        exec.run("cat \"$HOME/.config/luxpane/local_bridge.json\" 2>/dev/null || true")
    }

    function dbusCall(methodAndArgs) {
        exec.run("busctl --user -j call -- com.local.LGUltraGearRGB /com/local/LGUltraGearRGB com.local.LGUltraGearRGB " + methodAndArgs)
    }

    function rpcCall(method, args, fallbackBusctl) {
        if (!root.bridgeUrl || !root.bridgeToken) {
            dbusCall(fallbackBusctl)
            return
        }
        var xhr = new XMLHttpRequest()
        xhr.open("POST", root.bridgeUrl, true)
        xhr.setRequestHeader("Content-Type", "application/json")
        xhr.setRequestHeader("X-LuxPane-Token", root.bridgeToken)
        xhr.onreadystatechange = function() {
            if (xhr.readyState !== XMLHttpRequest.DONE) return
            if (xhr.status === 200) {
                try {
                    var payload = JSON.parse(xhr.responseText)
                    root.handleRpcReply(method, payload.data || "", payload.error || "")
                } catch (e) {
                    root.handleRpcReply(method, "", "Bridge JSON parse error")
                }
            } else {
                // Daemon restarted or port changed: refresh bridge config and fall back seamlessly
                root.bridgeUrl = ""
                root.bridgeToken = ""
                root.loadBridgeConfig()
                dbusCall(fallbackBusctl)
            }
        }
        xhr.send(JSON.stringify({ method: method, args: args }))
    }

    function refreshState() {
        rpcCall("GetStateJson", [], "GetStateJson")
    }

    function refreshMonitors(force) {
        rpcCall("GetAllMonitorsJson", [!!force], "GetAllMonitorsJson b " + (force ? "true" : "false"))
    }

    function queueMonitorScrollDelta(stepPct, screenHint) {
        root.scrollBriPending += stepPct
        if (screenHint !== undefined) {
            root.scrollScreenHint = screenHint
        }
        if (!root.scrollBriInFlight && !scrollFlushTimer.running) {
            scrollFlushTimer.restart()
        }
    }

    function shortDisplayName(rawName) {
        var s = String(rawName || "Display")
        s = s.replace(/GIGA-BYTE TECHNOLOGY CO\.,?\s*LTD\.?\s*/i, "Gigabyte ")
        s = s.replace(/LG Electronics\s+LG\s+/i, "LG ")
        s = s.replace(/LG Electronics\s+/i, "LG ")
        s = s.replace(/\s*\(\d+\.\d+\.\d+\.\d+\)\s*$/, "")
        return s.trim() || "Display"
    }

    function showMultiDisplayOsd(monList) {
        if (!monList || monList.length === 0) return
        root.osdMonitors = monList
        try {
            var scr = compactMouse.Screen || Screen
            if (scr && scr.width > 0) {
                var w = osdDialog.width > 0 ? osdDialog.width : (Kirigami.Units.gridUnit * 19 + Kirigami.Units.largeSpacing * 2)
                var h = osdDialog.height > 0 ? osdDialog.height : (Kirigami.Units.gridUnit * (3 + monList.length * 2.2))
                osdDialog.x = (scr.virtualX || 0) + Math.round((scr.width - w) / 2)
                osdDialog.y = (scr.virtualY || 0) + Math.round(scr.height - h - Kirigami.Units.gridUnit * 5)
            }
        } catch (e) {}
        if (!osdDialog.visible) {
            osdDialog.visible = true
        }
        osdHideTimer.restart()
    }

    function flushMonitorScrollDelta() {
        if (root.scrollBriInFlight || root.scrollBriPending === 0) {
            return
        }
        var delta = root.scrollBriPending
        root.scrollBriPending = 0
        root.scrollBriInFlight = true
        var hint = root.scrollScreenHint || ""
        // Pass show_osd=false so our sleek multi-display PlasmaCore.Dialog OSD renders without fighting KDE's generic OSD
        rpcCall("AdjustMonitorsBrightness", [delta, false, hint], "AdjustMonitorsBrightness ibs " + delta + " false " + quoteShellArg(hint))
    }

    function sendPower(val) {
        root.powerOn = val
        root.hsvPending = false
        rpcCall("SetPower", [!!val], "SetPower b " + (val ? "true" : "false"))
    }

    function flushHSV() {
        root.fading = false
        root.powerOn = true
        root.hexColor = colorHex(root.hue, root.saturation, root.brightness)
        if (root.hsvInFlight) {
            root.hsvPending = true
            return
        }
        root.hsvInFlight = true
        rpcCall("SetHSV", [Number(root.hue), Number(root.saturation), Number(root.brightness)], "SetHSV ddd " + root.hue.toFixed(1) + " " + root.saturation.toFixed(3) + " " + root.brightness.toFixed(3))
    }

    function sendFade(enabled) {
        root.fading = enabled
        root.hsvPending = false
        if (enabled) root.powerOn = true
        rpcCall("SetFade", [!!enabled, Number(root.period), Number(root.brightness)], "SetFade bdd " + (enabled ? "true" : "false") + " " + root.period.toFixed(1) + " " + root.brightness.toFixed(3))
    }

    function sendKeyboardPower(enabled) {
        root.kbdPower = enabled
        rpcCall("SetKeyboardPower", [!!enabled], "SetKeyboardPower b " + (enabled ? "true" : "false"))
    }

    function sendKeyboardTarget(target) {
        root.kbdTarget = target
        rpcCall("SetKeyboardTarget", [String(target)], "SetKeyboardTarget s " + quoteShellArg(target))
    }

    function openSettingsGui() {
        root.cmdSeq += 1
        exec.connectSource("sh -c 'luxpane-settings >/dev/null 2>&1 & # " + root.cmdSeq + "'")
    }

    function sendKeyboardSync(enabled) {
        root.syncKeyboard = enabled
        rpcCall("SetKeyboardSync", [!!enabled], "SetKeyboardSync b " + (enabled ? "true" : "false"))
    }

    function flushKeyboardHSV() {
        root.syncKeyboard = false
        root.kbdPower = true
        if (root.kbdHsvInFlight) {
            root.kbdHsvPending = true
            return
        }
        root.kbdHsvInFlight = true
        rpcCall("SetKeyboardHSV", [Number(root.kbdHue), Number(root.kbdSaturation), Number(root.kbdBrightness)], "SetKeyboardHSV ddd " + root.kbdHue.toFixed(1) + " " + root.kbdSaturation.toFixed(3) + " " + root.kbdBrightness.toFixed(3))
    }

    function flushKeyboardBrightness() {
        if (root.kbdBriInFlight) {
            root.kbdBriPending = true
            return
        }
        root.kbdBriInFlight = true
        rpcCall("SetKeyboardBrightness", [Number(root.kbdBrightness)], "SetKeyboardBrightness d " + root.kbdBrightness.toFixed(3))
    }

    function sendKeyboardEffect(effId, spd) {
        root.kbdEffect = effId
        root.kbdSpeed = spd
        rpcCall("SetKeyboardEffect", [Math.round(effId), Number(spd)], "SetKeyboardEffect id " + Math.round(effId) + " " + spd.toFixed(3))
    }

    function saveKeyboardEeprom() {
        rpcCall("SaveKeyboardEEPROM", [], "SaveKeyboardEEPROM")
    }

    function sendDisplayBrightness(monId, pct) {
        root.monError = ""
        rpcCall("SetMonitorProperty", [String(monId), "brightness", Math.round(pct)], "SetMonitorProperty ssi " + quoteShellArg(monId) + " 'brightness' " + Math.round(pct))
    }

    function sendDisplayPower(monId, isOn) {
        root.monError = ""
        rpcCall("SetMonitorProperty", [String(monId), "power", isOn ? 1 : 0], "SetMonitorProperty ssi " + quoteShellArg(monId) + " 'power' " + (isOn ? 1 : 0))
    }

    function sendAmbient(enabled) {
        root.ambientOn = enabled
        if (enabled) root.fading = false
        rpcCall("SetAmbient", [!!enabled], "SetAmbient b " + (enabled ? "true" : "false"))
    }

    function sendAutoOffOnLock(enabled) {
        root.autoOffOnLock = enabled
        rpcCall("SetAutoOffOnLock", [!!enabled], "SetAutoOffOnLock b " + (enabled ? "true" : "false"))
    }

    function applyScene(sceneId) {
        root.activeScene = sceneId
        rpcCall("ApplyScene", [String(sceneId)], "ApplyScene s " + quoteShellArg(sceneId))
        asyncMonFetchTimer.restart()
        sceneRefreshTimer.restart()
    }

    function sendAccessoryPower(accId, enabled) {
        rpcCall("SetAccessoryPower", [String(accId), !!enabled], "SetAccessoryPower sb " + quoteShellArg(accId) + " " + (enabled ? "true" : "false"))
    }

    function sendAccessorySync(accId, sync) {
        rpcCall("SetAccessorySync", [String(accId), !!sync], "SetAccessorySync sb " + quoteShellArg(accId) + " " + (sync ? "true" : "false"))
    }

    function sendAccessoryBrightness(accId, bri) {
        rpcCall("SetAccessoryBrightness", [String(accId), Number(bri)], "SetAccessoryBrightness sd " + quoteShellArg(accId) + " " + bri.toFixed(3))
    }

    function sendAccessoryHSV(accId, h, s, b) {
        rpcCall("SetAccessoryHSV", [String(accId), Number(h), Number(s), Number(b)], "SetAccessoryHSV sddd " + quoteShellArg(accId) + " " + h.toFixed(1) + " " + s.toFixed(3) + " " + b.toFixed(3))
    }

    function sendAccessoryFade(accId, enabled) {
        rpcCall("SetAccessoryFade", [String(accId), !!enabled], "SetAccessoryFade sb " + quoteShellArg(accId) + " " + (enabled ? "true" : "false"))
    }

    Timer {
        id: sceneRefreshTimer
        interval: 250
        repeat: false
        onTriggered: {
            root.refreshState()
            root.refreshMonitors(false)
        }
    }

    // Unified watchdog timer to clear stuck in-flight flags if a D-Bus call times out
    Timer {
        interval: 1000
        repeat: false
        running: root.hsvInFlight || root.kbdHsvInFlight || root.kbdBriInFlight
        onTriggered: {
            if (root.hsvInFlight) {
                root.hsvInFlight = false
                if (root.hsvPending) {
                    root.hsvPending = false
                    root.flushHSV()
                }
            }
            if (root.kbdHsvInFlight) {
                root.kbdHsvInFlight = false
                if (root.kbdHsvPending) {
                    root.kbdHsvPending = false
                    root.flushKeyboardHSV()
                }
            }
            if (root.kbdBriInFlight) {
                root.kbdBriInFlight = false
                if (root.kbdBriPending) {
                    root.kbdBriPending = false
                    root.flushKeyboardBrightness()
                }
            }
        }
    }

    // Follow-up reads at 750 ms and 1800 ms after opening popup so late-enumerated DP-MST
    // displays (e.g., Gigabyte M27QA) and slow ddcutil probes always populate the list.
    Timer {
        id: asyncMonFetchTimer
        interval: 750
        repeat: false
        onTriggered: root.refreshMonitors(false)
    }

    Timer {
        id: asyncMonFetchTimer2
        interval: 1800
        repeat: false
        onTriggered: root.refreshMonitors(false)
    }

    Timer {
        id: scrollFlushTimer
        interval: 28
        repeat: false
        onTriggered: root.flushMonitorScrollDelta()
    }

    Timer {
        id: osdHideTimer
        interval: 1500
        repeat: false
        onTriggered: osdDialog.visible = false
    }

    PlasmaCore.Dialog {
        id: osdDialog
        visible: false
        type: PlasmaCore.Dialog.OnScreenDisplay
        location: PlasmaCore.Types.Floating
        outputOnly: true
        flags: Qt.WindowDoesNotAcceptFocus | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.ToolTip

        mainItem: Item {
            implicitWidth: Kirigami.Units.gridUnit * 19
            implicitHeight: osdCol.implicitHeight + Kirigami.Units.largeSpacing * 2

            ColumnLayout {
                id: osdCol
                anchors.fill: parent
                anchors.margins: Kirigami.Units.largeSpacing
                spacing: Kirigami.Units.smallSpacing * 1.5

                RowLayout {
                    Layout.fillWidth: true
                    spacing: Kirigami.Units.smallSpacing
                    Kirigami.Icon {
                        source: "video-display-brightness"
                        implicitWidth: Kirigami.Units.iconSizes.smallMedium
                        implicitHeight: Kirigami.Units.iconSizes.smallMedium
                    }
                    PlasmaComponents.Label {
                        text: root.osdMonitors.length > 1 ? "Display Brightness" : root.shortDisplayName(root.osdMonitors.length === 1 ? root.osdMonitors[0].name : "Display")
                        font.bold: true
                        Layout.fillWidth: true
                    }
                    PlasmaComponents.Label {
                        visible: root.osdMonitors.length > 1
                        text: root.osdMonitors.length + " displays"
                        font.pointSize: Kirigami.Theme.smallFont.pointSize
                        opacity: 0.65
                    }
                }

                Repeater {
                    model: root.osdMonitors
                    delegate: ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 4
                        property int pct: Math.max(0, Math.min(100, modelData.brightness !== undefined ? modelData.brightness : 0))

                        RowLayout {
                            Layout.fillWidth: true
                            PlasmaComponents.Label {
                                text: root.shortDisplayName(modelData.name)
                                font.pointSize: Kirigami.Theme.smallFont.pointSize
                                elide: Text.ElideRight
                                opacity: 0.9
                                Layout.fillWidth: true
                            }
                            PlasmaComponents.Label {
                                text: pct + "%"
                                font.bold: true
                                font.pointSize: Kirigami.Theme.smallFont.pointSize
                                Layout.preferredWidth: Kirigami.Units.gridUnit * 2.4
                                horizontalAlignment: Text.AlignRight
                            }
                        }

                        Rectangle {
                            Layout.fillWidth: true
                            height: 7
                            radius: 3.5
                            color: Qt.rgba(Kirigami.Theme.textColor.r, Kirigami.Theme.textColor.g, Kirigami.Theme.textColor.b, 0.16)

                            Rectangle {
                                anchors.left: parent.left
                                anchors.top: parent.top
                                anchors.bottom: parent.bottom
                                width: Math.max(pct > 0 ? 7 : 0, parent.width * (pct / 100.0))
                                radius: 3.5
                                color: Kirigami.Theme.highlightColor
                                Behavior on width {
                                    NumberAnimation { duration: 80; easing.type: Easing.OutCubic }
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    Timer {
        id: fadePollTimer
        interval: 1000
        repeat: true
        running: root.expanded && (root.fading || root.ambientOn) && !root.hsvInFlight
        onTriggered: root.refreshState()
    }

    onExpandedChanged: function() {
        if (root.expanded) {
            if (!root.bridgeUrl) root.loadBridgeConfig()
            refreshState()
            refreshMonitors(true)
            asyncMonFetchTimer.restart()
            asyncMonFetchTimer2.restart()
        }
    }

    Component.onCompleted: {
        loadBridgeConfig()
        refreshState()
        refreshMonitors(false)
    }

    toolTipMainText: "Display & RGB Controls"
    toolTipSubText: root.powerOn
        ? (root.fading ? "Spectrum Fade (" + Math.round(root.brightness * 100) + "%)" : "#" + root.hexColor + " (" + Math.round(root.brightness * 100) + "%)")
        : "RGB Off"

    compactRepresentation: MouseArea {
        id: compactMouse
        acceptedButtons: Qt.LeftButton | Qt.MiddleButton
        property real wheelAccum: 0.0

        Timer {
            id: wheelResetTimer
            interval: 600
            repeat: false
            onTriggered: compactMouse.wheelAccum = 0.0
        }

        WheelHandler {
            id: compactWheelHandler
            orientation: Qt.Vertical | Qt.Horizontal
            acceptedButtons: Qt.NoButton
            acceptedDevices: PointerDevice.Mouse | PointerDevice.TouchPad
            onWheel: function(wheel) {
                var raw = 0.0
                if (wheel.angleDelta.y !== 0 || wheel.angleDelta.x !== 0) {
                    raw = (wheel.angleDelta.y !== 0 ? wheel.angleDelta.y : -wheel.angleDelta.x)
                } else if (wheel.pixelDelta.y !== 0 || wheel.pixelDelta.x !== 0) {
                    raw = (wheel.pixelDelta.y !== 0 ? wheel.pixelDelta.y : -wheel.pixelDelta.x) * 8.0
                }
                if (wheel.inverted) {
                    raw = -raw
                }
                // 120 angleDelta = 1 mouse detent = 5% brightness (24 units = 1% smooth trackpad step)
                compactMouse.wheelAccum += raw
                var stepPct = Math.trunc(compactMouse.wheelAccum / 24.0)
                if (stepPct !== 0) {
                    compactMouse.wheelAccum -= (stepPct * 24.0)
                    var hint = ""
                    try {
                        if (compactMouse.Screen) {
                            hint = (compactMouse.Screen.model || "") + "|" + (compactMouse.Screen.name || "") + "|" + (compactMouse.Screen.serialNumber || "")
                        }
                    } catch (e) {}
                    root.queueMonitorScrollDelta(stepPct, hint)
                }
                wheelResetTimer.restart()
                wheel.accepted = true
            }
        }

        onClicked: function(mouse) {
            if (mouse.button === Qt.MiddleButton) {
                root.sendPower(!root.powerOn)
            } else {
                root.expanded = !root.expanded
            }
        }

        Item {
            anchors.centerIn: parent
            width: Math.min(parent.width, parent.height)
            height: width

            Kirigami.Icon {
                anchors.fill: parent
                anchors.margins: 2
                source: "preferences-desktop-color"
                opacity: root.powerOn ? 1.0 : 0.4
            }

            Rectangle {
                width: Math.max(8, parent.width * 0.36)
                height: width
                radius: width / 2
                anchors.right: parent.right
                anchors.bottom: parent.bottom
                anchors.margins: 1
                color: root.powerOn ? root.hsvColor(root.hue, root.saturation, Math.max(0.25, root.brightness)) : "#555555"
                border.color: Kirigami.Theme.backgroundColor
                border.width: 1.5
            }
        }
    }

    fullRepresentation: Item {
        implicitWidth: Kirigami.Units.gridUnit * 19
        implicitHeight: mainCol.implicitHeight + Kirigami.Units.largeSpacing * 2
        Layout.preferredWidth: implicitWidth
        Layout.preferredHeight: implicitHeight
        Layout.minimumWidth: Kirigami.Units.gridUnit * 17
        Layout.minimumHeight: implicitHeight

        ColumnLayout {
            id: mainCol
            anchors.top: parent.top
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.margins: Kirigami.Units.largeSpacing
            spacing: Kirigami.Units.smallSpacing

            // ===================== SCENE PRESETS =====================
            RowLayout {
                Layout.fillWidth: true
                spacing: 4
                Repeater {
                    model: root.scenes
                    delegate: PlasmaComponents.Button {
                        Layout.fillWidth: true
                        text: modelData.label
                        highlighted: root.activeScene === modelData.id
                        onClicked: root.applyScene(modelData.id)
                    }
                }
            }

            // ===================== SECTION 1: RGB LIGHTING =====================
            RowLayout {
                Layout.fillWidth: true
                Rectangle {
                    width: 18
                    height: 18
                    radius: 9
                    color: root.powerOn ? root.hsvColor(root.hue, root.saturation, root.brightness) : "#444444"
                    border.color: Kirigami.Theme.disabledTextColor
                    border.width: 1
                }
                PlasmaComponents.Label {
                    text: root.hasLgRgb ? "Hexagon RGB" : root.kbdName
                    font.bold: true
                    Layout.fillWidth: true
                }
                PlasmaComponents.Switch {
                    checked: root.powerOn
                    onToggled: root.sendPower(checked)
                }
            }

            RowLayout {
                Layout.fillWidth: true
                PlasmaComponents.Label {
                    text: root.powerOn ? ("#" + root.hexColor.toUpperCase()) : "OFF"
                    font.family: "monospace"
                    opacity: 0.8
                }
                Item { Layout.fillWidth: true }
                PlasmaComponents.Label {
                    text: "Hue " + Math.round(root.hue) + " deg  |  " + Math.round(root.brightness * 100) + "%"
                    opacity: 0.8
                }
            }

            PlasmaComponents.Label {
                text: "Color"
                font.pointSize: Kirigami.Theme.smallFont.pointSize
                opacity: 0.75
            }

            Item {
                Layout.fillWidth: true
                height: 26

                Rectangle {
                    anchors.verticalCenter: parent.verticalCenter
                    anchors.left: parent.left
                    anchors.right: parent.right
                    height: 10
                    radius: 5
                    gradient: Gradient {
                        orientation: Gradient.Horizontal
                        GradientStop { position: 0.00; color: "#ff0000" }
                        GradientStop { position: 0.17; color: "#ffff00" }
                        GradientStop { position: 0.33; color: "#00ff00" }
                        GradientStop { position: 0.50; color: "#00ffff" }
                        GradientStop { position: 0.67; color: "#0000ff" }
                        GradientStop { position: 0.83; color: "#ff00ff" }
                        GradientStop { position: 1.00; color: "#ff0000" }
                    }
                }

                PlasmaComponents.Slider {
                    id: hueSlider
                    anchors.fill: parent
                    from: 0
                    to: 359
                    Binding {
                        target: hueSlider
                        property: "value"
                        value: root.hue
                        when: !hueSlider.pressed
                    }
                    onMoved: {
                        root.hue = value
                        root.flushHSV()
                    }
                }
            }

            RowLayout {
                Layout.fillWidth: true
                visible: root.hasLgRgb
                PlasmaComponents.Label {
                    text: "Monitor RGB Brightness"
                    font.pointSize: Kirigami.Theme.smallFont.pointSize
                    opacity: 0.75
                }
                Item { Layout.fillWidth: true }
                PlasmaComponents.Label {
                    text: Math.round(root.brightness * 100) + "%"
                    font.pointSize: Kirigami.Theme.smallFont.pointSize
                    opacity: 0.75
                }
            }

            PlasmaComponents.Slider {
                id: briSlider
                Layout.fillWidth: true
                visible: root.hasLgRgb
                from: 0.02
                to: 1.0
                stepSize: 0.01
                Binding {
                    target: briSlider
                    property: "value"
                    value: root.brightness
                    when: !briSlider.pressed
                }
                onMoved: {
                    root.brightness = value
                    if (root.fading) {
                        root.sendFade(true)
                    } else {
                        root.flushHSV()
                    }
                }
            }

            RowLayout {
                Layout.fillWidth: true
                PlasmaComponents.Label {
                    text: "Saturation"
                    font.pointSize: Kirigami.Theme.smallFont.pointSize
                    opacity: 0.75
                }
                Item { Layout.fillWidth: true }
                PlasmaComponents.Label {
                    text: Math.round(root.saturation * 100) + "%"
                    font.pointSize: Kirigami.Theme.smallFont.pointSize
                    opacity: 0.75
                }
            }

            PlasmaComponents.Slider {
                id: satSlider
                Layout.fillWidth: true
                from: 0.0
                to: 1.0
                stepSize: 0.01
                Binding {
                    target: satSlider
                    property: "value"
                    value: root.saturation
                    when: !satSlider.pressed
                }
                onMoved: {
                    root.saturation = value
                    root.flushHSV()
                }
            }

            RowLayout {
                Layout.fillWidth: true
                spacing: Kirigami.Units.smallSpacing
                Repeater {
                    model: [
                        { h: 0,   s: 0.0, c: "#ffffff" },
                        { h: 0,   s: 1.0, c: "#ff2020" },
                        { h: 30,  s: 1.0, c: "#ff8000" },
                        { h: 120, s: 1.0, c: "#00e040" },
                        { h: 190, s: 1.0, c: "#00d9ff" },
                        { h: 230, s: 1.0, c: "#2050ff" },
                        { h: 280, s: 1.0, c: "#a020ff" },
                        { h: 330, s: 1.0, c: "#ff0060" }
                    ]
                    delegate: Rectangle {
                        Layout.fillWidth: true
                        height: 20
                        radius: 4
                        color: modelData.c
                        border.color: Kirigami.Theme.disabledTextColor
                        border.width: 1
                        MouseArea {
                            anchors.fill: parent
                            cursorShape: Qt.PointingHandCursor
                            onClicked: {
                                root.hue = modelData.h
                                root.saturation = modelData.s
                                root.flushHSV()
                            }
                        }
                    }
                }
            }

            RowLayout {
                Layout.fillWidth: true
                PlasmaComponents.Label {
                    text: "Spectrum Fade"
                    Layout.fillWidth: true
                }
                PlasmaComponents.Switch {
                    checked: root.fading
                    onToggled: root.sendFade(checked)
                }
            }

            RowLayout {
                Layout.fillWidth: true
                visible: root.fading
                PlasmaComponents.Label {
                    text: "Cycle (" + Math.round(root.period) + "s)"
                    font.pointSize: Kirigami.Theme.smallFont.pointSize
                    opacity: 0.75
                }
                PlasmaComponents.Slider {
                    id: periodSlider
                    Layout.fillWidth: true
                    from: 5
                    to: 60
                    stepSize: 1
                    Binding {
                        target: periodSlider
                        property: "value"
                        value: root.period
                        when: !periodSlider.pressed
                    }
                    onMoved: {
                        root.period = value
                        root.sendFade(true)
                    }
                }
            }

            RowLayout {
                Layout.fillWidth: true
                visible: root.ambientAvailable
                PlasmaComponents.Label {
                    text: "Ambient Mode (Screen)"
                    Layout.fillWidth: true
                }
                PlasmaComponents.Switch {
                    checked: root.ambientOn
                    onToggled: root.sendAmbient(checked)
                }
            }

            // ===================== SECTION 2: INDEPENDENT QMK / LAPTOP KEYBOARD =====================
            Kirigami.Separator {
                Layout.fillWidth: true
                visible: root.kbdPresent || root.internalKbdPresent
            }

            RowLayout {
                Layout.fillWidth: true
                visible: root.kbdPresent || root.internalKbdPresent
                Rectangle {
                    width: 14
                    height: 14
                    radius: 7
                    color: root.kbdPower
                        ? root.hsvColor(root.syncKeyboard ? root.hue : root.kbdHue, root.syncKeyboard ? root.saturation : root.kbdSaturation, Math.max(0.2, root.kbdBrightness))
                        : "#444444"
                    border.color: Kirigami.Theme.disabledTextColor
                    border.width: 1
                }
                PlasmaComponents.Label {
                    text: root.kbdTarget === "internal"
                        ? ("Laptop Keyboard" + (root.lidOpen ? "" : " (Lid Closed)"))
                        : (root.kbdPresent ? root.kbdName : "Laptop Keyboard")
                    font.bold: true
                    elide: Text.ElideRight
                    Layout.fillWidth: true
                }
                PlasmaComponents.Switch {
                    checked: root.kbdPower
                    onToggled: root.sendKeyboardPower(checked)
                }
            }

            RowLayout {
                Layout.fillWidth: true
                visible: root.internalKbdPresent && root.kbdPower
                PlasmaComponents.Label {
                    text: "Target"
                    font.pointSize: Kirigami.Theme.smallFont.pointSize
                    opacity: 0.75
                }
                PlasmaComponents.ComboBox {
                    Layout.fillWidth: true
                    Layout.preferredWidth: Kirigami.Units.gridUnit * 10
                    model: ["External QMK", "Internal (Lid Open)", "Both"]
                    currentIndex: root.kbdTarget === "internal" ? 1 : (root.kbdTarget === "both" ? 2 : 0)
                    onActivated: function(idx) {
                        var t = idx === 1 ? "internal" : (idx === 2 ? "both" : "external")
                        root.sendKeyboardTarget(t)
                    }
                }
            }

            RowLayout {
                Layout.fillWidth: true
                visible: root.kbdPresent && root.kbdPower
                PlasmaComponents.Label {
                    text: "Sync Color with Display"
                    font.pointSize: Kirigami.Theme.smallFont.pointSize
                    Layout.fillWidth: true
                }
                PlasmaComponents.Switch {
                    checked: root.syncKeyboard
                    onToggled: root.sendKeyboardSync(checked)
                }
            }

            // Independent Keyboard Color (Hue) slider when not synced
            Item {
                Layout.fillWidth: true
                height: 24
                visible: root.kbdPresent && root.kbdPower && !root.syncKeyboard && root.kbdEffect === 1

                Rectangle {
                    anchors.verticalCenter: parent.verticalCenter
                    anchors.left: parent.left
                    anchors.right: parent.right
                    height: 8
                    radius: 4
                    gradient: Gradient {
                        orientation: Gradient.Horizontal
                        GradientStop { position: 0.00; color: "#ff0000" }
                        GradientStop { position: 0.17; color: "#ffff00" }
                        GradientStop { position: 0.33; color: "#00ff00" }
                        GradientStop { position: 0.50; color: "#00ffff" }
                        GradientStop { position: 0.67; color: "#0000ff" }
                        GradientStop { position: 0.83; color: "#ff00ff" }
                        GradientStop { position: 1.00; color: "#ff0000" }
                    }
                }

                PlasmaComponents.Slider {
                    id: kbdHueSlider
                    anchors.fill: parent
                    from: 0
                    to: 359
                    Binding {
                        target: kbdHueSlider
                        property: "value"
                        value: root.kbdHue
                        when: !kbdHueSlider.pressed
                    }
                    onMoved: {
                        root.kbdHue = value
                        root.flushKeyboardHSV()
                    }
                }
            }

            RowLayout {
                Layout.fillWidth: true
                visible: root.kbdPresent && root.kbdPower
                PlasmaComponents.Label {
                    text: "Keyboard Brightness"
                    font.pointSize: Kirigami.Theme.smallFont.pointSize
                    opacity: 0.75
                }
                Item { Layout.fillWidth: true }
                PlasmaComponents.Label {
                    text: Math.round(root.kbdBrightness * 100) + "%"
                    font.pointSize: Kirigami.Theme.smallFont.pointSize
                    opacity: 0.75
                }
            }

            PlasmaComponents.Slider {
                id: kbdBriSlider
                Layout.fillWidth: true
                visible: root.kbdPresent && root.kbdPower
                from: 0.0
                to: 1.0
                stepSize: 0.01
                Binding {
                    target: kbdBriSlider
                    property: "value"
                    value: root.kbdBrightness
                    when: !kbdBriSlider.pressed
                }
                onMoved: {
                    root.kbdBrightness = value
                    root.flushKeyboardBrightness()
                }
            }

            RowLayout {
                Layout.fillWidth: true
                visible: root.kbdPresent && root.kbdPower && !root.syncKeyboard
                PlasmaComponents.Label {
                    text: "QMK Effect"
                    font.pointSize: Kirigami.Theme.smallFont.pointSize
                    opacity: 0.75
                }
                PlasmaComponents.ComboBox {
                    id: kbdEffectCombo
                    Layout.fillWidth: true
                    Layout.preferredWidth: Kirigami.Units.gridUnit * 10
                    textRole: "label"
                    model: root.qmkEffectsModel
                    currentIndex: {
                        for (var i = 0; i < root.qmkEffectsModel.length; i++) {
                            if (root.qmkEffectsModel[i].id === root.kbdEffect) return i
                        }
                        return 0
                    }
                    onActivated: function(idx) {
                        root.sendKeyboardEffect(root.qmkEffectsModel[idx].id, root.kbdSpeed)
                    }
                }
                PlasmaComponents.ToolButton {
                    icon.name: "document-save"
                    PlasmaComponents.ToolTip.text: "Save current lighting to keyboard EEPROM"
                    PlasmaComponents.ToolTip.visible: hovered
                    onClicked: root.saveKeyboardEeprom()
                }
            }

            RowLayout {
                Layout.fillWidth: true
                visible: root.kbdPresent && root.kbdPower && !root.syncKeyboard && root.kbdEffect > 1
                PlasmaComponents.Label {
                    text: "Speed (" + Math.round(root.kbdSpeed * 100) + "%)"
                    font.pointSize: Kirigami.Theme.smallFont.pointSize
                    opacity: 0.75
                }
                PlasmaComponents.Slider {
                    id: kbdSpdSlider
                    Layout.fillWidth: true
                    from: 0.0
                    to: 1.0
                    stepSize: 0.02
                    Binding {
                        target: kbdSpdSlider
                        property: "value"
                        value: root.kbdSpeed
                        when: !kbdSpdSlider.pressed
                    }
                    onMoved: {
                        root.sendKeyboardEffect(root.kbdEffect, value)
                    }
                }
            }

            // ===================== SECTION 2B: WLED / HOME ASSISTANT ACCESSORIES =====================
            Repeater {
                model: root.accessories
                delegate: ColumnLayout {
                    id: accSection
                    Layout.fillWidth: true
                    spacing: Kirigami.Units.smallSpacing
                    property real localBri: modelData.brightness !== undefined ? modelData.brightness : 0.8
                    property real localHue: modelData.hue !== undefined ? modelData.hue : 190.0
                    property bool localSync: !!modelData.sync
                    property bool localFade: !!modelData.fading

                    Timer {
                        id: accBriDebounce
                        interval: 65
                        repeat: false
                        onTriggered: root.sendAccessoryBrightness(modelData.id, accSection.localBri)
                    }

                    Timer {
                        id: accHueDebounce
                        interval: 55
                        repeat: false
                        onTriggered: root.sendAccessoryHSV(modelData.id, accSection.localHue, 1.0, accSection.localBri)
                    }

                    Kirigami.Separator { Layout.fillWidth: true }

                    RowLayout {
                        Layout.fillWidth: true
                        PlasmaComponents.Label {
                            text: modelData.name || modelData.id
                            font.bold: true
                            elide: Text.ElideRight
                            Layout.fillWidth: true
                        }
                        PlasmaComponents.Switch {
                            checked: !!modelData.power
                            onToggled: root.sendAccessoryPower(modelData.id, checked)
                        }
                    }

                    RowLayout {
                        Layout.fillWidth: true
                        visible: !!modelData.power
                        PlasmaComponents.CheckBox {
                            text: "Sync"
                            checked: accSection.localSync
                            onToggled: {
                                accSection.localSync = checked
                                root.sendAccessorySync(modelData.id, checked)
                            }
                        }
                        PlasmaComponents.CheckBox {
                            text: "Fade"
                            visible: !accSection.localSync
                            checked: accSection.localFade
                            onToggled: {
                                accSection.localFade = checked
                                root.sendAccessoryFade(modelData.id, checked)
                            }
                        }
                        PlasmaComponents.Slider {
                            id: accSlider
                            Layout.fillWidth: true
                            from: 0.05
                            to: 1.0
                            stepSize: 0.02
                            Binding {
                                target: accSlider
                                property: "value"
                                value: accSection.localBri
                                when: !accSlider.pressed
                            }
                            onMoved: {
                                accSection.localBri = value
                                accBriDebounce.restart()
                            }
                        }
                        PlasmaComponents.Label {
                            text: Math.round(accSection.localBri * 100) + "%"
                            font.pointSize: Kirigami.Theme.smallFont.pointSize
                            opacity: 0.75
                        }
                    }

                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 2
                        visible: !!modelData.power && !accSection.localSync && !accSection.localFade
                        Rectangle {
                            Layout.fillWidth: true
                            height: 6
                            radius: 3
                            gradient: Gradient {
                                orientation: Gradient.Horizontal
                                GradientStop { position: 0.00; color: "#ff0000" }
                                GradientStop { position: 0.17; color: "#ffff00" }
                                GradientStop { position: 0.33; color: "#00ff00" }
                                GradientStop { position: 0.50; color: "#00ffff" }
                                GradientStop { position: 0.67; color: "#0000ff" }
                                GradientStop { position: 0.83; color: "#ff00ff" }
                                GradientStop { position: 1.00; color: "#ff0000" }
                            }
                        }
                        PlasmaComponents.Slider {
                            id: accHueSlider
                            Layout.fillWidth: true
                            from: 0
                            to: 359
                            stepSize: 1
                            Binding {
                                target: accHueSlider
                                property: "value"
                                value: accSection.localHue
                                when: !accHueSlider.pressed
                            }
                            onMoved: {
                                accSection.localHue = value
                                accHueDebounce.restart()
                            }
                        }
                    }
                }
            }

            // ===================== SECTION 3: ACTIVE DISPLAY BRIGHTNESS =====================
            Repeater {
                model: root.monitors
                delegate: ColumnLayout {
                    id: dispSection
                    Layout.fillWidth: true
                    spacing: Kirigami.Units.smallSpacing

                    property int localBri: (modelData.brightness !== undefined && modelData.brightness >= 0) ? modelData.brightness : 50
                    property bool localPower: (modelData.power !== undefined) ? !!modelData.power : true

                    Connections {
                        target: root
                        function onMonitorsChanged() {
                            if (!dispSlider.pressed && modelData.brightness !== undefined && modelData.brightness >= 0) {
                                dispSection.localBri = modelData.brightness
                            }
                            if (modelData.power !== undefined) {
                                dispSection.localPower = !!modelData.power
                            }
                        }
                    }

                    Timer {
                        id: dispBriDebounce
                        interval: 85
                        repeat: false
                        onTriggered: root.sendDisplayBrightness(modelData.id, dispSection.localBri)
                    }

                    Kirigami.Separator {
                        Layout.fillWidth: true
                    }

                    RowLayout {
                        Layout.fillWidth: true
                        PlasmaComponents.Label {
                            text: modelData.name || "Display"
                            font.bold: true
                            elide: Text.ElideRight
                            opacity: dispSection.localPower ? 1.0 : 0.55
                            Layout.fillWidth: true
                        }
                        PlasmaComponents.Label {
                            text: dispSection.localBri + "%"
                            opacity: 0.8
                        }
                        PlasmaComponents.ToolButton {
                            icon.name: "system-shutdown"
                            checkable: true
                            checked: dispSection.localPower
                            display: PlasmaComponents.AbstractButton.IconOnly
                            implicitWidth: Kirigami.Units.iconSizes.smallMedium + 6
                            implicitHeight: Kirigami.Units.iconSizes.smallMedium + 6
                            opacity: dispSection.localPower ? 1.0 : 0.45
                            PlasmaComponents.ToolTip.visible: hovered
                            PlasmaComponents.ToolTip.text: dispSection.localPower ? "Turn display off / standby" : "Wake display"
                            onClicked: {
                                dispSection.localPower = !dispSection.localPower
                                root.sendDisplayPower(modelData.id, dispSection.localPower)
                            }
                        }
                    }

                    PlasmaComponents.Slider {
                        id: dispSlider
                        Layout.fillWidth: true
                        from: 0
                        to: 100
                        stepSize: 1
                        onPressedChanged: root.monDragActive = pressed
                        Binding {
                            target: dispSlider
                            property: "value"
                            value: dispSection.localBri
                            when: !dispSlider.pressed
                        }
                        onMoved: {
                            dispSection.localBri = Math.round(value)
                            dispBriDebounce.restart()
                        }
                    }
                }
            }

            Kirigami.Separator { Layout.fillWidth: true }

            RowLayout {
                Layout.fillWidth: true
                PlasmaComponents.Label {
                    text: "Auto-Off LEDs on Screen Lock"
                    font.pointSize: Kirigami.Theme.smallFont.pointSize
                    opacity: 0.8
                    Layout.fillWidth: true
                }
                PlasmaComponents.Switch {
                    checked: root.autoOffOnLock
                    onToggled: root.sendAutoOffOnLock(checked)
                }
            }

            PlasmaComponents.Button {
                Layout.fillWidth: true
                icon.name: "configure"
                text: "Settings (HA / Schedule / TV / LAN)"
                onClicked: root.openSettingsGui()
            }

            PlasmaComponents.Label {
                visible: root.errorMsg.length > 0 || root.monError.length > 0
                text: root.errorMsg.length > 0 ? root.errorMsg : root.monError
                color: Kirigami.Theme.negativeTextColor
                wrapMode: Text.WordWrap
                Layout.fillWidth: true
                font.pointSize: Kirigami.Theme.smallFont.pointSize
            }
        }
    }
}
