#!/usr/bin/env python3
"""
XR Smart Glasses Wear-State Monitor & Context-Aware Media/Audio Handoff for LuxPane.

Capabilities:
1. Low-CPU Proximity Wear Detection (RayNeo Air 3s / Air / GT `0x99 0x65` stream):
   - Enables proximity sensor (`0x66 0x38 0x01`) before starting sensor packets (`0x66 0x01`).
   - Drains queued 64-byte HID frames in 45 ms non-blocking batches (<0.05% CPU).
   - Applies measured hysteresis (`worn >= 6000.0`, `off <= 3500.0`) and 650 ms debounce.
   - Yields `/dev/hidraw*` automatically if standalone `rayneo_companion.py` holds
     `$XDG_RUNTIME_DIR/rayneo-companion.lock` (receiving wear state via D-Bus instead).
2. Fullscreen-on-Glasses-Only MPRIS Media Pause:
   - Resolves the connected XR headset's exact DRM/KScreen Wayland output connector (e.g. `DP-6`).
   - Queries KWin 6 Wayland (`workspace.windowList()`), Hyprland (`j/clients`), or Sway (`get_tree`)
     for windows with `fullScreen == True` specifically on that XR connector.
   - Pauses ONLY `Playing` MPRIS (`org.mpris.MediaPlayer2.*`) players whose PID, parent PID tree,
     or application class matches a fullscreen window currently displayed on the XR glasses.
3. Smart PipeWire / PulseAudio Default Sink Restoration:
   - Identifies XR glasses audio sinks automatically via sink name/description tokens AND
     ALSA ELD (`monitor_name` in `/proc/asound/card*/eld*`) / `pactl` port `device.product.name`.
   - Continuously remembers the most recent non-XR default audio sink by stable PipeWire sink name.
   - When glasses are removed: if (and only if) the current default sink is the XR glasses,
     switches default audio back to the previous non-XR sink and moves active streams off the glasses.
"""

from __future__ import annotations

import fcntl
import glob
import json
import os
import re
import select
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

import xr_glasses

DEFAULT_XR_WEAR_CONFIG: dict[str, Any] = {
    "enabled": True,
    "pause_fullscreen_media": True,
    "restore_previous_audio": True,
    "resume_media_on_wear": True,
    "resume_delay_s": 3.0,
    "pause_delay_s": 0.0,
    "power_off_when_removed": True,
    "power_off_delay_min": 5.0,
    "power_on_when_worn": True,
    "label_audio_sink": True,
    "worn_threshold": 6000.0,
    "off_threshold": 3500.0,
    "debounce_ms": 650,
    "previous_audio_sink": "",
}

XR_AUDIO_TOKENS = (
    "rayneo",
    "smartglasses",
    "xreal",
    "nreal",
    "viture",
    "rokid",
    "1bbb",
    "af50",
)

BROWSER_TOKENS = (
    "chrome",
    "chromium",
    "brave",
    "firefox",
    "librewolf",
    "zen",
    "vivaldi",
    "msedge",
    "edge",
    "opera",
    "thorium",
)


def merge_xr_wear_config(raw: dict[str, Any] | None) -> dict[str, Any]:
    out = dict(DEFAULT_XR_WEAR_CONFIG)
    if isinstance(raw, dict):
        for k in ("enabled", "pause_fullscreen_media", "restore_previous_audio", "resume_media_on_wear", "label_audio_sink", "power_off_when_removed", "power_on_when_worn"):
            if k in raw:
                out[k] = bool(raw[k])
        if "pause_delay_s" in raw:
            out["pause_delay_s"] = max(0.0, min(60.0, float(raw["pause_delay_s"])))
        if "power_off_delay_min" in raw:
            out["power_off_delay_min"] = max(0.1, min(240.0, float(raw["power_off_delay_min"])))
        if "resume_delay_s" in raw:
            out["resume_delay_s"] = max(0.0, min(60.0, float(raw["resume_delay_s"])))
        if "worn_threshold" in raw:
            out["worn_threshold"] = max(500.0, float(raw["worn_threshold"]))
        if "off_threshold" in raw:
            out["off_threshold"] = max(100.0, float(raw["off_threshold"]))
        if "debounce_ms" in raw:
            out["debounce_ms"] = max(100, min(5000, int(raw["debounce_ms"])))
        if "previous_audio_sink" in raw:
            out["previous_audio_sink"] = str(raw.get("previous_audio_sink") or "").strip()
    return out


def companion_lock_path() -> Path:
    xdg = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return Path(xdg) / "rayneo-companion.lock"


def is_external_companion_holding_lock() -> bool:
    """Return True if standalone rayneo_companion.py currently holds an exclusive flock."""
    lpath = companion_lock_path()
    if not lpath.exists():
        return False
    fd = -1
    try:
        fd = os.open(str(lpath), os.O_RDONLY)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    except OSError:
        return True
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# PipeWire / PulseAudio Sink Inspection & Previous-Sink Restoration
# ---------------------------------------------------------------------------

def _discover_xr_alsa_card_pcm_pairs() -> set[tuple[str, str]]:
    """
    Scan /proc/asound/card*/eld* and pcm*p/info to map XR glasses DisplayPort/HDMI
    ELD monitor_name (e.g. 'SmartGlasses') to (card_idx, pcm_device_idx) pairs.
    """
    xr_cards_eld: set[str] = set()
    for eld_path in glob.glob("/proc/asound/card*/eld*"):
        try:
            txt = Path(eld_path).read_text(encoding="utf-8", errors="ignore").lower()
            if any(tok in txt for tok in XR_AUDIO_TOKENS):
                card_dir = os.path.basename(os.path.dirname(eld_path))
                if card_dir.startswith("card"):
                    xr_cards_eld.add(card_dir[4:])
        except OSError:
            continue
    return {(c, "") for c in xr_cards_eld}


def discover_xr_pcm_devices() -> tuple[bool, set[tuple[str, str]]]:
    """
    Map XR glasses ELD monitor names to the exact ALSA (card, pcm device) pair.
    HDMI/DP PCM numbers are assigned dynamically by the HDA driver, so the PCM that
    carries the glasses changes with the GPU port used. Returns (scan_ok, {(card, dev)}).
    """
    amixer = shutil.which("amixer")
    if not amixer:
        return False, set()
    found: set[tuple[str, str]] = set()
    scanned = False
    for card_dir in glob.glob("/proc/asound/card[0-9]*"):
        card = os.path.basename(card_dir)[4:]
        if not glob.glob(os.path.join(card_dir, "eld*")):
            continue
        try:
            ctl = subprocess.run([amixer, "-c", card, "controls"], capture_output=True, text=True, timeout=2.0, check=False)
        except Exception:
            continue
        for dev in re.findall(r"name='ELD',device=(\d+)", ctl.stdout):
            try:
                cg = subprocess.run(
                    [amixer, "-c", card, "cget", f"iface=PCM,name=ELD,device={dev}"],
                    capture_output=True, text=True, timeout=2.0, check=False,
                )
            except Exception:
                continue
            m = re.search(r": values=([0-9a-fx,]+)", cg.stdout)
            if not m:
                continue
            scanned = True
            try:
                raw = bytes(int(v, 0) for v in m.group(1).split(","))
            except ValueError:
                continue
            if len(raw) > 20:
                name = raw[20 : 20 + (raw[4] & 0x1F)].decode("ascii", errors="ignore").lower()
                if any(tok in name for tok in XR_AUDIO_TOKENS):
                    found.add((card, dev))
    return scanned, found


_XR_PCM_CACHE: dict[str, Any] = {"ts": 0.0, "val": (False, set())}


def cached_xr_pcm_devices(ttl: float = 4.0) -> tuple[bool, set[tuple[str, str]]]:
    now = time.monotonic()
    if (now - float(_XR_PCM_CACHE["ts"])) > ttl:
        _XR_PCM_CACHE["val"] = discover_xr_pcm_devices()
        _XR_PCM_CACHE["ts"] = now
    return _XR_PCM_CACHE["val"]


WP_LABEL_CONF = Path.home() / ".config" / "wireplumber" / "wireplumber.conf.d" / "51-rayneo-audio.conf"


def ensure_xr_sink_label(node_name: str, label: str = "RayNeo Air 3s") -> bool:
    """
    Write a WirePlumber rule naming the glasses' current HDMI/DP sink. Restarts
    WirePlumber only when the sink node name changed (glasses on a different GPU port).
    """
    body = (
        "monitor.alsa.rules = [\n  {\n    matches = [\n      {\n"
        f'        node.name = "{node_name}"\n'
        "      }\n    ]\n    actions = {\n      update-props = {\n"
        f'        node.description = "{label}"\n        node.nick = "{label}"\n'
        "      }\n    }\n  }\n]\n"
    )
    try:
        if WP_LABEL_CONF.exists() and WP_LABEL_CONF.read_text(encoding="utf-8") == body:
            return False
        WP_LABEL_CONF.parent.mkdir(parents=True, exist_ok=True)
        WP_LABEL_CONF.write_text(body, encoding="utf-8")
        subprocess.run(["systemctl", "--user", "restart", "wireplumber.service"], capture_output=True, timeout=8.0, check=False)
        return True
    except Exception:
        return False


def list_pipewire_sinks() -> tuple[str, list[dict[str, Any]]]:
    """
    Return (default_sink_name, [sink_dict, ...]) using `pactl` (preferred, stable sink names)
    with `wpctl status` fallback.
    Each sink_dict has: {'name': str, 'id': str, 'description': str, 'is_xr': bool, 'is_network': bool}.
    """
    pactl = shutil.which("pactl")
    if pactl:
        try:
            def_proc = subprocess.run([pactl, "get-default-sink"], capture_output=True, text=True, timeout=1.5, check=False)
            default_name = def_proc.stdout.strip()
            list_proc = subprocess.run([pactl, "list", "sinks"], capture_output=True, text=True, timeout=2.0, check=False)
            sinks: list[dict[str, Any]] = []
            pcm_scan_ok, xr_pcms = cached_xr_pcm_devices()
            blocks = re.split(r"\n(?=Sink #\d+)", list_proc.stdout)
            for blk in blocks:
                m_id = re.search(r"Sink #(\d+)", blk)
                m_name = re.search(r"^\s*Name:\s*(.+)$", blk, re.MULTILINE)
                if not m_name:
                    continue
                sname = m_name.group(1).strip()
                sid = m_id.group(1) if m_id else ""
                m_desc = re.search(r"^\s*Description:\s*(.+)$", blk, re.MULTILINE)
                desc = m_desc.group(1).strip() if m_desc else sname
                m_prod = re.search(r'device\.product\.name\s*=\s*"([^"]+)"', blk)
                prod = m_prod.group(1).strip() if m_prod else ""
                m_nick = re.search(r'node\.nick\s*=\s*"([^"]+)"', blk)
                nick = m_nick.group(1).strip() if m_nick else ""
                # Ignore ports explicitly marked "not available" when matching HDMI sinks
                port_unavail = False
                m_act = re.search(r"^\s*Active Port:\s*(.+)$", blk, re.MULTILINE)
                if m_act:
                    ap = m_act.group(1).strip()
                    for line in blk.splitlines():
                        if ap in line and "not available" in line.lower():
                            port_unavail = True
                            break
                m_card = re.search(r'api\.alsa\.pcm\.card\s*=\s*"(\d+)"', blk)
                m_dev = re.search(r'alsa\.device\s*=\s*"(\d+)"', blk)
                hay = f"{sname} {desc} {prod} {nick}".lower()
                is_xr = any(tok in hay for tok in XR_AUDIO_TOKENS)
                if m_card and m_dev and "hdmi" in sname.lower() and pcm_scan_ok:
                    # Authoritative: ELD monitor name of the exact PCM, not a static label.
                    is_xr = (m_card.group(1), m_dev.group(1)) in xr_pcms
                is_net = sname.startswith("raop_sink.") or "airplay" in hay
                sinks.append(
                    {
                        "id": sid,
                        "name": sname,
                        "description": desc,
                        "product": prod,
                        "is_xr": is_xr,
                        "is_network": is_net,
                        "available": not port_unavail,
                    }
                )
            if sinks:
                return default_name, sinks
        except Exception:
            pass

    # Fallback: wpctl status
    wpctl = shutil.which("wpctl")
    if not wpctl:
        return "", []
    try:
        proc = subprocess.run([wpctl, "status"], capture_output=True, text=True, timeout=2.0, check=False)
    except Exception:
        return "", []
    in_sinks = False
    default_id = ""
    sinks = []
    for raw_line in proc.stdout.splitlines():
        line = raw_line.strip()
        if "Sinks:" in line:
            in_sinks = True
            continue
        if in_sinks:
            if any(hdr in line for hdr in ("Sources:", "Filters:", "Streams:", "Video")):
                break
            cleaned = re.sub(r"^[^0-9*]+", "", line).strip()
            is_def = cleaned.startswith("*")
            cleaned = cleaned.lstrip("* ").strip()
            if "." in cleaned:
                sid, rest = cleaned.split(".", 1)
                if sid.strip().isdigit():
                    desc = rest.split("[", 1)[0].strip()
                    hay = desc.lower()
                    sinks.append(
                        {
                            "id": sid.strip(),
                            "name": sid.strip(),
                            "description": desc,
                            "product": "",
                            "is_xr": any(tok in hay for tok in XR_AUDIO_TOKENS),
                            "is_network": "airplay" in hay or "macbook" in hay,
                            "available": True,
                        }
                    )
                    if is_def:
                        default_id = sid.strip()
    return default_id, sinks


def pick_best_fallback_non_xr_sink(sinks: list[dict[str, Any]]) -> str:
    """Choose the best local non-XR audio sink when daemon starts while glasses are already default."""
    candidates = [s for s in sinks if not s["is_xr"] and s.get("available", True) and not s.get("is_network", False)]
    if not candidates:
        candidates = [s for s in sinks if not s["is_xr"] and not s.get("is_network", False)]
    if not candidates:
        return ""

    def score(s: dict[str, Any]) -> int:
        nm = s["name"].lower()
        ds = s["description"].lower()
        pts = 0
        if "usb" in nm or "usb" in ds:
            pts += 30
        if "analog" in nm or "analog" in ds or "headphones" in ds:
            pts += 20
        if "bluetooth" in nm or "bluez" in nm:
            pts += 25
        if "hdmi" in nm or "displayport" in ds:
            pts -= 10
        return pts

    candidates.sort(key=score, reverse=True)
    return str(candidates[0]["name"])


def restore_audio_from_xr_if_default(previous_sink: str) -> tuple[bool, str]:
    """
    If the current default PipeWire sink belongs to XR glasses, switch back to `previous_sink`
    (or best available local non-XR sink) and move active playback streams off the glasses.
    Returns (switched, target_sink_name).
    """
    default_name, sinks = list_pipewire_sinks()
    if not default_name or not sinks:
        return False, ""

    cur_sink = next((s for s in sinks if s["name"] == default_name or s["id"] == default_name), None)
    if cur_sink is None or not cur_sink.get("is_xr"):
        return False, ""

    target = ""
    if previous_sink:
        hit = next((s for s in sinks if (s["name"] == previous_sink or s["id"] == previous_sink) and not s["is_xr"]), None)
        if hit:
            target = str(hit["name"])
    if not target:
        target = pick_best_fallback_non_xr_sink(sinks)
    if not target:
        return False, ""

    pactl = shutil.which("pactl")
    if pactl and not target.isdigit():
        proc = subprocess.run([pactl, "set-default-sink", target], capture_output=True, text=True, timeout=1.5, check=False)
        if proc.returncode == 0:
            # Also move any active sink-inputs currently routed to the XR sink onto target
            try:
                si_proc = subprocess.run([pactl, "list", "sink-inputs", "short"], capture_output=True, text=True, timeout=1.5, check=False)
                xr_id = cur_sink.get("id", "")
                for line in si_proc.stdout.splitlines():
                    cols = line.split()
                    if len(cols) >= 2 and (cols[1] == xr_id or cols[1] == cur_sink["name"]):
                        subprocess.run([pactl, "move-sink-input", cols[0], target], capture_output=True, timeout=1.0, check=False)
            except Exception:
                pass
            return True, target

    wpctl = shutil.which("wpctl")
    if wpctl:
        hit = next((s for s in sinks if s["name"] == target or s["id"] == target), None)
        sid = hit["id"] if hit and hit.get("id") else target
        if sid:
            proc = subprocess.run([wpctl, "set-default", str(sid)], capture_output=True, text=True, timeout=1.5, check=False)
            if proc.returncode == 0:
                return True, target
    return False, ""


# ---------------------------------------------------------------------------
# Fullscreen-on-Glasses Window Detection & Surgical MPRIS Media Pause
# ---------------------------------------------------------------------------

def get_active_xr_connectors() -> set[str]:
    """Return uppercase Wayland/DRM connector names for currently connected XR glasses (e.g. {'DP-6'})."""
    conns: set[str] = set()
    try:
        for desc in xr_glasses.discover_xr_glasses():
            c = str(desc.get("connector", "")).strip()
            if c:
                conns.add(c.upper())
            else:
                adapter = xr_glasses.get_adapter(desc)
                kout = xr_glasses.find_kscreen_output_for_connector("", adapter.edid_tokens)
                if kout and kout.get("connector"):
                    conns.add(str(kout["connector"]).upper())
    except Exception:
        pass
    return conns


def query_fullscreen_windows_fallback(session_bus: Any = None, allow_dbus_daemon: bool = True) -> list[dict[str, Any]]:
    """
    Query fullscreen windows across outputs on Hyprland, Sway, or on-demand KWin 6 Scripting.
    Each item: {'output': str, 'pid': int, 'cls': str, 'name': str, 'title': str}.
    """
    # 1. Hyprland UNIX socket
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "")
    xdg = os.environ.get("XDG_RUNTIME_DIR", "")
    if sig and xdg:
        sp = Path(xdg) / f"hypr/{sig}/.socket.sock"
        if sp.exists():
            try:
                def _hypr_req(cmd: bytes) -> Any:
                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                        s.settimeout(0.5)
                        s.connect(str(sp))
                        s.sendall(cmd)
                        chunks = []
                        while True:
                            b = s.recv(4096)
                            if not b:
                                break
                            chunks.append(b)
                    return json.loads(b"".join(chunks).decode("utf-8", errors="replace"))

                mons = {int(m.get("id", -1)): str(m.get("name", "")) for m in (_hypr_req(b"j/monitors") or [])}
                clients = _hypr_req(b"j/clients") or []
                out = []
                for c in clients:
                    if int(c.get("fullscreen", 0)) > 0:
                        out.append(
                            {
                                "output": mons.get(int(c.get("monitor", -1)), ""),
                                "pid": int(c.get("pid", 0)),
                                "cls": str(c.get("class", "")),
                                "name": str(c.get("initialClass", "")),
                                "title": str(c.get("title", "")),
                            }
                        )
                return out
            except Exception:
                pass

    # 2. Sway
    if os.environ.get("SWAYSOCK") and shutil.which("swaymsg"):
        try:
            proc = subprocess.run(["swaymsg", "-t", "get_tree"], capture_output=True, text=True, timeout=1.0, check=False)
            if proc.returncode == 0 and proc.stdout:
                tree = json.loads(proc.stdout)
                out = []

                def _walk(node: dict[str, Any], cur_out: str) -> None:
                    ntype = str(node.get("type", ""))
                    nout = str(node.get("name", "")) if ntype == "output" else cur_out
                    if int(node.get("fullscreen_mode", 0)) > 0 and (node.get("pid") or node.get("app_id") or node.get("window_properties")):
                        wp = node.get("window_properties") or {}
                        out.append(
                            {
                                "output": nout,
                                "pid": int(node.get("pid") or 0),
                                "cls": str(node.get("app_id") or wp.get("class") or ""),
                                "name": str(wp.get("instance") or ""),
                                "title": str(node.get("name") or ""),
                            }
                        )
                    for child in (node.get("nodes") or []) + (node.get("floating_nodes") or []):
                        if isinstance(child, dict):
                            _walk(child, nout)

                _walk(tree, "")
                return out
        except Exception:
            pass

    # 3. Standalone KWin 6 D-Bus one-shot query via LuxPane daemon if running
    if allow_dbus_daemon:
        try:
            import dbus
            bus = session_bus or dbus.SessionBus()
            obj = bus.get_object("com.local.LGUltraGearRGB", "/com/local/LGUltraGearRGB")
            iface = dbus.Interface(obj, "com.local.LGUltraGearRGB")
            raw = str(iface.GetFullscreenWindowsJson())
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return parsed
        except Exception:
            pass

    return []


KWIN_FS_PLUGIN_NAME = "luxpane_xr_fs_probe"

KWIN_FS_PROBE_JS = r"""
(function() {
    var out = [];
    try {
        var wins = workspace.windowList ? workspace.windowList() : [];
        for (var i = 0; i < wins.length; i++) {
            var w = wins[i];
            if (!w || !w.fullScreen) continue;
            var outName = (w.output && w.output.name) ? String(w.output.name) : "";
            out.push({
                output: outName,
                pid: Number(w.pid || 0),
                cls: String(w.resourceClass || ""),
                name: String(w.resourceName || ""),
                title: String(w.caption || "")
            });
        }
    } catch (e) {}
    try {
        callDBus(
            "com.local.LGUltraGearRGB",
            "/com/local/LGUltraGearRGB",
            "com.local.LGUltraGearRGB",
            "ReportFullscreenWindows",
            JSON.stringify(out)
        );
    } catch (e) {}
})();
"""


def trigger_kwin_fullscreen_probe(session_bus: Any) -> bool:
    """
    Run a one-shot KWin 6 script that enumerates all currently fullScreen windows
    along with their Wayland output name and PID, pushing the JSON snapshot back
    to `com.local.LGUltraGearRGB.ReportFullscreenWindows`.
    """
    if os.name == "nt" or session_bus is None:
        return False
    try:
        import dbus

        cache_dir = Path.home() / ".cache" / "luxpane"
        cache_dir.mkdir(parents=True, exist_ok=True)
        js_path = cache_dir / "kwin_xr_fs_probe.js"
        js_path.write_text(KWIN_FS_PROBE_JS, encoding="utf-8")

        kwin_obj = session_bus.get_object("org.kde.KWin", "/Scripting")
        kwin_iface = dbus.Interface(kwin_obj, "org.kde.kwin.Scripting")
        try:
            if bool(kwin_iface.isScriptLoaded(KWIN_FS_PLUGIN_NAME)):
                kwin_iface.unloadScript(KWIN_FS_PLUGIN_NAME)
        except Exception:
            pass
        sid = session_bus.call_blocking(
            "org.kde.KWin",
            "/Scripting",
            "org.kde.kwin.Scripting",
            "loadScript",
            "ss",
            (str(js_path), KWIN_FS_PLUGIN_NAME),
        )
        script_obj = session_bus.get_object("org.kde.KWin", f"/Scripting/Script{int(sid)}")
        dbus.Interface(script_obj, "org.kde.kwin.Script").run()
        return True
    except Exception:
        return False


def unload_kwin_fullscreen_probe(session_bus: Any) -> None:
    if os.name == "nt" or session_bus is None:
        return
    try:
        import dbus

        kwin_obj = session_bus.get_object("org.kde.KWin", "/Scripting")
        dbus.Interface(kwin_obj, "org.kde.kwin.Scripting").unloadScript(KWIN_FS_PLUGIN_NAME)
    except Exception:
        pass


def _pid_ancestors(pid: int) -> set[int]:
    """Return {pid} plus all ancestor PIDs up to init via /proc/<pid>/stat."""
    chain: set[int] = set()
    cur = int(pid)
    for _ in range(12):
        if cur <= 1 or cur in chain:
            break
        chain.add(cur)
        try:
            stat_txt = Path(f"/proc/{cur}/stat").read_text(encoding="utf-8", errors="ignore")
            rparen = stat_txt.rfind(")")
            if rparen < 0:
                break
            fields = stat_txt[rparen + 2 :].split()
            cur = int(fields[1])  # ppid
        except Exception:
            break
    return chain


def _norm_token(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())


def _window_matches_mpris_player(
    win: dict[str, Any],
    bus_name: str,
    player_pid: int,
    identity: str,
    desktop_entry: str,
) -> bool:
    win_pid = int(win.get("pid") or 0)
    if win_pid > 1 and player_pid > 1:
        w_chain = _pid_ancestors(win_pid)
        p_chain = _pid_ancestors(player_pid)
        if win_pid in p_chain or player_pid in w_chain:
            return True
        # Common parent (excluding systemd/init pid <= 2 and session systemd)
        shared = w_chain.intersection(p_chain)
        for sp in shared:
            try:
                comm = Path(f"/proc/{sp}/comm").read_text(encoding="utf-8", errors="ignore").strip().lower()
                if comm and comm not in ("systemd", "init", "plasmashell", "kwin_wayland", "bash", "zsh", "sh"):
                    return True
            except OSError:
                pass

    w_cls = _norm_token(win.get("cls", ""))
    w_name = _norm_token(win.get("name", ""))
    p_short = _norm_token(bus_name.replace("org.mpris.MediaPlayer2.", "").split(".")[0])
    p_ident = _norm_token(identity)
    p_desk = _norm_token(desktop_entry)

    win_tokens = [t for t in (w_cls, w_name) if len(t) >= 3]
    player_tokens = [t for t in (p_short, p_ident, p_desk) if len(t) >= 3]
    for wt in win_tokens:
        for pt in player_tokens:
            if wt in pt or pt in wt:
                return True
        # Chromium-based browsers register MPRIS under 'chromium' even for google-chrome / brave / vivaldi / edge
        if any(b in wt for b in ("chrome", "chromium", "brave", "vivaldi", "edge", "thorium")) and (
            "chromium" in p_short or "chrome" in p_short or "plasmabrowserintegration" in p_short
        ):
            return True
        if any(b in wt for b in BROWSER_TOKENS) and "plasmabrowserintegration" in p_short:
            return True
    return False


def pause_fullscreen_media_on_xr(
    fullscreen_windows: list[dict[str, Any]] | None = None,
    session_bus: Any = None,
) -> list[str]:
    """
    Pause Playing MPRIS media players ONLY if they belong to a window currently
    displayed full-screen specifically on a connected XR glasses output.
    Returns list of paused MPRIS bus names.
    """
    xr_conns = get_active_xr_connectors()
    if not xr_conns:
        return []

    fs_wins = fullscreen_windows if fullscreen_windows is not None else query_fullscreen_windows_fallback(session_bus)
    xr_fs_wins = [w for w in fs_wins if str(w.get("output", "")).strip().upper() in xr_conns]
    if not xr_fs_wins:
        return []

    paused: list[str] = []
    try:
        import dbus
        bus = session_bus or dbus.SessionBus()
        dbus_daemon = dbus.Interface(bus.get_object("org.freedesktop.DBus", "/org/freedesktop/DBus"), "org.freedesktop.DBus")
        player_names = [str(n) for n in dbus_daemon.ListNames() if str(n).startswith("org.mpris.MediaPlayer2.")]
        for bname in player_names:
            try:
                p_obj = bus.get_object(bname, "/org/mpris/MediaPlayer2")
                props = dbus.Interface(p_obj, "org.freedesktop.DBus.Properties")
                status = str(props.Get("org.mpris.MediaPlayer2.Player", "PlaybackStatus"))
                if status.lower() != "playing":
                    continue
                try:
                    p_pid = int(dbus_daemon.GetConnectionUnixProcessID(bname))
                except Exception:
                    p_pid = 0
                try:
                    ident = str(props.Get("org.mpris.MediaPlayer2", "Identity"))
                except Exception:
                    ident = ""
                try:
                    dentry = str(props.Get("org.mpris.MediaPlayer2", "DesktopEntry"))
                except Exception:
                    dentry = ""

                if any(_window_matches_mpris_player(w, bname, p_pid, ident, dentry) for w in xr_fs_wins):
                    player_iface = dbus.Interface(p_obj, "org.mpris.MediaPlayer2.Player")
                    player_iface.Pause()
                    paused.append(bname)
            except Exception:
                continue
    except Exception:
        pass
    return paused


# ---------------------------------------------------------------------------
# Background XR Wear Sensor Watcher (Inside luxpane.service)
# ---------------------------------------------------------------------------

class XRWearMonitor:
    """
    Monitors RayNeo proximity sensor (`0x65` offset 44) in the background, tracks
    the user's previous non-XR PipeWire audio sink, and triggers context-aware
    fullscreen media pause + audio restoration when glasses are removed.
    """

    def __init__(
        self,
        on_wear_changed: Callable[[bool], None] | None = None,
        on_persist_sink: Callable[[str], None] | None = None,
        get_fullscreen_windows: Callable[[], list[dict[str, Any]]] | None = None,
        set_glasses_power: Callable[[bool], None] | None = None,
    ) -> None:
        self._set_glasses_power = set_glasses_power
        self._powered_off_by_us = False
        self.config: dict[str, Any] = merge_xr_wear_config(None)
        self._on_wear_changed = on_wear_changed
        self._on_persist_sink = on_persist_sink
        self._get_fs_windows = get_fullscreen_windows
        self.is_worn: bool | None = None
        self.last_psensor: float = 0.0
        self.last_action_summary: str = ""
        self._pending_state: bool | None = None
        self._pending_since: float = 0.0
        self._paused_players: list[str] = []
        self._resume_epoch = 0
        self._last_label_node = ""
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def configure(self, raw: dict[str, Any] | None, dispatch_main: Callable[..., Any] | None = None) -> None:
        self.config = merge_xr_wear_config(raw)
        self._dispatch_main = dispatch_main
        if self.config.get("enabled", True):
            self.start()
        else:
            self.stop()

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run_loop, name="luxpane-xr-wear", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def refresh_xr_sink_label(self) -> None:
        if not self.config.get("label_audio_sink", True):
            return
        _default, sinks = list_pipewire_sinks()
        xr_hdmi = next((s for s in sinks if s.get("is_xr") and "hdmi" in str(s["name"]).lower()), None)
        if xr_hdmi and xr_hdmi["name"] != self._last_label_node:
            self._last_label_node = str(xr_hdmi["name"])
            ensure_xr_sink_label(self._last_label_node)

    def refresh_previous_sink_snapshot(self) -> str:
        """Record current default PipeWire sink whenever it is NOT the XR glasses."""
        default_name, sinks = list_pipewire_sinks()
        if not default_name or not sinks:
            return self.config.get("previous_audio_sink", "")
        cur = next((s for s in sinks if s["name"] == default_name or s["id"] == default_name), None)
        if cur and not cur.get("is_xr") and not cur.get("is_network"):
            prev = str(cur["name"])
            if prev and prev != self.config.get("previous_audio_sink"):
                self.config["previous_audio_sink"] = prev
                if self._on_persist_sink:
                    self._on_persist_sink(prev)
        elif not self.config.get("previous_audio_sink"):
            fallback = pick_best_fallback_non_xr_sink(sinks)
            if fallback:
                self.config["previous_audio_sink"] = fallback
        return str(self.config.get("previous_audio_sink", ""))

    def handle_external_wear_state(self, worn: bool) -> None:
        """Accept wear transition pushed over D-Bus by standalone rayneo_companion.py."""
        new_val = bool(worn)
        if self.is_worn is None:
            self.is_worn = new_val
            self._notify_state(new_val, trigger_actions=False)
            return
        if new_val != self.is_worn:
            self.is_worn = new_val
            self._notify_state(new_val, trigger_actions=True)

    def _notify_state(self, worn: bool, trigger_actions: bool) -> None:
        if trigger_actions and not worn and self.config.get("enabled", True):
            self._resume_epoch += 1
            threading.Thread(target=self._execute_removal_actions, args=(self._resume_epoch,), daemon=True).start()
            if self.config.get("power_off_when_removed", True):
                threading.Thread(target=self._power_off_after_delay, args=(self._resume_epoch,), daemon=True).start()
        elif trigger_actions and worn and self.config.get("enabled", True):
            self._resume_epoch += 1
            if self._powered_off_by_us and self.config.get("power_on_when_worn", True) and self._set_glasses_power:
                self._powered_off_by_us = False
                try:
                    self._set_glasses_power(True)
                except Exception:
                    pass
            if self._paused_players and self.config.get("resume_media_on_wear", True):
                threading.Thread(target=self._resume_after_delay, args=(self._resume_epoch,), daemon=True).start()
        if self._on_wear_changed:
            if getattr(self, "_dispatch_main", None):
                self._dispatch_main(self._on_wear_changed, worn)
            else:
                self._on_wear_changed(worn)

    def _wait_still_removed(self, epoch: int, seconds: float) -> bool:
        end = time.monotonic() + max(0.0, seconds)
        while time.monotonic() < end:
            if self._resume_epoch != epoch or self.is_worn is not False or self._stop.is_set():
                return False
            time.sleep(0.1)
        return self._resume_epoch == epoch and self.is_worn is False

    def _power_off_after_delay(self, epoch: int) -> None:
        if not self._set_glasses_power:
            return
        if not self._wait_still_removed(epoch, float(self.config.get("power_off_delay_min", 5.0)) * 60.0):
            return
        self._powered_off_by_us = True
        try:
            self._set_glasses_power(False)
            self.last_action_summary = "glasses powered off (idle off-head)"
        except Exception:
            self._powered_off_by_us = False

    def _execute_removal_actions(self, epoch: int = 0) -> None:
        actions: list[str] = []
        if self.config.get("restore_previous_audio", True):
            prev = str(self.config.get("previous_audio_sink", ""))
            switched, target = restore_audio_from_xr_if_default(prev)
            if switched:
                actions.append(f"restored audio -> {target}")
        if self.config.get("pause_fullscreen_media", True):
            if self._wait_still_removed(epoch, float(self.config.get("pause_delay_s", 0.0))):
                fs_wins = self._get_fs_windows() if self._get_fs_windows else None
                paused = pause_fullscreen_media_on_xr(fullscreen_windows=fs_wins)
                if paused:
                    self._paused_players = list(paused)
                    actions.append(f"paused {', '.join(paused)}")
        if actions:
            self.last_action_summary = "; ".join(actions)

    def _resume_after_delay(self, epoch: int) -> None:
        """Resume only the players this monitor paused, after the glasses stay on for the configured delay."""
        delay = float(self.config.get("resume_delay_s", 3.0))
        end = time.monotonic() + delay
        while time.monotonic() < end:
            if self._resume_epoch != epoch or not self.is_worn:
                return
            time.sleep(0.1)
        if self._resume_epoch != epoch or not self.is_worn:
            return
        names, self._paused_players = self._paused_players, []
        resumed: list[str] = []
        try:
            import dbus

            bus = dbus.SessionBus()
            for bname in names:
                try:
                    obj = bus.get_object(bname, "/org/mpris/MediaPlayer2")
                    props = dbus.Interface(obj, "org.freedesktop.DBus.Properties")
                    if str(props.Get("org.mpris.MediaPlayer2.Player", "PlaybackStatus")).lower() == "paused":
                        dbus.Interface(obj, "org.mpris.MediaPlayer2.Player").Play()
                        resumed.append(bname)
                except Exception:
                    continue
        except Exception:
            pass
        if resumed:
            self.last_action_summary = f"resumed {', '.join(resumed)}"

    def _feed_psensor(self, psensor: float, now: float) -> None:
        self.last_psensor = psensor
        worn_th = float(self.config.get("worn_threshold", 6000.0))
        off_th = float(self.config.get("off_threshold", 3500.0))
        debounce_s = float(self.config.get("debounce_ms", 650)) / 1000.0

        if self.is_worn is None:
            cand = psensor >= worn_th
            self.is_worn = cand
            self._pending_state = None
            self._notify_state(cand, trigger_actions=False)
            return

        if self.is_worn:
            cand = False if psensor <= off_th else True
        else:
            cand = True if psensor >= worn_th else False

        if cand == self.is_worn:
            self._pending_state = None
            return
        if self._pending_state != cand:
            self._pending_state = cand
            self._pending_since = now
            return
        if (now - self._pending_since) >= debounce_s:
            self.is_worn = cand
            self._pending_state = None
            self._notify_state(cand, trigger_actions=True)

    def _find_rayneo_path(self) -> str:
        for h in xr_glasses._scan_hidraw_devices():
            if (h["vid"], h["pid"]) in (("1bbb", "af50"), ("3941", "af50")):
                return h["path"]
        return ""

    def _run_loop(self) -> None:
        last_sink_poll = 0.0
        while not self._stop.is_set():
            now = time.monotonic()
            if (now - last_sink_poll) >= 2.5:
                last_sink_poll = now
                try:
                    self.refresh_previous_sink_snapshot()
                    self.refresh_xr_sink_label()
                except Exception:
                    pass

            if not self.config.get("enabled", True) or is_external_companion_holding_lock():
                self._stop.wait(2.0)
                continue

            dev_path = self._find_rayneo_path()
            if not dev_path:
                self.is_worn = None
                self._stop.wait(3.0)
                continue

            fd = -1
            try:
                with xr_glasses.RAYNEO_HID_LOCK:
                    fd = os.open(dev_path, os.O_RDWR | os.O_NONBLOCK)
                    # Required RayNeo Air 3s startup order: enable psensor (0x38 01) BEFORE OpenIMU (0x01)
                    pkt_ps = bytearray(64)
                    pkt_ps[0], pkt_ps[1], pkt_ps[2] = 0x66, 0x38, 0x01
                    os.write(fd, bytes(pkt_ps))
                time.sleep(0.04)
                with xr_glasses.RAYNEO_HID_LOCK:
                    pkt_imu = bytearray(64)
                    pkt_imu[0], pkt_imu[1] = 0x66, 0x01
                    os.write(fd, bytes(pkt_imu))

                last_pkt_ts = time.monotonic()
                while not self._stop.is_set() and self.config.get("enabled", True):
                    if is_external_companion_holding_lock():
                        break
                    t_now = time.monotonic()
                    if (t_now - last_sink_poll) >= 2.5:
                        last_sink_poll = t_now
                        try:
                            self.refresh_previous_sink_snapshot()
                            self.refresh_xr_sink_label()
                        except Exception:
                            pass

                    r, _, _ = select.select([fd], [], [], 0.10)
                    if not r:
                        if (time.monotonic() - last_pkt_ts) > 2.5:
                            # Re-kick IMU stream if glasses woke from standby
                            with xr_glasses.RAYNEO_HID_LOCK:
                                pkt_imu = bytearray(64)
                                pkt_imu[0], pkt_imu[1] = 0x66, 0x01
                                os.write(fd, bytes(pkt_imu))
                            last_pkt_ts = time.monotonic()
                        continue

                    latest_ps: float | None = None
                    for _ in range(64):
                        try:
                            raw = os.read(fd, 64)
                        except BlockingIOError:
                            break
                        if len(raw) == 64 and raw[0] == 0x99 and raw[1] == 0x65:
                            latest_ps = struct.unpack_from("<f", raw, 44)[0]
                            last_pkt_ts = time.monotonic()

                    if latest_ps is not None:
                        self._feed_psensor(latest_ps, time.monotonic())

                    # Sleep 45 ms between batch drains (~22 Hz) to keep CPU < 0.05%
                    self._stop.wait(0.045)
            except OSError:
                self.is_worn = None
                self._stop.wait(2.0)
            except Exception:
                self._stop.wait(2.0)
            finally:
                if fd >= 0:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
