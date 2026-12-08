#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SYSTEMD_USER_DIR="${HOME}/.config/systemd/user"
MODE="${1:-auto}"

install_daemon() {
    echo "Installing session D-Bus service (lg-ultragear-rgb.service)..."
    mkdir -p "${SYSTEMD_USER_DIR}"
    sed "s|__INSTALL_DIR__|${REPO_DIR}|g" \
        "${REPO_DIR}/systemd/lg-ultragear-rgb.service.in" \
        > "${SYSTEMD_USER_DIR}/lg-ultragear-rgb.service"
    systemctl --user daemon-reload
    systemctl --user enable lg-ultragear-rgb.service
    systemctl --user restart lg-ultragear-rgb.service
}

install_kde() {
    if command -v kpackagetool6 >/dev/null 2>&1; then
        echo "Installing KDE Plasma 6 applet (com.local.lgultragearrgb)..."
        kpackagetool6 -t Plasma/Applet -i "${REPO_DIR}/plasmoid" 2>/dev/null \
            || kpackagetool6 -t Plasma/Applet -u "${REPO_DIR}/plasmoid"
    else
        echo "Skipping KDE Plasma 6 applet (kpackagetool6 not found)."
    fi
}

install_gnome() {
    local ext_uuid="lg-ultragear-rgb@16bit.io"
    local dest="${HOME}/.local/share/gnome-shell/extensions/${ext_uuid}"
    echo "Installing GNOME Shell extension to ${dest}..."
    mkdir -p "${dest}"
    cp -r "${REPO_DIR}/gnome-extension/${ext_uuid}/"* "${dest}/"
    if command -v gnome-extensions >/dev/null 2>&1; then
        gnome-extensions enable "${ext_uuid}" 2>/dev/null || true
    fi
    echo "Note: Log out and back in on Wayland GNOME if installing for the first time,"
    echo "      then run: gnome-extensions enable ${ext_uuid}"
}

install_waybar() {
    local out_dir="${HOME}/.config/lg-ultragear-rgb"
    mkdir -p "${out_dir}"
    sed "s|__INSTALL_DIR__|${REPO_DIR}|g" \
        "${REPO_DIR}/waybar/waybar-config.snippet.jsonc" \
        > "${out_dir}/waybar-config.jsonc"
    echo "Generated Waybar module snippet at: ${out_dir}/waybar-config.jsonc"
    echo "See ${REPO_DIR}/waybar/README.md for Hyprland/Sway window rules and CSS."
}

install_tray() {
    echo "Installing StatusNotifier / XEmbed system tray service (lg-ultragear-rgb-tray.service)..."
    mkdir -p "${SYSTEMD_USER_DIR}"
    sed "s|__INSTALL_DIR__|${REPO_DIR}|g" \
        "${REPO_DIR}/systemd/lg-ultragear-rgb-tray.service.in" \
        > "${SYSTEMD_USER_DIR}/lg-ultragear-rgb-tray.service"
    systemctl --user daemon-reload
    systemctl --user enable lg-ultragear-rgb-tray.service
    systemctl --user restart lg-ultragear-rgb-tray.service
}

install_daemon

case "${MODE}" in
    --kde)
        install_kde
        ;;
    --gnome)
        install_gnome
        ;;
    --waybar)
        install_waybar
        ;;
    --tray)
        install_tray
        ;;
    --all)
        install_kde
        install_gnome
        install_waybar
        ;;
    auto|*)
        desktop_upper="$(echo "${XDG_CURRENT_DESKTOP:-}" | tr '[:lower:]' '[:upper:]')"
        if [[ "${desktop_upper}" == *"KDE"* ]]; then
            install_kde
        elif [[ "${desktop_upper}" == *"GNOME"* ]]; then
            install_gnome
        elif [[ "${desktop_upper}" == *"HYPRLAND"* || "${desktop_upper}" == *"SWAY"* || "${desktop_upper}" == *"NIRI"* ]]; then
            install_waybar
        else
            echo "Desktop '${XDG_CURRENT_DESKTOP:-unknown}' detected; pass --kde, --gnome, --waybar, or --tray to install a UI frontend."
        fi
        ;;
esac

echo ""
echo "Done. Ensure udev permissions are installed for non-root USB/HID/I2C access:"
echo "  sudo cp \"${REPO_DIR}/udev/70-monitor-rgb.rules\" /etc/udev/rules.d/70-monitor-rgb.rules"
echo "  sudo udevadm control --reload-rules && sudo udevadm trigger"
