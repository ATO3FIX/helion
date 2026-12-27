# Feedback & Governance Policy

**HELION™** is developed and maintained solely by **ATO3FIX**.

## Source-Available & Modification Policy
To protect release integrity, hardware safety, and brand identity:
- The `daemon/`, `ui/`, `packaging/`, `tests/`, docs, and branding assets are **All Rights Reserved (Source-Available)** — see [LICENSE](LICENSE). Unmodified personal use is permitted; unauthorized modified versions, forks, or rebranded redistributions are **not** permitted without prior written consent.
- The Linux kernel module inside `driver/` is separately licensed under **GPL-2.0-or-later** — see [driver/LICENSE](driver/LICENSE) — as required for Linux kernel compatibility.

## How to Help Improve HELION™
While external code modifications and unofficial forks of the app are not accepted, **bug reports, hardware compatibility data, and feature suggestions are welcome** via GitHub Issues:

### 1. Request Support for Another Predator / Nitro Model
Open a **Hardware Support** issue with the following diagnostic output:

```bash
cat /sys/class/dmi/id/sys_vendor /sys/class/dmi/id/product_name /sys/class/dmi/id/board_name /sys/class/dmi/id/bios_version
ls -1 /sys/bus/wmi/devices/
for h in /sys/class/hidraw/hidraw*; do echo "=== $h ==="; cat "$h/device/uevent"; done
```

### 2. Report ENE / I2C-HID RGB Target Maps
If your laptop uses an ENE KB5130 (`0CF2:5130`) or similar I2C-HID lighting controller with different target IDs, please include your `0xA1` / `0xA3` capability output from `helion ctl status` / `helion ctl lab`.

### 3. Suggest Translations or Bug Fixes
Open an issue describing the UI string/language improvement or reproducible bug (include `helion doctor` output and your Linux distribution + kernel version).
