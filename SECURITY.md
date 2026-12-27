# Security Policy

## Scope & Threat Model
**HELION** interacts directly with low-level laptop hardware interfaces:
- `driver/helion_ec.c`: out-of-tree Linux kernel module calling Acer WMI Gaming v4 and BatteryControl ACPI methods.
- `daemon/heliond`: privileged systemd daemon serving a loopback-only HTTP API (`127.0.0.1`) and Unix domain socket (`/run/helion/heliond.sock`).
- `daemon/heliond/driver_manager.py`: allowlisted privileged package/module operations (`dnf`, `dkms`, `modprobe`, `udevadm`, `mokutil`).
- `daemon/heliond/msr_oc.py`: guarded MSR read/write lab (respects Linux kernel lockdown and never bypasses UEFI Secure Boot or BIOS locks).

## Built-In Security Boundaries
- **No arbitrary shell execution**: `driver_manager.py` only executes strictly allowlisted job IDs with validated arguments (e.g., `mok_code` matched against `^[A-Za-z0-9]{6,20}$`).
- **Raw WMI / MSR safety gates**: `wmi_raw_query` sysfs is `0600` root-only and gated behind module param `enable_raw_wmi=0` by default plus `CAP_SYS_ADMIN`; UI/API raw calls require explicit `confirm=true` and armed interlocks.
- **No Secure Boot / BIOS bypasses**: HELION never modifies UEFI flash/NVRAM, disables kernel lockdown, or ships private signing keys. MOK keys are generated locally on each user's machine in `/var/lib/dkms/`.
- **Thermal & stability guards**: CPU `0` cannot be parked, fan curves enforce a hard `>=95°C → 100%` emergency override, and overclock offsets/power limits are clamped to hardware/VBIOS bounds.
- **Local-only networking**: HTTP API binds strictly to `127.0.0.1` (with `X-Helion-Token` auth when run via `heliond.service`).

## Reporting a Vulnerability
Please **do not** open a public issue for security vulnerabilities (especially privilege escalation in `heliond`, command injection in `driver_manager.py`, or memory safety bugs in `helion_ec.c`).

Instead, report privately via **GitHub Security Advisories** (*Security → Report a vulnerability*) once the repository is published, including:
- Affected component and version
- Kernel version and Fedora/distro release
- Steps to reproduce or proof of concept
- Potential impact (local privilege escalation, DoS, hardware damage, etc.)

We aim to acknowledge reports within **72 hours** and publish a fix and advisory promptly once verified.
