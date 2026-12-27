#!/usr/bin/env bash
# HELION Multi-Distro Native Package & Universal Installer Builder
# Produces ready-to-install artifacts for GitHub Releases:
#   1. helion-<ver>-1.fedora.noarch.rpm    (Fedora / Nobara / RHEL / Rocky / AlmaLinux)
#   2. helion-<ver>-1.opensuse.noarch.rpm  (openSUSE Tumbleweed / Leap)
#   3. helion_<ver>-1_all.deb              (Ubuntu / Debian / Pop!_OS / Linux Mint)
#   4. helion-<ver>-1-any.pkg.tar.zst      (Arch Linux / CachyOS / EndeavourOS / Manjaro)
#   5. helion-<ver>-linux-installer.run    (Universal self-extracting installer for any distro)
#   6. SHA256SUMS.txt
#
# Usage:
#   bash packaging/build-packages.sh [--version 3.2.1] [--out dist] [--only fedora,opensuse,deb,arch,run]

set -euo pipefail
umask 022

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

PKG_NAME="helion"
DKMS_NAME="helion-ec"
DKMS_VER="1.0.0"
PKG_REL="1"
DEFAULT_VER="$(python3 -c 'import re, pathlib; s = pathlib.Path("'"${REPO_ROOT}/daemon/heliond/__init__.py"'").read_text(); m = re.search(r"__version__\s*=\s*\"([^\"]+)\"", s); print(m.group(1) if m else "3.2.1")')"
PKG_VER="${DEFAULT_VER}"
OUT_DIR="${REPO_ROOT}/dist"
ONLY_TARGETS="fedora,opensuse,deb,arch,run"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --version)
            PKG_VER="${2#v}"
            shift 2
            ;;
        --out)
            OUT_DIR="$2"
            shift 2
            ;;
        --only)
            ONLY_TARGETS="$2"
            shift 2
            ;;
        -h|--help)
            echo "Usage: $0 [--version <ver>] [--out <dir>] [--only fedora,opensuse,deb,arch,run]"
            exit 0
            ;;
        *)
            echo "[ERROR] Unknown option: $1" >&2
            exit 1
            ;;
    esac
done

want_target() {
    local t="$1"
    [[ ",${ONLY_TARGETS}," == *",${t},"* ]]
}

mkdir -p "${OUT_DIR}"
OUT_DIR="$(cd "${OUT_DIR}" && pwd)"
WORK_DIR="$(mktemp -d -t helion-pkgbuild-XXXXXX)"
trap 'rm -rf "${WORK_DIR}"' EXIT

echo "================================================================="
echo " HELION Package Builder — Version ${PKG_VER}-${PKG_REL}"
echo " Output : ${OUT_DIR}"
echo " Targets: ${ONLY_TARGETS}"
echo "================================================================="

# Build clean application payload tree (no .git, __pycache__, keys, state, dist)
APP_STAGE="${WORK_DIR}/app-stage"
mkdir -p "${APP_STAGE}"

copy_clean_app() {
    local dest="$1"
    mkdir -p "${dest}"
    tar -C "${REPO_ROOT}" \
        --exclude='.git' \
        --exclude='.github' \
        --exclude='__pycache__' \
        --exclude='*.pyc' \
        --exclude='*.pyo' \
        --exclude='*.so' \
        --exclude='*.ko' \
        --exclude='*.ko.*' \
        --exclude='*.o' \
        --exclude='*.mod*' \
        --exclude='*.cmd' \
        --exclude='*.key' \
        --exclude='*.pem' \
        --exclude='*.der' \
        --exclude='*.crt' \
        --exclude='*.hash' \
        --exclude='*.sock' \
        --exclude='state.json' \
        --exclude='profiles.json' \
        --exclude='dist' \
        --exclude='build' \
        --exclude='.DS_Store' \
        -cf - \
        daemon driver packaging ui tests helion README.md LICENSE ARCHITECTURE.md CONTRACT.md CHANGELOG.md \
        | tar -C "${dest}" -xf -

    chmod 0755 "${dest}/helion" \
               "${dest}/daemon/helionctl" \
               "${dest}/driver/sign-helion-dkms.sh" \
               "${dest}/packaging/"*.sh
    find "${dest}" -type d -exec chmod 0755 {} +
}

copy_clean_app "${APP_STAGE}"

# Helper to populate an FHS rootfs layout for native packages (.rpm, .deb, .pkg.tar.zst)
populate_fhs_root() {
    local root="$1"
    local variant="$2"  # fedora | opensuse | deb | arch

    rm -rf "${root}"
    mkdir -p "${root}/opt/helion"
    cp -a "${APP_STAGE}/." "${root}/opt/helion/"

    # DKMS source tree
    mkdir -p "${root}/usr/src/${DKMS_NAME}-${DKMS_VER}"
    install -m 0644 \
        "${REPO_ROOT}/driver/helion_ec.c" \
        "${REPO_ROOT}/driver/helion_ec.h" \
        "${REPO_ROOT}/driver/Makefile" \
        "${REPO_ROOT}/driver/dkms.conf" \
        "${root}/usr/src/${DKMS_NAME}-${DKMS_VER}/"
    install -m 0755 "${REPO_ROOT}/driver/sign-helion-dkms.sh" \
        "${root}/usr/src/${DKMS_NAME}-${DKMS_VER}/"

    # CLI launchers in /usr/bin (no /usr/local dependency in native distro packages)
    mkdir -p "${root}/usr/bin"
    ln -sfn "/opt/helion/helion" "${root}/usr/bin/helion"
    ln -sfn "/opt/helion/daemon/helionctl" "${root}/usr/bin/helionctl"

    # Desktop entry (rewrite Exec to /usr/bin/helion inside native packages)
    mkdir -p "${root}/usr/share/applications"
    sed 's|^Exec=.*|Exec=/usr/bin/helion|' "${REPO_ROOT}/packaging/helion.desktop" \
        > "${root}/usr/share/applications/helion.desktop"
    chmod 0644 "${root}/usr/share/applications/helion.desktop"

    # Icon & Polkit policy
    mkdir -p "${root}/usr/share/icons/hicolor/scalable/apps"
    install -m 0644 "${REPO_ROOT}/packaging/helion.svg" \
        "${root}/usr/share/icons/hicolor/scalable/apps/helion.svg"

    mkdir -p "${root}/usr/share/polkit-1/actions"
    install -m 0644 "${REPO_ROOT}/packaging/org.helion.Daemon.policy" \
        "${root}/usr/share/polkit-1/actions/org.helion.Daemon.policy"

    # Distro-specific systemd / udev / modprobe / modules-load paths
    if [[ "${variant}" == "deb" ]]; then
        mkdir -p "${root}/lib/systemd/system"
        install -m 0644 "${REPO_ROOT}/packaging/heliond.service" \
            "${root}/lib/systemd/system/heliond.service"
        mkdir -p "${root}/etc/udev/rules.d" "${root}/etc/modprobe.d" "${root}/etc/modules-load.d"
        install -m 0644 "${REPO_ROOT}/packaging/99-helion.rules" "${root}/etc/udev/rules.d/99-helion.rules"
        install -m 0644 "${REPO_ROOT}/packaging/helion-ec.conf" "${root}/etc/modprobe.d/helion-ec.conf"
        printf 'helion_ec\n' > "${root}/etc/modules-load.d/helion-ec.conf"
        chmod 0644 "${root}/etc/modules-load.d/helion-ec.conf"
    elif [[ "${variant}" == "arch" ]]; then
        mkdir -p "${root}/usr/lib/systemd/system" "${root}/usr/lib/udev/rules.d" \
                 "${root}/usr/lib/modprobe.d" "${root}/usr/lib/modules-load.d"
        install -m 0644 "${REPO_ROOT}/packaging/heliond.service" \
            "${root}/usr/lib/systemd/system/heliond.service"
        install -m 0644 "${REPO_ROOT}/packaging/99-helion.rules" \
            "${root}/usr/lib/udev/rules.d/99-helion.rules"
        install -m 0644 "${REPO_ROOT}/packaging/helion-ec.conf" \
            "${root}/usr/lib/modprobe.d/helion-ec.conf"
        printf 'helion_ec\n' > "${root}/usr/lib/modules-load.d/helion-ec.conf"
        chmod 0644 "${root}/usr/lib/modules-load.d/helion-ec.conf"
    else
        # Fedora & openSUSE RPM layout
        mkdir -p "${root}/usr/lib/systemd/system"
        install -m 0644 "${REPO_ROOT}/packaging/heliond.service" \
            "${root}/usr/lib/systemd/system/heliond.service"
        mkdir -p "${root}/etc/udev/rules.d" "${root}/etc/modprobe.d" "${root}/etc/modules-load.d"
        install -m 0644 "${REPO_ROOT}/packaging/99-helion.rules" "${root}/etc/udev/rules.d/99-helion.rules"
        install -m 0644 "${REPO_ROOT}/packaging/helion-ec.conf" "${root}/etc/modprobe.d/helion-ec.conf"
        printf 'helion_ec\n' > "${root}/etc/modules-load.d/helion-ec.conf"
        chmod 0644 "${root}/etc/modules-load.d/helion-ec.conf"
    fi
}

# Shared non-fatal post-install & pre-remove shell bodies
POST_INSTALL_BODY="$(cat <<'EOF'
getent group helion >/dev/null 2>&1 || groupadd --system helion || true

TARGET_USER="${SUDO_USER:-}"
if [ -z "${TARGET_USER}" ] && [ -n "${PKEXEC_UID:-}" ]; then
    TARGET_USER="$(id -nu "${PKEXEC_UID}" 2>/dev/null || true)"
fi
if [ -z "${TARGET_USER}" ]; then
    TARGET_USER="$(awk -F: '$3 >= 1000 && $3 < 65000 && $7 !~ /(nologin|false)$/ {print $1; exit}' /etc/passwd 2>/dev/null || true)"
fi
if [ -n "${TARGET_USER}" ] && [ "${TARGET_USER}" != "root" ]; then
    id -nG "${TARGET_USER}" 2>/dev/null | grep -qw helion || usermod -aG helion "${TARGET_USER}" 2>/dev/null || true
fi

KVER="$(uname -r)"
if command -v dkms >/dev/null 2>&1 && [ -d "/lib/modules/${KVER}/build" ]; then
    dkms remove -m helion-ec -v 1.0.0 --all >/dev/null 2>&1 || true
    dkms add -m helion-ec -v 1.0.0 >/dev/null 2>&1 || true
    dkms build -m helion-ec -v 1.0.0 -k "${KVER}" >/dev/null 2>&1 || echo "[HELION] Note: DKMS build skipped or failed; run 'sudo helion install-driver' for details."
    dkms install -m helion-ec -v 1.0.0 -k "${KVER}" --force >/dev/null 2>&1 || true
    depmod -a "${KVER}" >/dev/null 2>&1 || true
    modprobe helion_ec >/dev/null 2>&1 || true
else
    echo "[HELION] Note: kernel headers for ${KVER} not found yet. Install kernel headers and run 'sudo helion install-driver' to enable EC fan/WMI control."
fi

command -v udevadm >/dev/null 2>&1 && udevadm control --reload-rules >/dev/null 2>&1 || true
command -v udevadm >/dev/null 2>&1 && udevadm trigger --subsystem-match=hidraw --subsystem-match=platform --subsystem-match=hwmon >/dev/null 2>&1 || true
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database /usr/share/applications >/dev/null 2>&1 || true
command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor >/dev/null 2>&1 || true
command -v systemctl >/dev/null 2>&1 && systemctl daemon-reload >/dev/null 2>&1 || true
command -v systemctl >/dev/null 2>&1 && systemctl enable --now heliond.service >/dev/null 2>&1 || true
EOF
)"

PRE_REMOVE_BODY="$(cat <<'EOF'
command -v systemctl >/dev/null 2>&1 && systemctl disable --now heliond.service >/dev/null 2>&1 || true
command -v modprobe >/dev/null 2>&1 && modprobe -r helion_ec >/dev/null 2>&1 || true
command -v dkms >/dev/null 2>&1 && dkms remove -m helion-ec -v 1.0.0 --all >/dev/null 2>&1 || true
EOF
)"

build_rpm() {
    local variant="$1"  # fedora | opensuse
    local req_line rec_line out_name rpm_top fhs

    if ! command -v rpmbuild >/dev/null 2>&1; then
        echo "[ERROR] rpmbuild is required to build ${variant} RPM" >&2
        exit 1
    fi

    if [[ "${variant}" == "fedora" ]]; then
        req_line="Requires: python3, python3-gobject, gtk4, libadwaita, webkitgtk6.0, python3-psutil, python3-dbus, dkms, gcc, make, openssl, mokutil, pciutils, xz, zstd"
        rec_line="Recommends: kernel-devel, nvme-cli, smartmontools, gnome-shell-extension-appindicator"
        out_name="${PKG_NAME}-${PKG_VER}-${PKG_REL}.fedora.noarch.rpm"
    else
        req_line="Requires: python3, python3-gobject, python3-psutil, python3-dbus-python, typelib-1_0-Gtk-4_0, typelib-1_0-Adw-1, typelib-1_0-WebKit-6_0, dkms, gcc, make, openssl, mokutil, pciutils, xz, zstd"
        rec_line="Recommends: kernel-default-devel, nvme-cli, smartmontools"
        out_name="${PKG_NAME}-${PKG_VER}-${PKG_REL}.opensuse.noarch.rpm"
    fi

    echo "[BUILD] ${out_name} ..."
    rpm_top="${WORK_DIR}/rpm-${variant}"
    fhs="${WORK_DIR}/fhs-${variant}"
    populate_fhs_root "${fhs}" "${variant}"
    mkdir -p "${rpm_top}"/{BUILD,BUILDROOT,RPMS,SOURCES,SPECS,SRPMS,tmp}

    cat > "${rpm_top}/SPECS/${PKG_NAME}.spec" <<SPEC
%global __os_install_post %{nil}
%global _binaries_in_noarch_packages_terminate_build 0
%global debug_package %{nil}
%global source_date_epoch_from_changelog 0

Name:           ${PKG_NAME}
Version:        ${PKG_VER}
Release:        ${PKG_REL}.${variant}
Summary:        HELION Hardware Control Suite & Kernel Driver for Acer Predator/Nitro Laptops
License:        Proprietary AND GPL-2.0-or-later
URL:            https://github.com/ATO3FIX/helion
BuildArch:      noarch
AutoReqProv:    no
${req_line}
${rec_line}

%description
HELION replaces Windows-only PredatorSense / NitroSense on Linux with the
helion_ec universal Acer Gaming v4 DKMS kernel driver, zero-dependency
heliond telemetry/overclocking daemon, native ENEK5130 I2C-HID RGB studio,
Wayland-native NVIDIA NVML overclocking & V/F curve editor, CPU/GPU stress
tests & benchmarks, adaptive thermal-paced Auto-OC scanner, and a bespoke
GTK4 + WebKitGTK 6.0 desktop cockpit.

%prep
# Payload staged directly in %%install

%build
# Pure Python/Web/DKMS source package

%install
rm -rf %{buildroot}
mkdir -p %{buildroot}
cp -a "${fhs}/." %{buildroot}/

%post
${POST_INSTALL_BODY}

%preun
if [ "\$1" -eq 0 ]; then
${PRE_REMOVE_BODY}
fi

%postun
command -v systemctl >/dev/null 2>&1 && systemctl daemon-reload >/dev/null 2>&1 || true
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database /usr/share/applications >/dev/null 2>&1 || true
command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor >/dev/null 2>&1 || true

%files
/opt/helion
/usr/src/${DKMS_NAME}-${DKMS_VER}
/usr/bin/helion
/usr/bin/helionctl
/usr/share/applications/helion.desktop
/usr/share/icons/hicolor/scalable/apps/helion.svg
/usr/share/polkit-1/actions/org.helion.Daemon.policy
/usr/lib/systemd/system/heliond.service
%config(noreplace) /etc/udev/rules.d/99-helion.rules
%config(noreplace) /etc/modprobe.d/helion-ec.conf
%config(noreplace) /etc/modules-load.d/helion-ec.conf
SPEC

    TMPDIR="${rpm_top}/tmp" rpmbuild --define "_topdir ${rpm_top}" --define "_tmppath ${rpm_top}/tmp" -bb "${rpm_top}/SPECS/${PKG_NAME}.spec" >/dev/null
    local built
    built="$(find "${rpm_top}/RPMS/noarch" -name '*.rpm' | head -n 1)"
    cp -f "${built}" "${OUT_DIR}/${out_name}"
    echo "  [OK] ${OUT_DIR}/${out_name}"
}

build_deb() {
    local out_name="${PKG_NAME}_${PKG_VER}-${PKG_REL}_all.deb"
    local deb_root="${WORK_DIR}/deb-root"
    local fhs="${WORK_DIR}/fhs-deb"
    echo "[BUILD] ${out_name} ..."

    populate_fhs_root "${fhs}" "deb"
    mkdir -p "${deb_root}/DEBIAN"
    cp -a "${fhs}/." "${deb_root}/"

    local installed_kb
    installed_kb="$(du -sk "${fhs}" | awk '{print $1}')"

    cat > "${deb_root}/DEBIAN/control" <<CTRL
Package: ${PKG_NAME}
Version: ${PKG_VER}-${PKG_REL}
Section: utils
Priority: optional
Architecture: all
Installed-Size: ${installed_kb}
Maintainer: ATO3FIX <noreply@github.com>
Homepage: https://github.com/ATO3FIX/helion
Depends: python3, python3-gi, python3-gi-cairo, python3-psutil, python3-dbus, gir1.2-gtk-4.0, gir1.2-adw-1, gir1.2-webkit-6.0, dkms, build-essential, openssl, mokutil, pciutils, xz-utils, zstd
Recommends: linux-headers-generic | linux-headers-amd64, nvme-cli, smartmontools, gnome-shell-extension-appindicator
Description: HELION Hardware Control Suite for Acer Predator & Nitro laptops
 Replaces PredatorSense/NitroSense on Linux with the helion_ec DKMS kernel
 driver, heliond telemetry & overclocking daemon, native ENEK5130 RGB studio,
 NVML GPU V/F curve editor, thermal-paced Auto-OC scanner, stress tests &
 benchmarks, and GTK4 + WebKitGTK 6.0 desktop cockpit.
CTRL

    cat > "${deb_root}/DEBIAN/conffiles" <<CONF
/etc/udev/rules.d/99-helion.rules
/etc/modprobe.d/helion-ec.conf
/etc/modules-load.d/helion-ec.conf
CONF

    cat > "${deb_root}/DEBIAN/postinst" <<POSTINST
#!/usr/bin/env bash
set -e
${POST_INSTALL_BODY}
exit 0
POSTINST
    chmod 0755 "${deb_root}/DEBIAN/postinst"

    cat > "${deb_root}/DEBIAN/prerm" <<PRERM
#!/usr/bin/env bash
set -e
if [ "\$1" = "remove" ] || [ "\$1" = "purge" ]; then
${PRE_REMOVE_BODY}
fi
exit 0
PRERM
    chmod 0755 "${deb_root}/DEBIAN/prerm"

    (
        cd "${fhs}"
        find . -type f ! -path './DEBIAN/*' -print0 | LC_ALL=C sort -z | xargs -0 md5sum | sed 's|  \./|  |' > "${deb_root}/DEBIAN/md5sums"
    )
    chmod 0644 "${deb_root}/DEBIAN/md5sums" "${deb_root}/DEBIAN/control" "${deb_root}/DEBIAN/conffiles"

    if command -v dpkg-deb >/dev/null 2>&1; then
        dpkg-deb --build --root-owner-group "${deb_root}" "${OUT_DIR}/${out_name}" >/dev/null
    else
        # Spec-compliant pure-POSIX ar + tar.xz builder (works cleanly on Fedora/Arch hosts)
        local deb_work="${WORK_DIR}/deb-ar"
        mkdir -p "${deb_work}"
        printf '2.0\n' > "${deb_work}/debian-binary"
        (cd "${deb_root}/DEBIAN" && tar --owner=0 --group=0 --numeric-owner -cJf "${deb_work}/control.tar.xz" .)
        (cd "${fhs}" && tar --owner=0 --group=0 --numeric-owner -cJf "${deb_work}/data.tar.xz" .)
        rm -f "${OUT_DIR}/${out_name}"
        (cd "${deb_work}" && ar rcs "${OUT_DIR}/${out_name}" debian-binary control.tar.xz data.tar.xz)
    fi
    echo "  [OK] ${OUT_DIR}/${out_name}"
}

build_arch() {
    local out_name="${PKG_NAME}-${PKG_VER}-${PKG_REL}-any.pkg.tar.zst"
    local fhs="${WORK_DIR}/fhs-arch"
    echo "[BUILD] ${out_name} ..."

    populate_fhs_root "${fhs}" "arch"

    local pkg_bytes build_epoch
    pkg_bytes="$(du -sb "${fhs}" | awk '{print $1}')"
    build_epoch="$(date +%s)"

    cat > "${fhs}/.PKGINFO" <<PKGINFO
pkgname = ${PKG_NAME}
pkgbase = ${PKG_NAME}
pkgver = ${PKG_VER}-${PKG_REL}
pkgdesc = HELION Hardware Control Suite & Kernel Driver for Acer Predator/Nitro Laptops
url = https://github.com/ATO3FIX/helion
builddate = ${build_epoch}
packager = ATO3FIX <noreply@github.com>
size = ${pkg_bytes}
arch = any
license = custom:All-Rights-Reserved
license = GPL-2.0-or-later
depend = python
depend = python-gobject
depend = python-psutil
depend = python-dbus
depend = gtk4
depend = libadwaita
depend = webkitgtk-6.0
depend = dkms
depend = base-devel
depend = openssl
depend = mokutil
depend = pciutils
depend = xz
depend = zstd
optdepend = linux-headers: build helion_ec kernel module for the default Arch kernel
optdepend = nvme-cli: NVMe SMART diagnostics in System Hub
optdepend = smartmontools: storage health telemetry
optdepend = gnome-shell-extension-appindicator: GNOME top-bar system tray icon
backup = usr/lib/modprobe.d/helion-ec.conf
backup = usr/lib/modules-load.d/helion-ec.conf
backup = usr/lib/udev/rules.d/99-helion.rules
PKGINFO

    cat > "${fhs}/.INSTALL" <<INSTALL
post_install() {
${POST_INSTALL_BODY}
}

post_upgrade() {
    post_install
}

pre_remove() {
${PRE_REMOVE_BODY}
}
INSTALL
    chmod 0644 "${fhs}/.PKGINFO" "${fhs}/.INSTALL"

    # Generate pacman-compatible gzipped .MTREE manifest
    python3 - "${fhs}" <<'PYMTREE'
import gzip, os, stat, sys
from pathlib import Path

root = Path(sys.argv[1])
lines = ["#mtree", "/set type=file uid=0 gid=0 mode=644"]
entries = []
for dirpath, dirnames, filenames in os.walk(root):
    dirnames.sort()
    filenames.sort()
    for name in sorted(dirnames + filenames):
        full = Path(dirpath) / name
        rel = "./" + full.relative_to(root).as_posix()
        if rel in ("./.MTREE",):
            continue
        st = os.lstat(full)
        mode = oct(stat.S_IMODE(st.st_mode))[2:]
        if stat.S_ISDIR(st.st_mode):
            entries.append(f"{rel} time={int(st.st_mtime)}.0 mode={mode} type=dir")
        elif stat.S_ISLNK(st.st_mode):
            target = os.readlink(full)
            entries.append(f"{rel} time={int(st.st_mtime)}.0 mode={mode} type=link link={target}")
        else:
            entries.append(f"{rel} time={int(st.st_mtime)}.0 mode={mode} size={st.st_size} type=file")

content = ("\n".join(lines + entries) + "\n").encode("utf-8")
with gzip.open(root / ".MTREE", "wb") as gz:
    gz.write(content)
PYMTREE
    chmod 0644 "${fhs}/.MTREE"

    (
        cd "${fhs}"
        tar --owner=0 --group=0 --numeric-owner -cf - .PKGINFO .INSTALL .MTREE opt usr \
            | zstd -T0 -12 -f -q -o "${OUT_DIR}/${out_name}"
    )
    echo "  [OK] ${OUT_DIR}/${out_name}"
}

build_universal_run() {
    local out_name="${PKG_NAME}-${PKG_VER}-linux-installer.run"
    local payload_tar="${WORK_DIR}/helion-payload.tar.xz"
    echo "[BUILD] ${out_name} ..."

    (
        cd "${APP_STAGE}"
        tar --owner=0 --group=0 --numeric-owner -cJf "${payload_tar}" .
    )
    local payload_sha
    payload_sha="$(sha256sum "${payload_tar}" | awk '{print $1}')"

    cat > "${OUT_DIR}/${out_name}" <<RUNHDR
#!/usr/bin/env bash
# HELION v${PKG_VER} — Universal Self-Extracting Linux Installer
# Auto-detects Fedora/Nobara/RHEL, Ubuntu/Debian/Mint/Pop!_OS, Arch/CachyOS/Manjaro & openSUSE.
#
# Usage:
#   ./${out_name}                 (install with auto-detected distro packages)
#   ./${out_name} --verify        (verify embedded SHA-256 checksum without installing)
#   ./${out_name} --extract-only <dir>
#   ./${out_name} --uninstall
#   ./${out_name} --skip-deps | --skip-dkms | --skip-mok

set -euo pipefail
umask 022

HELION_VER="${PKG_VER}"
EXPECTED_SHA256="${payload_sha}"
SELF_PATH="\$(cd "\$(dirname "\$0")" && pwd)/\$(basename "\$0")"
MARKER_LINE="\$(awk '/^__HELION_ARCHIVE_BELOW__\$/ {print NR + 1; exit 0;}' "\${SELF_PATH}")"

if [[ -z "\${MARKER_LINE}" ]]; then
    echo "[ERROR] Corrupted installer: archive marker missing." >&2
    exit 1
fi

MODE="install"
EXTRACT_DIR=""
INSTALL_ARGS=()
while [[ \$# -gt 0 ]]; do
    case "\$1" in
        --verify) MODE="verify"; shift ;;
        --uninstall) MODE="uninstall"; shift ;;
        --extract-only) MODE="extract"; EXTRACT_DIR="\$2"; shift 2 ;;
        --skip-deps|--skip-dkms|--skip-mok) INSTALL_ARGS+=("\$1"); shift ;;
        -h|--help)
            echo "HELION v\${HELION_VER} Universal Linux Installer"
            echo "Usage: \$0 [--verify] [--extract-only <dir>] [--uninstall] [--skip-deps] [--skip-dkms] [--skip-mok]"
            exit 0
            ;;
        *)
            echo "[ERROR] Unknown option: \$1" >&2
            exit 1
            ;;
    esac
done

verify_payload() {
    local actual
    actual="\$(tail -n +"\${MARKER_LINE}" "\${SELF_PATH}" | sha256sum | awk '{print \$1}')"
    if [[ "\${actual}" != "\${EXPECTED_SHA256}" ]]; then
        echo "[ERROR] Checksum mismatch! Expected \${EXPECTED_SHA256}, got \${actual}" >&2
        exit 1
    fi
}

if [[ "\${MODE}" == "verify" ]]; then
    verify_payload
    echo "[OK] HELION v\${HELION_VER} installer checksum verified (\${EXPECTED_SHA256})."
    (tail -n +"\${MARKER_LINE}" "\${SELF_PATH}" | tar -tJf - 2>/dev/null || true) | sed -n '1,20p'
    exit 0
fi

if [[ "\${MODE}" == "extract" ]]; then
    verify_payload
    mkdir -p "\${EXTRACT_DIR}"
    tail -n +"\${MARKER_LINE}" "\${SELF_PATH}" | tar -xJf - -C "\${EXTRACT_DIR}"
    echo "[OK] Extracted HELION v\${HELION_VER} payload into \${EXTRACT_DIR}"
    exit 0
fi

if [[ "\${EUID}" -ne 0 ]]; then
    if [[ -t 0 ]] && command -v sudo >/dev/null 2>&1; then
        exec sudo bash "\${SELF_PATH}" "\$@"
    elif command -v pkexec >/dev/null 2>&1; then
        exec pkexec bash "\${SELF_PATH}" "\$@"
    elif command -v sudo >/dev/null 2>&1; then
        exec sudo bash "\${SELF_PATH}" "\$@"
    else
        echo "[ERROR] Root privileges required. Run: sudo \${SELF_PATH}" >&2
        exit 1
    fi
fi

if [[ "\${MODE}" == "uninstall" ]]; then
    echo "Uninstalling HELION..."
    systemctl disable --now heliond.service >/dev/null 2>&1 || true
    modprobe -r helion_ec >/dev/null 2>&1 || true
    command -v dkms >/dev/null 2>&1 && dkms remove -m helion-ec -v 1.0.0 --all >/dev/null 2>&1 || true
    rm -f /usr/local/bin/helion /usr/local/bin/helionctl /usr/bin/helion /usr/bin/helionctl
    rm -f /etc/systemd/system/heliond.service /etc/udev/rules.d/99-helion.rules \
          /etc/modprobe.d/helion-ec.conf /etc/modules-load.d/helion-ec.conf \
          /usr/share/polkit-1/actions/org.helion.Daemon.policy \
          /usr/share/applications/helion.desktop \
          /usr/share/icons/hicolor/scalable/apps/helion.svg
    rm -rf /opt/helion /usr/src/helion-ec-1.0.0
    systemctl daemon-reload >/dev/null 2>&1 || true
    echo "[OK] HELION uninstalled."
    exit 0
fi

echo "Verifying embedded HELION v\${HELION_VER} archive integrity..."
verify_payload

TMP_EXTRACT="\$(mktemp -d -t helion-install-XXXXXX)"
trap 'rm -rf "\${TMP_EXTRACT}"' EXIT
echo "Extracting HELION v\${HELION_VER}..."
tail -n +"\${MARKER_LINE}" "\${SELF_PATH}" | tar -xJf - -C "\${TMP_EXTRACT}"
chmod +x "\${TMP_EXTRACT}/packaging/install.sh"
bash "\${TMP_EXTRACT}/packaging/install.sh" "\${INSTALL_ARGS[@]}"

if command -v notify-send >/dev/null 2>&1 && [[ -n "\${SUDO_USER:-}" ]]; then
    su - "\${SUDO_USER}" -c 'notify-send "HELION Installed" "Launch HELION from your application menu or run: helion"' >/dev/null 2>&1 || true
fi
exit 0
__HELION_ARCHIVE_BELOW__
RUNHDR

    cat "${payload_tar}" >> "${OUT_DIR}/${out_name}"
    chmod 0755 "${OUT_DIR}/${out_name}"
    echo "  [OK] ${OUT_DIR}/${out_name}"
}

want_target fedora   && build_rpm fedora
want_target opensuse && build_rpm opensuse
want_target deb      && build_deb
want_target arch     && build_arch
want_target run      && build_universal_run

# Generate SHA256SUMS.txt covering all generated installers
(
    cd "${OUT_DIR}"
    rm -f SHA256SUMS.txt
    shopt -s nullglob
    files=(helion*.rpm helion*.deb helion*.pkg.tar.zst helion*.run)
    if [[ ${#files[@]} -gt 0 ]]; then
        sha256sum "${files[@]}" > SHA256SUMS.txt
        echo "[OK] ${OUT_DIR}/SHA256SUMS.txt"
    fi
)

echo "================================================================="
echo " Build Complete!"
ls -lh "${OUT_DIR}"
echo "================================================================="
