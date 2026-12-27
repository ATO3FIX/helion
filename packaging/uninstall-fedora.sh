#!/usr/bin/env bash
# HELION Clean Uninstaller for Fedora Linux 45
#
# Usage:
#   sudo ./packaging/uninstall-fedora.sh [--purge-mok] [--keep-opt]

set -euo pipefail

PKG_NAME="helion-ec"
PKG_VER="1.0.0"
DKMS_SRC="/usr/src/${PKG_NAME}-${PKG_VER}"
INSTALL_DIR="/opt/helion"
MOK_DIR="/etc/pki/helion"

PURGE_MOK=0
KEEP_OPT=0

for arg in "$@"; do
    case "${arg}" in
        --purge-mok) PURGE_MOK=1 ;;
        --keep-opt)  KEEP_OPT=1 ;;
        -h|--help)
            echo "Usage: sudo $0 [--purge-mok] [--keep-opt]"
            exit 0
            ;;
        *)
            echo "[ERROR] Unknown option: ${arg}" >&2
            exit 1
            ;;
    esac
done

if [[ "${EUID}" -ne 0 ]]; then
    echo "[ERROR] Please run as root: sudo $0" >&2
    exit 1
fi

echo "================================================================="
echo " HELION Hardware Control Suite — Fedora 45 Uninstaller"
echo "================================================================="

echo "[1/5] Stopping and disabling heliond.service..."
systemctl disable --now heliond.service 2>/dev/null || true
rm -f /etc/systemd/system/heliond.service
systemctl daemon-reload || true

echo "[2/5] Unloading helion_ec module and removing DKMS registration..."
if lsmod | grep -qw helion_ec; then
    modprobe -r helion_ec || rmmod helion_ec || true
fi
if command -v dkms >/dev/null 2>&1; then
    dkms remove -m "${PKG_NAME}" -v "${PKG_VER}" --all 2>/dev/null || true
fi
rm -rf "${DKMS_SRC}"
depmod -a || true

echo "[3/5] Removing modprobe, udev, Polkit, and GNOME desktop integration..."
rm -f /etc/modprobe.d/helion-ec.conf
rm -f /etc/modules-load.d/helion-ec.conf
rm -f /etc/udev/rules.d/99-helion.rules
rm -f /usr/share/polkit-1/actions/org.helion.Daemon.policy
rm -f /usr/share/applications/helion.desktop
rm -f /usr/share/icons/hicolor/scalable/apps/helion.svg
rm -f /usr/local/bin/helion /usr/local/bin/helionctl

udevadm control --reload-rules || true
udevadm trigger --subsystem-match=hidraw || true
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database /usr/share/applications || true
command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true

echo "[4/5] Cleaning installed files..."
if [[ "${KEEP_OPT}" -eq 0 ]]; then
    rm -rf "${INSTALL_DIR}"
else
    echo "  Preserving ${INSTALL_DIR} (--keep-opt)."
fi

echo "[5/5] MOK signing keys..."
if [[ "${PURGE_MOK}" -eq 1 ]]; then
    if [[ -f "${MOK_DIR}/helion-mok.der" ]] && command -v mokutil >/dev/null 2>&1; then
        mokutil --delete "${MOK_DIR}/helion-mok.der" 2>/dev/null || true
    fi
    rm -rf "${MOK_DIR}"
    echo "  Removed ${MOK_DIR} (if MOK was enrolled, confirm deletion on next reboot)."
else
    echo "  Preserved ${MOK_DIR} (pass --purge-mok to remove MOK keys)."
fi

echo ""
echo "HELION has been cleanly uninstalled."
