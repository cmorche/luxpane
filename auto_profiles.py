#!/usr/bin/env python3
"""
Per-App, Fullscreen, and HDR Auto-Profiles for LuxPane (Linux & Windows).

Features:
- Event-driven active window & fullscreen tracking on KDE Plasma 6 Wayland via a
  lightweight dynamic KWin script (`org.kde.kwin.Scripting` -> `NotifyActiveWindow`).
- Native UNIX socket / Win32 fallbacks for Hyprland, Sway, X11, and Windows 10/11.
- HDR state detection (`kscreen-doctor -j` on KDE Wayland; `DisplayConfigGetDeviceInfo`
  `DISPLAYCONFIG_GET_ADVANCED_COLOR_INFO` on Windows) with automatic D65 6500K OLED
  reference bias lighting or scene switching.
- Automatic snapshot & restoration when exiting a matched app, fullscreen window, or HDR.
"""

from __future__ import annotations

import ctypes
import glob
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

DEFAULT_AUTO_PROFILES: dict[str, Any] = {
    "enabled": False,
    "hdr_auto_enabled": True,
    "hdr_bias_d65": True,
    "hdr_bias_brightness": 0.35,
    "hdr_scene": "",
    "fullscreen_scene": "",
    "restore_on_exit": True,
    "rules": [
        {
            "name": "Games & Media",
            "match": "steam_app|gamescope|mpv|vlc|retroarch",
            "fullscreen_only": False,
            "action": "night",
        },
        {
            "name": "Coding & Terminal",
            "match": "code|vscodium|konsole|kitty|alacritty|wezterm",
            "fullscreen_only": False,
            "action": "focus",
        },
    ],
}

KWIN_PLUGIN_NAME = "luxpane_window_watcher"

KWIN_SCRIPT_JS = """// LuxPane active window & fullscreen notifier for KDE Plasma 6
function notifyLuxPane(w) {
    if (!w) return;
    callDBus(
        "com.local.LGUltraGearRGB",
        "/com/local/LGUltraGearRGB",
        "com.local.LGUltraGearRGB",
        "NotifyActiveWindow",
        String(w.resourceClass || w.resourceName || ""),
        String(w.caption || ""),
        Boolean(w.fullScreen)
    );
}
var luxHooked = {};
function hookWindow(w) {
    if (!w) return;
    var wid = String(w.internalId || "");
    if (wid && !luxHooked[wid]) {
        luxHooked[wid] = true;
        try {
            w.fullScreenChanged.connect(function() {
                if (workspace.activeWindow === w) {
                    notifyLuxPane(w);
                }
            });
        } catch (e) {}
    }
    notifyLuxPane(w);
}
workspace.windowActivated.connect(hookWindow);
if (workspace.activeWindow) {
    hookWindow(workspace.activeWindow);
}
"""


def merge_auto_profiles_config(raw: dict[str, Any] | None) -> dict[str, Any]:
    out = json.loads(json.dumps(DEFAULT_AUTO_PROFILES))
    if isinstance(raw, dict):
        for k in (
            "enabled",
            "hdr_auto_enabled",
            "hdr_bias_d65",
            "hdr_scene",
            "fullscreen_scene",
            "restore_on_exit",
        ):
            if k in raw:
                out[k] = raw[k]
        if "hdr_bias_brightness" in raw:
            out["hdr_bias_brightness"] = max(0.05, min(1.0, float(raw["hdr_bias_brightness"])))
        if isinstance(raw.get("rules"), list):
            clean_rules = []
            for r in raw["rules"]:
                if isinstance(r, dict) and str(r.get("match", "")).strip():
                    clean_rules.append(
                        {
                            "name": str(r.get("name", "Rule")).strip() or "Rule",
                            "match": str(r.get("match", "")).strip(),
                            "fullscreen_only": bool(r.get("fullscreen_only", False)),
                            "action": str(r.get("action", "focus")).strip(),
                        }
                    )
            out["rules"] = clean_rules
    return out


def _wayland_subprocess_env() -> dict[str, str] | None:
    """Resolve active Wayland socket in XDG_RUNTIME_DIR so kscreen-doctor never aborts."""
    xdg = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    disp = os.environ.get("WAYLAND_DISPLAY", "").strip()
    sock_name = ""
    if disp:
        cand = disp if disp.startswith("/") else os.path.join(xdg, disp)
        try:
            if stat.S_ISSOCK(os.stat(cand).st_mode):
                sock_name = disp
        except OSError:
            pass
    if not sock_name and os.path.isdir(xdg):
        for path in sorted(glob.glob(os.path.join(xdg, "wayland-*"))):
            if path.endswith(".lock"):
                continue
            try:
                if stat.S_ISSOCK(os.stat(path).st_mode):
                    sock_name = os.path.basename(path)
                    break
            except OSError:
                continue
    if sock_name:
        env = dict(os.environ)
        env["XDG_RUNTIME_DIR"] = xdg
        env["WAYLAND_DISPLAY"] = sock_name
        env.setdefault("QT_QPA_PLATFORM", "wayland")
        return env
    if os.environ.get("DISPLAY"):
        return dict(os.environ)
    return None


def detect_hdr_active() -> bool:
    """Return True if any active connected display currently has HDR enabled."""
    if os.name == "nt":
        return _detect_windows_hdr()

    if shutil.which("kscreen-doctor"):
        env = _wayland_subprocess_env()
        if env is None:
            return False
        try:
            proc = subprocess.run(
                ["kscreen-doctor", "-j"],
                capture_output=True,
                text=True,
                timeout=2.5,
                check=False,
                env=env,
            )
            if proc.returncode == 0 and proc.stdout:
                data = json.loads(proc.stdout)
                for out in data.get("outputs", []):
                    if out.get("connected") and out.get("enabled") and out.get("hdr") is True:
                        return True
        except Exception:
            pass
    return False


def _detect_windows_hdr() -> bool:
    """Query Win32 DisplayConfigGetDeviceInfo (DISPLAYCONFIG_GET_ADVANCED_COLOR_INFO = 9)."""
    if os.name != "nt":
        return False
    try:
        user32 = ctypes.windll.user32
        QDC_ONLY_ACTIVE_PATHS = 0x00000002
        num_paths = ctypes.c_uint32(0)
        num_modes = ctypes.c_uint32(0)
        if user32.GetDisplayConfigBufferSizes(QDC_ONLY_ACTIVE_PATHS, ctypes.byref(num_paths), ctypes.byref(num_modes)) != 0:
            return False
        if num_paths.value == 0:
            return False

        class LUID(ctypes.Structure):
            _fields_ = [("LowPart", ctypes.c_uint32), ("HighPart", ctypes.c_int32)]

        class PathSource(ctypes.Structure):
            _fields_ = [
                ("adapterId", LUID),
                ("id", ctypes.c_uint32),
                ("modeInfoIdx", ctypes.c_uint32),
                ("statusFlags", ctypes.c_uint32),
            ]

        class PathTarget(ctypes.Structure):
            _fields_ = [
                ("adapterId", LUID),
                ("id", ctypes.c_uint32),
                ("modeInfoIdx", ctypes.c_uint32),
                ("outputTechnology", ctypes.c_uint32),
                ("rotation", ctypes.c_uint32),
                ("scaling", ctypes.c_uint32),
                ("refreshRateNum", ctypes.c_uint32),
                ("refreshRateDen", ctypes.c_uint32),
                ("scanLineOrdering", ctypes.c_uint32),
                ("targetAvailable", ctypes.c_int32),
                ("statusFlags", ctypes.c_uint32),
            ]

        class DisplayPath(ctypes.Structure):
            _fields_ = [
                ("sourceInfo", PathSource),
                ("targetInfo", PathTarget),
                ("flags", ctypes.c_uint32),
            ]

        class ModeInfo(ctypes.Structure):
            _fields_ = [("raw", ctypes.c_byte * 64)]

        class AdvColorInfo(ctypes.Structure):
            _fields_ = [
                ("type", ctypes.c_uint32),
                ("size", ctypes.c_uint32),
                ("adapterId", LUID),
                ("id", ctypes.c_uint32),
                ("bitmask", ctypes.c_uint32),
                ("colorEncoding", ctypes.c_uint32),
                ("bitsPerColorChannel", ctypes.c_uint32),
            ]

        paths = (DisplayPath * num_paths.value)()
        modes = (ModeInfo * num_modes.value)()
        if user32.QueryDisplayConfig(
            QDC_ONLY_ACTIVE_PATHS,
            ctypes.byref(num_paths),
            paths,
            ctypes.byref(num_modes),
            modes,
            None,
        ) != 0:
            return False

        for i in range(num_paths.value):
            req = AdvColorInfo()
            req.type = 9  # DISPLAYCONFIG_DEVICE_INFO_GET_ADVANCED_COLOR_INFO
            req.size = ctypes.sizeof(AdvColorInfo)
            req.adapterId = paths[i].targetInfo.adapterId
            req.id = paths[i].targetInfo.id
            if user32.DisplayConfigGetDeviceInfo(ctypes.byref(req)) == 0:
                # bit 0 = advancedColorSupported, bit 1 = advancedColorEnabled
                if (req.bitmask & 0x2) != 0:
                    return True
    except Exception:
        pass
    return False


def poll_active_window_fallback() -> tuple[str, str, bool] | None:
    """Poll active window (app_class, title, is_fullscreen) on Hyprland, Sway, X11, or Windows."""
    if os.name == "nt":
        return _poll_windows_foreground()

    # 1. Hyprland UNIX socket
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "")
    xdg = os.environ.get("XDG_RUNTIME_DIR", "")
    if sig and xdg:
        for sub in (f"hypr/{sig}/.socket.sock",):
            sp = Path(xdg) / sub
            if sp.exists():
                try:
                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                        s.settimeout(0.5)
                        s.connect(str(sp))
                        s.sendall(b"j/activewindow")
                        chunks = []
                        while True:
                            buf = s.recv(4096)
                            if not buf:
                                break
                            chunks.append(buf)
                    info = json.loads(b"".join(chunks).decode("utf-8", errors="replace"))
                    return (
                        str(info.get("class", "")),
                        str(info.get("title", "")),
                        bool(info.get("fullscreen", 0)),
                    )
                except Exception:
                    pass

    # 2. Sway
    if os.environ.get("SWAYSOCK") and shutil.which("swaymsg"):
        try:
            proc = subprocess.run(["swaymsg", "-t", "get_tree"], capture_output=True, text=True, timeout=1.0, check=False)
            if proc.returncode == 0 and proc.stdout:
                tree = json.loads(proc.stdout)
                stack = [tree]
                while stack:
                    node = stack.pop()
                    if node.get("focused"):
                        app_id = node.get("app_id") or (node.get("window_properties") or {}).get("class") or ""
                        return (str(app_id), str(node.get("name", "")), int(node.get("fullscreen_mode", 0)) > 0)
                    stack.extend(node.get("nodes") or [])
                    stack.extend(node.get("floating_nodes") or [])
        except Exception:
            pass

    return None


def _poll_windows_foreground() -> tuple[str, str, bool] | None:
    if os.name != "nt":
        return None
    try:
        import ctypes.wintypes as wt

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return None

        title_buf = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(hwnd, title_buf, 256)

        pid = wt.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        exe_name = ""
        if pid.value:
            hproc = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
            if hproc:
                try:
                    pbuf = ctypes.create_unicode_buffer(512)
                    sz = wt.DWORD(512)
                    if kernel32.QueryFullProcessImageNameW(hproc, 0, pbuf, ctypes.byref(sz)):
                        exe_name = Path(pbuf.value).stem
                finally:
                    kernel32.CloseHandle(hproc)

        class RECT(ctypes.Structure):
            _fields_ = [("left", wt.LONG), ("top", wt.LONG), ("right", wt.LONG), ("bottom", wt.LONG)]

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", RECT), ("rcWork", RECT), ("dwFlags", wt.DWORD)]

        wrect = RECT()
        is_fs = False
        if user32.GetWindowRect(hwnd, ctypes.byref(wrect)):
            hmon = user32.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
            if hmon:
                mi = MONITORINFO()
                mi.cbSize = ctypes.sizeof(MONITORINFO)
                if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                    mr = mi.rcMonitor
                    is_fs = (
                        wrect.left <= mr.left
                        and wrect.top <= mr.top
                        and wrect.right >= mr.right
                        and wrect.bottom >= mr.bottom
                    )
        # Ignore Windows desktop shell itself as "fullscreen"
        if exe_name.lower() in ("explorer", "shellexperiencehost", "searchhost"):
            is_fs = False
        return (exe_name, title_buf.value, is_fs)
    except Exception:
        return None


class AutoProfileController:
    """Evaluates per-app, fullscreen, and HDR triggers and coordinates scene/bias changes."""

    def __init__(
        self,
        on_apply_action: Callable[[str, dict[str, Any]], None],
        on_restore: Callable[[], None],
    ) -> None:
        self._on_apply = on_apply_action
        self._on_restore = on_restore
        self.config: dict[str, Any] = merge_auto_profiles_config(None)
        self.active_app: str = ""
        self.active_title: str = ""
        self.is_fullscreen: bool = False
        self.hdr_active: bool = False
        self.active_trigger: str = ""
        self._kwin_loaded = False
        self._hdr_lock = threading.Lock()
        self._hdr_checking = False

    def configure(self, raw: dict[str, Any] | None, session_bus: Any = None) -> None:
        self.config = merge_auto_profiles_config(raw)
        if self.config.get("enabled") and session_bus is not None:
            self.ensure_kwin_script(session_bus)
        elif not self.config.get("enabled"):
            if self.active_trigger:
                self.active_trigger = ""
                if self.config.get("restore_on_exit", True):
                    self._on_restore()
            if session_bus is not None and self._kwin_loaded:
                self.unload_kwin_script(session_bus)

    def ensure_kwin_script(self, session_bus: Any) -> None:
        if os.name == "nt" or self._kwin_loaded:
            return
        try:
            import dbus

            cache_dir = Path.home() / ".cache" / "luxpane"
            cache_dir.mkdir(parents=True, exist_ok=True)
            js_path = cache_dir / "kwin_window_watcher.js"
            js_path.write_text(KWIN_SCRIPT_JS, encoding="utf-8")

            kwin_obj = session_bus.get_object("org.kde.KWin", "/Scripting")
            kwin_iface = dbus.Interface(kwin_obj, "org.kde.kwin.Scripting")
            try:
                if bool(kwin_iface.isScriptLoaded(KWIN_PLUGIN_NAME)):
                    kwin_iface.unloadScript(KWIN_PLUGIN_NAME)
            except Exception:
                pass
            sid = session_bus.call_blocking(
                "org.kde.KWin",
                "/Scripting",
                "org.kde.kwin.Scripting",
                "loadScript",
                "ss",
                (str(js_path), KWIN_PLUGIN_NAME),
            )
            try:
                script_obj = session_bus.get_object("org.kde.KWin", f"/Scripting/Script{int(sid)}")
                dbus.Interface(script_obj, "org.kde.kwin.Script").run()
            except Exception:
                kwin_iface.start()
            self._kwin_loaded = True
        except Exception:
            self._kwin_loaded = False

    def unload_kwin_script(self, session_bus: Any) -> None:
        if os.name == "nt" or not self._kwin_loaded:
            return
        try:
            import dbus

            kwin_obj = session_bus.get_object("org.kde.KWin", "/Scripting")
            kwin_iface = dbus.Interface(kwin_obj, "org.kde.kwin.Scripting")
            kwin_iface.unloadScript(KWIN_PLUGIN_NAME)
        except Exception:
            pass
        self._kwin_loaded = False

    def update_window(self, app_class: str, title: str, is_fullscreen: bool) -> None:
        self.active_app = str(app_class or "").strip()
        self.active_title = str(title or "").strip()
        self.is_fullscreen = bool(is_fullscreen)
        if self.config.get("enabled"):
            self.evaluate()

    def poll_tick(self, dispatch_main: Callable[[Callable[[], None]], Any] | None = None) -> None:
        if not self.config.get("enabled"):
            return

        # Poll fallback window tracker if KWin push script isn't active
        if not self._kwin_loaded:
            win = poll_active_window_fallback()
            if win is not None:
                self.active_app, self.active_title, self.is_fullscreen = win
                self.evaluate()

        # Check HDR state asynchronously in background
        if self.config.get("hdr_auto_enabled", True):
            with self._hdr_lock:
                if self._hdr_checking:
                    return
                self._hdr_checking = True

            def hdr_worker() -> None:
                try:
                    hdr = detect_hdr_active()
                    if hdr != self.hdr_active:
                        self.hdr_active = hdr
                        if dispatch_main is not None:
                            dispatch_main(self.evaluate)
                        else:
                            self.evaluate()
                finally:
                    with self._hdr_lock:
                        self._hdr_checking = False

            threading.Thread(target=hdr_worker, daemon=True).start()

    def evaluate(self) -> None:
        if not self.config.get("enabled"):
            return

        chosen_trigger = ""
        chosen_action = ""
        haystack = f"{self.active_app} {self.active_title}".strip()

        # 1. Per-App regex rules
        for rule in self.config.get("rules", []):
            pat = str(rule.get("match", "")).strip()
            if not pat:
                continue
            if rule.get("fullscreen_only") and not self.is_fullscreen:
                continue
            try:
                if haystack and re.search(pat, haystack, re.IGNORECASE):
                    chosen_trigger = f"rule:{rule.get('name', pat)}"
                    chosen_action = str(rule.get("action", "")).strip()
                    break
            except re.error:
                continue

        # 2. Generic Fullscreen trigger
        if not chosen_action and self.is_fullscreen:
            fs_sc = str(self.config.get("fullscreen_scene", "")).strip()
            if fs_sc:
                chosen_trigger = "fullscreen"
                chosen_action = fs_sc

        # 3. HDR trigger
        if not chosen_action and self.config.get("hdr_auto_enabled", True) and self.hdr_active:
            hdr_sc = str(self.config.get("hdr_scene", "")).strip()
            if hdr_sc:
                chosen_trigger = "hdr"
                chosen_action = hdr_sc
            elif self.config.get("hdr_bias_d65", True):
                chosen_trigger = "hdr_d65"
                chosen_action = "__hdr_d65__"

        if chosen_trigger == self.active_trigger:
            return

        prev_trigger = self.active_trigger
        self.active_trigger = chosen_trigger
        if chosen_action:
            self._on_apply(chosen_action, self.config)
        elif prev_trigger and self.config.get("restore_on_exit", True):
            self._on_restore()
