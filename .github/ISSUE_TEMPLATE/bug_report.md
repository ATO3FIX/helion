---
name: Bug Report
about: Report a bug, crash, or incorrect hardware reading in HELION
title: "[Bug] "
labels: bug
---

### Describe the Bug
A clear and concise description of what happened vs. what you expected.

### Environment
- **HELION version:** (e.g. `2.0.0`)
- **Laptop model / board / BIOS:** (run `cat /sys/class/dmi/id/product_name /sys/class/dmi/id/board_name /sys/class/dmi/id/bios_version`)
- **OS & Kernel:** (run `cat /etc/os-release && uname -r`)
- **Active GPU driver:** (`nvidia-open` / `nvidia-proprietary` / `nouveau`)
- **Secure Boot:** (`enabled` / `disabled`)

### Diagnostic Output
```text
Paste output of: helion doctor
```

### Steps to Reproduce
1. Go to '...'
2. Click '...'
3. Observe '...'

### Logs / Screenshots
If applicable, attach screenshots or `journalctl -u heliond -n 40`.
