#!/usr/bin/env bash
# HELION Secure Boot MOK Key Generator, Enroller & Kernel Module Signer (Fedora 45)
#
# Usage:
#   sudo ./sign-mok.sh [path/to/helion_ec.ko[.xz|.zst]] [kernel_version] [--no-enroll]
#
# Keys are stored securely in /etc/pki/helion/:
#   /etc/pki/helion/helion-mok.key (0600, private RSA-4096 key)
#   /etc/pki/helion/helion-mok.der (0644, X.509 DER public certificate for MOK)

set -euo pipefail

MOK_DIR="/etc/pki/helion"
MOK_KEY="${MOK_DIR}/helion-mok.key"
MOK_DER="${MOK_DIR}/helion-mok.der"
MOK_CNF="${MOK_DIR}/helion-mok.cnf"

KO_PATH=""
KVER="$(uname -r)"
DO_ENROLL=1
POS_IDX=0

while [[ $# -gt 0 ]]; do
    case "$1" in
        --no-enroll)
            DO_ENROLL=0
            shift
            ;;
        --module)
            [[ $# -ge 2 ]] || { echo "[ERROR] --module requires a path" >&2; exit 1; }
            KO_PATH="$2"
            shift 2
            ;;
        --kver)
            [[ $# -ge 2 ]] || { echo "[ERROR] --kver requires a kernel version" >&2; exit 1; }
            KVER="$2"
            shift 2
            ;;
        -h|--help)
            echo "Usage: sudo $0 [module.ko[.xz|.zst]] [kernel_version] [--module PATH] [--kver VER] [--no-enroll]"
            exit 0
            ;;
        *)
            if [[ "${POS_IDX}" -eq 0 ]]; then
                KO_PATH="$1"
            elif [[ "${POS_IDX}" -eq 1 ]]; then
                KVER="$1"
            else
                echo "[ERROR] Unexpected argument: $1" >&2
                exit 1
            fi
            POS_IDX=$((POS_IDX + 1))
            shift
            ;;
    esac
done

if [[ "${EUID}" -ne 0 ]]; then
    echo "[ERROR] sign-mok.sh must be run as root (sudo)." >&2
    exit 1
fi

require_cmd() {
    if ! command -v "$1" >/dev/null 2>&1; then
        echo "[ERROR] Required tool '$1' not found. Install with: sudo dnf install -y openssl mokutil" >&2
        exit 1
    fi
}

require_cmd openssl

find_sign_file() {
    local candidates=(
        "/usr/src/kernels/${KVER}/scripts/sign-file"
        "/lib/modules/${KVER}/build/scripts/sign-file"
        "/usr/src/kernels/$(uname -r)/scripts/sign-file"
        "/lib/modules/$(uname -r)/build/scripts/sign-file"
    )
    local c
    for c in "${candidates[@]}"; do
        if [[ -x "${c}" ]]; then
            echo "${c}"
            return 0
        fi
    done
    # Fallback: newest installed Fedora kernel-devel sign-file
    local latest
    latest="$(ls -1 /usr/src/kernels/*/scripts/sign-file 2>/dev/null | sort -V | tail -n 1 || true)"
    if [[ -n "${latest}" && -x "${latest}" ]]; then
        echo "${latest}"
        return 0
    fi
    return 1
}

find_module_path() {
    local candidates=(
        "/lib/modules/${KVER}/extra/helion_ec.ko"
        "/lib/modules/${KVER}/extra/helion_ec.ko.xz"
        "/lib/modules/${KVER}/extra/helion_ec.ko.zst"
        "/lib/modules/${KVER}/updates/helion_ec.ko"
        "/lib/modules/${KVER}/updates/helion_ec.ko.xz"
        "/lib/modules/${KVER}/updates/helion_ec.ko.zst"
    )
    local c
    for c in "${candidates[@]}"; do
        if [[ -f "${c}" ]]; then
            echo "${c}"
            return 0
        fi
    done
    return 1
}

# 1. Generate or reuse MOK keypair
if [[ ! -f "${MOK_KEY}" || ! -f "${MOK_DER}" ]]; then
    echo "[HELION MOK] Generating X.509 RSA-4096 MOK keypair in ${MOK_DIR}..."
    install -d -m 0700 "${MOK_DIR}"

    cat > "${MOK_CNF}" <<'EOF'
[ req ]
default_bits = 4096
distinguished_name = req_distinguished_name
prompt = no
string_mask = utf8only
x509_extensions = myexts

[ req_distinguished_name ]
O = HELION Linux Hardware Control
CN = HELION PHN16-73 Kernel Module Signing Key

[ myexts ]
basicConstraints = critical,CA:FALSE
keyUsage = digitalSignature
extendedKeyUsage = codeSigning
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid
EOF

    openssl req -new -x509 -newkey rsa:4096 \
        -keyout "${MOK_KEY}" \
        -outform DER -out "${MOK_DER}" \
        -nodes -days 36500 \
        -config "${MOK_CNF}"
    chmod 0600 "${MOK_KEY}"
    chmod 0644 "${MOK_DER}"
    echo "[HELION MOK] Keypair created:"
    echo "  Private key: ${MOK_KEY}"
    echo "  Public cert: ${MOK_DER}"
else
    echo "[HELION MOK] Reusing existing MOK keypair in ${MOK_DIR}."
fi

# 2. Check Secure Boot state and enroll MOK if needed
SB_ENABLED=0
MOK_PENDING=0
if command -v mokutil >/dev/null 2>&1; then
    SB_STATE="$(mokutil --sb-state 2>/dev/null || true)"
    if grep -qi "SecureBoot enabled" <<< "${SB_STATE}"; then
        SB_ENABLED=1
    fi

    if [[ "${DO_ENROLL}" -eq 1 && "${SB_ENABLED}" -eq 1 ]]; then
        if mokutil --test-key "${MOK_DER}" >/dev/null 2>&1; then
            echo "[HELION MOK] Certificate is NOT yet enrolled in UEFI MOK list."
            echo "[HELION MOK] Enrolling ${MOK_DER} via mokutil..."
            echo "  -> You will be prompted to create a one-time enrollment password."
            echo "  -> On next reboot, select 'Enroll MOK' -> 'Continue' -> 'Yes' in the blue MOK Manager screen."
            mokutil --import "${MOK_DER}"
            MOK_PENDING=1
        else
            echo "[HELION MOK] Certificate is already enrolled in UEFI MOK."
        fi
    elif [[ "${SB_ENABLED}" -eq 0 ]]; then
        echo "[HELION MOK] Secure Boot is not enabled (module will still be signed for future-proofing)."
    fi
fi

# 3. Locate and sign module
if [[ -z "${KO_PATH}" ]]; then
    if ! KO_PATH="$(find_module_path)"; then
        echo "[WARN] No helion_ec.ko found for kernel ${KVER}; MOK key is ready for DKMS build."
        exit 0
    fi
fi

if [[ ! -f "${KO_PATH}" ]]; then
    echo "[ERROR] Kernel module not found: ${KO_PATH}" >&2
    exit 1
fi

SIGN_FILE="$(find_sign_file)" || {
    echo "[ERROR] Could not locate kernel scripts/sign-file. Install kernel-devel-${KVER}." >&2
    exit 1
}

echo "[HELION MOK] Signing ${KO_PATH} using ${SIGN_FILE}..."

case "${KO_PATH}" in
    *.ko)
        "${SIGN_FILE}" sha256 "${MOK_KEY}" "${MOK_DER}" "${KO_PATH}"
        ;;
    *.ko.xz)
        require_cmd xz
        TMP_KO="$(mktemp /tmp/helion_ec.XXXXXX.ko)"
        trap 'rm -f "${TMP_KO}"' EXIT
        xz -dc "${KO_PATH}" > "${TMP_KO}"
        "${SIGN_FILE}" sha256 "${MOK_KEY}" "${MOK_DER}" "${TMP_KO}"
        xz -f -c "${TMP_KO}" > "${KO_PATH}"
        ;;
    *.ko.zst)
        require_cmd zstd
        TMP_KO="$(mktemp /tmp/helion_ec.XXXXXX.ko)"
        trap 'rm -f "${TMP_KO}"' EXIT
        zstd -dc "${KO_PATH}" > "${TMP_KO}"
        "${SIGN_FILE}" sha256 "${MOK_KEY}" "${MOK_DER}" "${TMP_KO}"
        zstd -q -f "${TMP_KO}" -o "${KO_PATH}"
        ;;
    *)
        echo "[ERROR] Unsupported module extension: ${KO_PATH}" >&2
        exit 1
        ;;
esac

if command -v modinfo >/dev/null 2>&1; then
    echo "[HELION MOK] Verifying embedded module signature:"
    modinfo -F signer -F sig_id -F sig_hashalgo "${KO_PATH}" 2>/dev/null | sed 's/^/  /' || true
fi

if [[ "${MOK_PENDING}" -eq 1 ]]; then
    echo ""
    echo "[ACTION REQUIRED] Reboot to complete UEFI MOK enrollment, then run:"
    echo "  sudo modprobe helion_ec && sudo systemctl restart heliond"
fi
