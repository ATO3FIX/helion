# Contributing to HELION

Thank you for helping make **HELION** better for Acer Predator and Nitro laptops on Linux!

## Ways to Contribute

### 1. Add Support for Another Predator / Nitro Model
Open a **Hardware Support** issue (or PR adding a `dmi_system_id` entry in `driver/helion_ec.c`) with the following diagnostics:

```bash
cat /sys/class/dmi/id/sys_vendor /sys/class/dmi/id/product_name /sys/class/dmi/id/board_name /sys/class/dmi/id/bios_version
ls -1 /sys/bus/wmi/devices/
for h in /sys/class/hidraw/hidraw*; do echo "=== $h ==="; cat "$h/device/uevent"; done
```

### 2. Report ENE / I2C-HID RGB Target Maps
If your laptop uses an ENE KB5130 (`0CF2:5130`) or similar I2C-HID lighting controller with different target IDs, please include your `0xA1` / `0xA3` capability output from `helion ctl status` / `helion ctl lab`.

### 3. Add or Improve Translations
All 10 UI languages live in [`ui/web/i18n.js`](ui/web/i18n.js). Contributions for new languages or improved technical terminology are very welcome.

### 4. Submit Code or UI Skins
- Keep **zero external pip dependencies** for `daemon/` and `ui/` (use Python stdlib + Fedora system packages `psutil`, `gi`, `dbus`, `dasbus`, `gtk4`, `libadwaita`, `webkitgtk6.0`).
- Keep `driver/` strictly compatible with modern Linux kernels (6.12–7.3+, `-Wall -Wextra` clean, `GPL-2.0-or-later`).
- Never remove or break the default **Obsidian Solar + Aerospace** theme or safety guards (`confirm=True` for raw WMI/MSR, CPU 0 park lock, `>=95°C` emergency fan override).

## Local Development & Verification

```bash
# Run syntax, cross-module contract, and live/mock integration tests
./helion test

# Check JS syntax (with gjs installed)
for f in ui/web/*.js ui/web/components/*.js; do gjs -c "$(cat "$f")"; done

# Validate Fedora packaging scripts
bash -n packaging/*.sh driver/*.sh
desktop-file-validate packaging/helion.desktop

# Test UI without hardware modifications
./helion --mock
```

## Pull Request Checklist
- [ ] `./helion test` passes with zero errors
- [ ] No hardcoded local paths, usernames, or private keys (`*.key`, `*.der`)
- [ ] Updated `CHANGELOG.md` and `CONTRACT.md` if APIs or sysfs nodes changed
- [ ] Screenshots attached for any UI/layout changes
