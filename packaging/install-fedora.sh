#!/usr/bin/env bash
# HELION Full System Installer for Fedora Linux 45 Workstation
# Target: Acer Predator Helios Neo 16 AI (PHN16-73, board Macan_ARX, BIOS V1.28)
#
# Usage:
#   sudo ./packaging/install-fedora.sh [--skip-deps] [--skip-dkms] [--skip-mok] [--link-repo]

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
INSTALL_DIR="/opt/helion"
PKG_NAME="helion-ec"
PKG_VER="1.0.0"
DKMS_SRC="/usr/src/${PKG_NAME}-${PKG_VER}"
KVER="$(uname -r)"

SKIP_DEPS=0
SKIP_DKMS=0
SKIP_MOK=0
LINK_REPO=0

for arg in "$@"; do
    case "${arg}" in
        --skip-deps) SKIP_DEPS=1 ;;
        --skip-dkms) SKIP_DKMS=1 ;;
        --skip-mok)  SKIP_MOK=1 ;;
        --link-repo) LINK_REPO=1 ;;
        -h|--help)
            echo "Usage: sudo $0 [--skip-deps] [--skip-dkms] [--skip-mok] [--link-repo]"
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
echo " HELION Hardware Control Suite — Fedora 45 Installer"
echo " Target: Acer Predator PHN16-73 (Macan_ARX) | Kernel: ${KVER}"
echo "================================================================="

# 1. Verify Fedora & install build/runtime dependencies
if [[ -f /etc/os-release ]]; then
    # shellcheck disable=SC1091
    source /etc/os-release
    echo "[INFO] Detected OS: ${PRETTY_NAME:-Unknown}"
fi

if [[ "${SKIP_DEPS}" -eq 0 ]]; then
    echo "[1/7] Installing Fedora kernel build & Secure Boot dependencies..."
    dnf install -y \
        "kernel-devel-${KVER}" \
        kernel-headers \
        dkms \
        gcc \
        make \
        elfutils-libelf-devel \
        openssl \
        mokutil \
        xz \
        zstd \
        python3-gobject \
        gtk4 \
        webkitgtk6.0 \
        python3-psutil || {
            echo "[WARN] Exact kernel-devel-${KVER} not found in repos; installing latest kernel-devel..."
            dnf install -y kernel-devel dkms gcc make elfutils-libelf-devel openssl mokutil xz zstd
        }
else
    echo "[1/7] Skipping dnf dependency installation (--skip-deps)."
fi

# 2. Create helion hardware control group and add invoking user
echo "[2/7] Configuring 'helion' hardware access group..."
if ! getent group helion >/dev/null 2>&1; then
    groupadd --system helion
    echo "  Created system group 'helion'."
fi
TARGET_USER="${SUDO_USER:-}"
if [[ -n "${TARGET_USER}" && "${TARGET_USER}" != "root" ]]; then
    if ! id -nG "${TARGET_USER}" | grep -qw helion; then
        usermod -aG helion "${TARGET_USER}"
        echo "  Added user '${TARGET_USER}' to group 'helion' (re-login to apply)."
    fi
fi

# 3. Deploy HELION application tree to /opt/helion
echo "[3/7] Installing HELION suite into ${INSTALL_DIR}..."
if [[ "${LINK_REPO}" -eq 1 ]]; then
    rm -rf "${INSTALL_DIR}"
    ln -s "${REPO_ROOT}" "${INSTALL_DIR}"
    echo "  Symlinked ${INSTALL_DIR} -> ${REPO_ROOT}"
else
    install -d -m 0755 "${INSTALL_DIR}"
    for sub in daemon driver packaging ui tests CONTRACT.md README.md ARCHITECTURE.md helion; do
        if [[ -e "${REPO_ROOT}/${sub}" ]]; then
            cp -a "${REPO_ROOT}/${sub}" "${INSTALL_DIR}/"
        fi
    done
fi

if [[ -f "${INSTALL_DIR}/helion" ]]; then
    chmod 0755 "${INSTALL_DIR}/helion"
    ln -sf "${INSTALL_DIR}/helion" /usr/local/bin/helion
fi
if [[ -f "${INSTALL_DIR}/daemon/helionctl" ]]; then
    chmod 0755 "${INSTALL_DIR}/daemon/helionctl"
    ln -sf "${INSTALL_DIR}/daemon/helionctl" /usr/local/bin/helionctl
fi

# 4. Install modprobe, udev, Polkit, systemd, desktop & icon assets
echo "[4/7] Installing system integration files (modprobe, udev, systemd, Polkit, GNOME desktop)..."
install -D -m 0644 "${SCRIPT_DIR}/helion-ec.conf" /etc/modprobe.d/helion-ec.conf
install -d -m 0755 /etc/modules-load.d
echo "helion_ec" > /etc/modules-load.d/helion-ec.conf
chmod 0644 /etc/modules-load.d/helion-ec.conf

install -D -m 0644 "${SCRIPT_DIR}/99-helion.rules" /etc/udev/rules.d/99-helion.rules
install -D -m 0644 "${SCRIPT_DIR}/heliond.service" /etc/systemd/system/heliond.service
install -D -m 0644 "${SCRIPT_DIR}/org.helion.Daemon.policy" /usr/share/polkit-1/actions/org.helion.Daemon.policy
install -D -m 0644 "${SCRIPT_DIR}/helion.desktop" /usr/share/applications/helion.desktop
install -D -m 0644 "${SCRIPT_DIR}/helion.svg" /usr/share/icons/hicolor/scalable/apps/helion.svg

# 5. Prepare MOK keys BEFORE DKMS build so DKMS POST_BUILD can auto-sign
SB_ENABLED=0
if command -v mokutil >/dev/null 2>&1 && mokutil --sb-state 2>/dev/null | grep -qi "SecureBoot enabled"; then
    SB_ENABLED=1
fi

if [[ "${SKIP_MOK}" -eq 0 && "${SB_ENABLED}" -eq 1 ]]; then
    echo "[5/7] Secure Boot is ENABLED — preparing HELION MOK signing keys..."
    chmod 0755 "${SCRIPT_DIR}/sign-mok.sh"
    # Pre-generate & enroll MOK key (module signing happens again after DKMS build)
    "${SCRIPT_DIR}/sign-mok.sh" --kver "${KVER}" || true
else
    echo "[5/7] Secure Boot MOK pre-step skipped (SB_ENABLED=${SB_ENABLED}, SKIP_MOK=${SKIP_MOK})."
fi

# 6. Build and install helion_ec via DKMS
MOK_NEEDS_REBOOT=0
if [[ "${SKIP_DKMS}" -eq 0 ]]; then
    echo "[6/7] Registering and building helion_ec DKMS kernel module..."
    if dkms status -m "${PKG_NAME}" -v "${PKG_VER}" 2>/dev/null | grep -q "${PKG_NAME}"; then
        dkms remove -m "${PKG_NAME}" -v "${PKG_VER}" --all || true
    fi
    rm -rf "${DKMS_SRC}"
    install -d -m 0755 "${DKMS_SRC}"
    install -m 0644 "${REPO_ROOT}/driver/helion_ec.c" \
                    "${REPO_ROOT}/driver/helion_ec.h" \
                    "${REPO_ROOT}/driver/Makefile" \
                    "${REPO_ROOT}/driver/dkms.conf" \
                    "${DKMS_SRC}/"
    install -m 0755 "${REPO_ROOT}/driver/sign-helion-dkms.sh" "${DKMS_SRC}/"

    dkms add -m "${PKG_NAME}" -v "${PKG_VER}"

    # Determine target kernel with headers installed
    BUILD_KVER="${KVER}"
    if [[ ! -d "/lib/modules/${BUILD_KVER}/build" ]]; then
        ALT_KVER="$(ls -1 /usr/src/kernels 2>/dev/null | sort -V | tail -n 1 || true)"
        if [[ -n "${ALT_KVER}" ]]; then
            echo "[WARN] Headers for running kernel ${KVER} missing; building for installed kernel-devel ${ALT_KVER}."
            BUILD_KVER="${ALT_KVER}"
        else
            echo "[ERROR] No kernel headers found in /usr/src/kernels." >&2
            exit 1
        fi
    fi

    dkms build -m "${PKG_NAME}" -v "${PKG_VER}" -k "${BUILD_KVER}"
    dkms install -m "${PKG_NAME}" -v "${PKG_VER}" -k "${BUILD_KVER}" --force

    if [[ "${SKIP_MOK}" -eq 0 ]]; then
        "${SCRIPT_DIR}/sign-mok.sh" --kver "${BUILD_KVER}" --no-enroll || true
    fi

    depmod -a "${BUILD_KVER}"

    if [[ "${BUILD_KVER}" == "${KVER}" ]]; then
        if modprobe helion_ec 2>/dev/null; then
            echo "  [OK] helion_ec kernel module loaded cleanly!"
        else
            if [[ "${SB_ENABLED}" -eq 1 ]]; then
                echo "  [INFO] helion_ec built & signed; reboot required to enroll MOK before modprobe."
                MOK_NEEDS_REBOOT=1
            else
                echo "  [WARN] modprobe helion_ec did not load automatically; check dmesg | grep helion."
            fi
        fi
    else
        echo "  [INFO] helion_ec built for kernel ${BUILD_KVER}; reboot into ${BUILD_KVER} to load."
    fi
else
    echo "[6/7] Skipping DKMS build (--skip-dkms)."
fi

# 7. Reload udev, desktop caches, and enable heliond.service
echo "[7/7] Reloading udev rules, desktop caches, and enabling heliond.service..."
udevadm control --reload-rules || true
udevadm trigger --subsystem-match=hidraw --subsystem-match=platform --subsystem-match=hwmon || true
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database /usr/share/applications || true
command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true

systemctl daemon-reload
systemctl enable --now heliond.service || echo "[WARN] heliond.service enabled; check 'journalctl -u heliond -n 30'."

echo ""
echo "================================================================="
echo " HELION Installation Complete!"
echo "================================================================="
echo " Installed assets:"
echo "   - Kernel module:   DKMS ${PKG_NAME}/${PKG_VER} (helion_ec)"
echo "   - Modprobe config: /etc/modprobe.d/helion-ec.conf"
echo "   - udev rules:      /etc/udev/rules.d/99-helion.rules"
echo "   - Systemd daemon:  /etc/systemd/system/heliond.service"
echo "   - Polkit policy:   /usr/share/polkit-1/actions/org.helion.Daemon.policy"
echo "   - GNOME launcher:  /usr/share/applications/helion.desktop"
echo ""
echo " Next steps:"
if [[ "${MOK_NEEDS_REBOOT}" -eq 1 ]]; then
    echo "   1. REBOOT now and enroll the HELION MOK key in the blue UEFI MOK Manager."
    echo "   2. After reboot, verify: ls /sys/devices/platform/helion-ec/ && helionctl doctor"
else
    echo "   1. Log out & back in (if added to 'helion' group) for passwordless HID/EC access."
    echo "   2. Verify status: helionctl doctor && helionctl status"
fi
echo "   3. Launch the GUI from GNOME Activities ('HELION') or run: helion"
echo "================================================================="
