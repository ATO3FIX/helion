#!/usr/bin/env bash
# HELION Universal Multi-Distro Installer for Linux
# Supports: Fedora/Nobara/RHEL (dnf), Arch/CachyOS/EndeavourOS/Manjaro (pacman),
#           Ubuntu/Debian/Pop!_OS/Linux Mint (apt), openSUSE Tumbleweed/Leap (zypper)
#
# Target: Acer Predator & Nitro Gaming v4 laptops (Intel & AMD)
#
# Usage:
#   sudo ./packaging/install.sh [--skip-deps] [--skip-dkms] [--skip-mok] [--link-repo]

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

# Detect Linux distribution family via /etc/os-release + package manager fallback
DISTRO_ID="unknown"
DISTRO_LIKE=""
DISTRO_PRETTY="Linux"
if [[ -f /etc/os-release ]]; then
    # shellcheck disable=SC1091
    source /etc/os-release
    DISTRO_ID="${ID:-unknown}"
    DISTRO_LIKE="${ID_LIKE:-}"
    DISTRO_PRETTY="${PRETTY_NAME:-Linux}"
fi

detect_family() {
    local check=" ${DISTRO_ID} ${DISTRO_LIKE} "
    case "${check}" in
        *" fedora "*|*" rhel "*|*" centos "*|*" nobara "*|*" bazzite "*|*" rocky "*|*" almalinux "*)
            echo "fedora" ;;
        *" arch "*|*" cachyos "*|*" endeavouros "*|*" manjaro "*|*" garuda "*|*" steamos "*)
            echo "arch" ;;
        *" ubuntu "*|*" debian "*|*" pop "*|*" linuxmint "*|*" elementary "*|*" zorin "*|*" kali "*)
            echo "debian" ;;
        *" opensuse "*|*" suse "*|*" opensuse-tumbleweed "*|*" opensuse-leap "*)
            echo "opensuse" ;;
        *)
            if command -v dnf >/dev/null 2>&1; then
                echo "fedora"
            elif command -v pacman >/dev/null 2>&1; then
                echo "arch"
            elif command -v apt-get >/dev/null 2>&1; then
                echo "debian"
            elif command -v zypper >/dev/null 2>&1; then
                echo "opensuse"
            else
                echo "unknown"
            fi
            ;;
    esac
}

FAMILY="$(detect_family)"

echo "================================================================="
echo " HELION Hardware Control Suite — Universal Linux Installer"
echo " Distro: ${DISTRO_PRETTY} (family: ${FAMILY}) | Kernel: ${KVER}"
echo "================================================================="

install_deps_fedora() {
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
        libadwaita \
        webkitgtk6.0 \
        python3-psutil \
        python3-dbus \
        pciutils \
        nvme-cli \
        smartmontools || {
            echo "[WARN] Exact kernel-devel-${KVER} not found; installing latest kernel-devel..."
            dnf install -y kernel-devel dkms gcc make elfutils-libelf-devel openssl mokutil xz zstd \
                python3-gobject gtk4 libadwaita webkitgtk6.0 python3-psutil python3-dbus
        }
}

install_deps_arch() {
    local hdr_pkg="linux-headers"
    case "${KVER}" in
        *lts*)     hdr_pkg="linux-lts-headers" ;;
        *zen*)     hdr_pkg="linux-zen-headers" ;;
        *hardened*) hdr_pkg="linux-hardened-headers" ;;
        *cachyos*) hdr_pkg="linux-cachyos-headers" ;;
    esac
    pacman -Sy --needed --noconfirm \
        "${hdr_pkg}" \
        dkms \
        base-devel \
        openssl \
        mokutil \
        xz \
        zstd \
        python \
        python-gobject \
        python-psutil \
        python-dbus \
        gtk4 \
        libadwaita \
        webkitgtk-6.0 \
        pciutils \
        nvme-cli \
        smartmontools || {
            echo "[WARN] '${hdr_pkg}' unavailable; falling back to 'linux-headers'..."
            pacman -S --needed --noconfirm linux-headers dkms base-devel openssl mokutil xz zstd \
                python-gobject python-psutil python-dbus gtk4 libadwaita webkitgtk-6.0
        }
}

install_deps_debian() {
    apt-get update
    apt-get install -y \
        "linux-headers-${KVER}" \
        dkms \
        build-essential \
        libelf-dev \
        openssl \
        mokutil \
        xz-utils \
        zstd \
        python3 \
        python3-gi \
        python3-gi-cairo \
        python3-psutil \
        python3-dbus \
        gir1.2-gtk-4.0 \
        gir1.2-adw-1 \
        gir1.2-webkit-6.0 \
        pciutils \
        nvme-cli \
        smartmontools || {
            echo "[WARN] Exact linux-headers-${KVER} not found; installing linux-headers-generic..."
            apt-get install -y linux-headers-amd64 || apt-get install -y linux-headers-generic || true
            apt-get install -y dkms build-essential libelf-dev openssl mokutil xz-utils zstd \
                python3 python3-gi python3-gi-cairo python3-psutil python3-dbus \
                gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-webkit-6.0
        }
}

install_deps_opensuse() {
    zypper --non-interactive install -y \
        kernel-default-devel \
        dkms \
        gcc \
        make \
        libelf-devel \
        openssl \
        mokutil \
        xz \
        zstd \
        python3-gobject \
        python3-psutil \
        python3-dbus-python \
        typelib-1_0-Gtk-4_0 \
        typelib-1_0-Adw-1 \
        typelib-1_0-WebKit-6_0 \
        pciutils \
        nvme-cli \
        smartmontools || {
            echo "[WARN] Some optional openSUSE packages unavailable; continuing..."
        }
}

# 1. Install build & runtime dependencies
if [[ "${SKIP_DEPS}" -eq 0 ]]; then
    echo "[1/7] Installing dependencies for ${FAMILY}..."
    case "${FAMILY}" in
        fedora)   install_deps_fedora ;;
        arch)     install_deps_arch ;;
        debian)   install_deps_debian ;;
        opensuse) install_deps_opensuse ;;
        *)
            echo "[WARN] Unrecognized distro '${DISTRO_ID}'. Please install manually:"
            echo "       kernel headers, dkms, gcc, make, openssl, mokutil, xz, zstd,"
            echo "       python3, python3-gobject/gi, python3-psutil, gtk4, libadwaita, webkitgtk-6.0"
            ;;
    esac
else
    echo "[1/7] Skipping dependency installation (--skip-deps)."
fi

# 2. Create helion hardware control group and add invoking user
echo "[2/7] Configuring 'helion' hardware access group..."
if ! getent group helion >/dev/null 2>&1; then
    groupadd --system helion
    echo "  Created system group 'helion'."
fi
TARGET_USER="${SUDO_USER:-}"
if [[ -z "${TARGET_USER}" && -n "${PKEXEC_UID:-}" ]]; then
    TARGET_USER="$(id -nu "${PKEXEC_UID}" 2>/dev/null || true)"
fi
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
echo "[4/7] Installing system integration files (modprobe, udev, systemd, Polkit, desktop)..."
install -D -m 0644 "${SCRIPT_DIR}/helion-ec.conf" /etc/modprobe.d/helion-ec.conf
install -d -m 0755 /etc/modules-load.d
echo "helion_ec" > /etc/modules-load.d/helion-ec.conf
chmod 0644 /etc/modules-load.d/helion-ec.conf

install -D -m 0644 "${SCRIPT_DIR}/99-helion.rules" /etc/udev/rules.d/99-helion.rules
install -D -m 0644 "${SCRIPT_DIR}/heliond.service" /etc/systemd/system/heliond.service
install -D -m 0644 "${SCRIPT_DIR}/org.helion.Daemon.policy" /usr/share/polkit-1/actions/org.helion.Daemon.policy
install -D -m 0644 "${SCRIPT_DIR}/helion.desktop" /usr/share/applications/helion.desktop
install -D -m 0644 "${SCRIPT_DIR}/helion.svg" /usr/share/icons/hicolor/scalable/apps/helion.svg

# 5. Prepare Secure Boot MOK check
SB_ENABLED=0
if command -v mokutil >/dev/null 2>&1 && mokutil --sb-state 2>/dev/null | grep -qi "SecureBoot enabled"; then
    SB_ENABLED=1
fi

if [[ "${SKIP_MOK}" -eq 0 && "${SB_ENABLED}" -eq 1 ]]; then
    echo "[5/7] Secure Boot is ENABLED — DKMS will sign helion_ec.ko with its local MOK key."
else
    echo "[5/7] Secure Boot MOK check complete (SB_ENABLED=${SB_ENABLED}, SKIP_MOK=${SKIP_MOK})."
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

    BUILD_KVER="${KVER}"
    if [[ ! -d "/lib/modules/${BUILD_KVER}/build" ]]; then
        ALT_KVER="$(ls -1 /usr/src/kernels /usr/src/linux-headers-* 2>/dev/null | sort -V | tail -n 1 || true)"
        if [[ -n "${ALT_KVER}" && -d "/lib/modules/${ALT_KVER}/build" ]]; then
            echo "[WARN] Headers for running kernel ${KVER} missing; building for ${ALT_KVER}."
            BUILD_KVER="${ALT_KVER}"
        else
            echo "[ERROR] No kernel headers found for ${KVER}." >&2
            exit 1
        fi
    fi

    dkms build -m "${PKG_NAME}" -v "${PKG_VER}" -k "${BUILD_KVER}"
    dkms install -m "${PKG_NAME}" -v "${PKG_VER}" -k "${BUILD_KVER}" --force
    depmod -a "${BUILD_KVER}"

    if [[ "${BUILD_KVER}" == "${KVER}" ]]; then
        if modprobe helion_ec 2>/dev/null; then
            echo "  [OK] helion_ec kernel module loaded cleanly!"
        elif [[ "${SB_ENABLED}" -eq 1 ]]; then
            echo "  [INFO] helion_ec built & signed; enroll /var/lib/dkms/mok.pub and reboot to load."
            MOK_NEEDS_REBOOT=1
        else
            echo "  [WARN] modprobe helion_ec did not load automatically; check: dmesg | grep helion"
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
echo " HELION Installation Complete! (${DISTRO_PRETTY})"
echo "================================================================="
echo " Next steps:"
if [[ "${MOK_NEEDS_REBOOT}" -eq 1 && -f /var/lib/dkms/mok.pub ]]; then
    echo "   1. Enroll the DKMS Secure Boot key once:"
    echo "        sudo mokutil --import /var/lib/dkms/mok.pub"
    echo "   2. Reboot and confirm in the blue UEFI MOK Manager screen."
    echo "   3. Verify: helion doctor && helion ctl status"
else
    echo "   1. Log out & back in (if added to 'helion' group) for passwordless HID/EC access."
    echo "   2. Verify status: helion doctor && helion ctl status"
fi
echo "   3. Launch HELION from your application menu or run: helion"
echo "================================================================="
