#!/usr/bin/env bash
# DKMS POST_BUILD hook: signs helion_ec.ko with HELION MOK keys if present.
set -euo pipefail

KVER="${1:-$(uname -r)}"
KO_PATH="${2:-}"

MOK_KEY="/etc/pki/helion/helion-mok.key"
MOK_DER="/etc/pki/helion/helion-mok.der"
SIGN_TOOL="/usr/src/kernels/${KVER}/scripts/sign-file"

if [[ -z "${KO_PATH}" || ! -f "${KO_PATH}" ]]; then
    exit 0
fi

if [[ ! -f "${MOK_KEY}" || ! -f "${MOK_DER}" ]]; then
    echo "helion-ec DKMS: MOK keypair not found in /etc/pki/helion; skipping auto-sign."
    exit 0
fi

if [[ ! -x "${SIGN_TOOL}" ]]; then
    SIGN_TOOL="/lib/modules/${KVER}/build/scripts/sign-file"
fi

if [[ -x "${SIGN_TOOL}" ]]; then
    "${SIGN_TOOL}" sha256 "${MOK_KEY}" "${MOK_DER}" "${KO_PATH}"
    echo "helion-ec DKMS: Signed ${KO_PATH} with HELION MOK key."
else
    echo "helion-ec DKMS: sign-file not found for kernel ${KVER}; skipping auto-sign."
fi
