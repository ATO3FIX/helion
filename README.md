# HELION v2.0

**Native Linux Hardware Command Suite & Custom Kernel Driver for Acer Predator Helios Neo 16 AI (`PHN16-73` / `Macan_ARX`)**

[![Platform](https://img.shields.io/badge/Fedora-45%20%7C%20Wayland-51A2DA?style=flat-square&logo=fedora&logoColor=white)](https://fedoraproject.org/)
[![Kernel](https://img.shields.io/badge/Linux%20Driver-helion__ec%20DKMS-FF5A1F?style=flat-square&logo=linux&logoColor=white)](driver/)
[![Python](https://img.shields.io/badge/Deps-Zero%20pip%20deps-10E88A?style=flat-square)](daemon/)
[![License](https://img.shields.io/badge/License-GPLv3%20%2F%20GPLv2-00E5FF?style=flat-square)](LICENSE)

> **HELION** replaces Windows-only PredatorSense — and goes far beyond it — with a custom out-of-tree Linux kernel driver (`helion_ec`), a zero-dependency telemetry/overclocking daemon (`heliond`), native **ENEK5130 I2C-HID RGB**, Wayland-native **NVML RTX 5070 Ti** overclocking & V/F curve editing, an **Auto-OC Scanner**, an **All-in-One System Hub**, and a bespoke **GTK4 + WebKitGTK 6.0** cockpit with **3 structural UI skins × 4 color palettes**.

---

## Showcase

| Command Deck (Aerospace Default) | Cyber Rack // Afterburner Skin | Stealth HUD // Floating Glass Skin |
| :---: | :---: | :---: |
| ![Command Deck](docs/screenshots/deck-aerospace.png) | ![Afterburner Skin](docs/screenshots/skin-afterburner.png) | ![Holo-HUD Skin](docs/screenshots/skin-holohud.png) |

| Overclocking Studio (Basic + Temp Caps) | GPU V/F Curve Editor (Afterburner-Style) | Auto-OC Scanner (CUDA PTX + 24C) |
| :---: | :---: | :---: |
| ![OC Basic](docs/screenshots/oc-basic.png) | ![V/F Curve](docs/screenshots/oc-vfcurve.png) | ![Auto-OC Scanner](docs/screenshots/oc-autoscan.png) |

| 24-Core Per-Core Tuner (`P01`/`P05` ★) | Acoustic Bezier Fan Curves | Native `ENEK5130` 3-Target RGB |
| :---: | :---: | :---: |
| ![Per-Core OC](docs/screenshots/oc-percore.png) | ![Thermal Curves](docs/screenshots/thermal-curves.png) | ![Chroma RGB](docs/screenshots/chroma-enek5130.png) |

| All-in-One System Hub | Drivers & UEFI MOK Guide | Playbook & Themes |
| :---: | :---: | :---: |
| ![System Hub](docs/screenshots/system-hub.png) | ![Drivers & MOK](docs/screenshots/drivers-mok.png) | ![Manual Playbook](docs/screenshots/manual-playbook.png) |

---

## Verified Hardware Target
- **Laptop:** Acer Predator Helios Neo 16 AI (`PHN16-73`, board `Macan_ARX`, BIOS `V1.28`)
- **CPU:** Intel Core Ultra 9 275HX (8 Lion Cove P-Cores — favored `5.4 GHz` bins `P01`/`P05` — + 16 Skymont E-Cores)
- **GPU:** Intel Arrow Lake-S iGPU (`i915`/`xe`) + NVIDIA GeForce RTX 5070 Ti Mobile (`GB205M`, `12 GB GDDR7`, `140W`, fine-grained RTD3 `D3cold 0.0W`)
- **RGB / EC:** Acer WMI Gaming v4 (`7A4DDFE7-5B5D-40B4-8595-4408E0CC7F56`), Acer BatteryControl (`79772EC5-04B1-4BFD-843C-61E7F77B6CC9`), **ENE `0CF2:5130` (`ENEK5130`)** I2C-HID (`0x21` Keyboard, `0x65` Lid Crest, `0x83` Chassis LED)
- **OS:** Fedora Linux 45 Workstation (Wayland, kernels `7.2.x` / `7.3.x`, Python 3.15, GTK4 + libadwaita + WebKitGTK 6.0)

---

## Key Features
- **Custom Kernel Driver (`helion_ec`)**: Acer WMI Gaming v4 thermal profiles (`quiet`, `balanced`, `performance`, `turbo`, `custom`), dual-fan `hwmon` RPM & manual PWM, 80% battery charge limiter, calibration, LCD overdrive, USB off-charge, boot audio, `platform_profile` integration, and root/module-param-gated raw WMI lab.
- **Overclocking Studio (`BASIC` · `EXPERT` · `AUTO-SCAN`)**:
  - **RTX 5070 Ti Mobile (Wayland-native NVML via isolated worker — zero D3cold wake!)**: Core/VRAM offsets, VBIOS-clamped TGP (`5–140W`), GPU/VRAM clock locks, persistence mode, throttle LEDs, and **MSI Afterburner-style 14-bin V/F Curve Editor** with Shift+Flatten undervolting.
  - **Core Ultra 9 275HX**: RAPL PL1 / PL2 / **PL4 Peak (`291W`)** / Tau, HWP Dynamic Boost, hardware-native **Intel DTT TCC Offset** max temp ceiling (`65–105°C`, works with Secure Boot ON!), individual **24-core clock sliders (`800–6200 MHz` P / `800–5400 MHz` E)**, plus FIVR (`MSR 0x150`) & Turbo Ratio (`MSR 0x1AD`) controls when Secure Boot lockdown is lifted and BIOS allows writes.
  - **Auto-OC Scanner**: real CUDA Driver API (`libcuda.so.1`) PTX FP32 FMA + 128 MB GDDR7 integrity kernels and 24-thread FP64 FMA C benchmark with automatic safety backoff and restore.
- **Zero-Stutter GPU-Composited AeroBlade Fans**: Web Animations API off-main-thread rotors driven independently by live CPU and GPU RPM with `±150 RPM` hysteresis deadband.
- **Native `ENEK5130` 3-Target RGB Studio**: direct 11-byte `0xA4` HID Feature Reports for `0x21` (4-Zone Keyboard), `0x65` (Lid Crest), and `0x83` (Chassis LED) — supporting Static, Breathing, Neon, Wave, Shifting, Zoom, **Meteor**, **Twinkle**, **Thermal-Sync**, **CPU-Load**, and Off.
- **All-in-One `SYSTEM` Hub**: Game Boost toggle, display brightness & `gdctl` refresh rate, PipeWire volume/mute/sink control, live NVMe SMART health & I/O, network throughput, battery ETA, and top-30 process manager with P-Core pinning.
- **Drivers, Settings & Manual**: live GPU driver switcher (`nvidia-open` / `nvidia-proprietary` / `nouveau` / CUDA), streaming install console, visual UEFI MOK Manager guide, **3 structural UI skins × 4 color palettes**, **10 languages** (`i18n.js`), searchable step-by-step **Manual**, **275HX + 5070 Ti Community Playbook**, and GNOME top-bar **System Tray** (`StatusNotifierItem`).

---

## Quick Start (Fedora 45)

```bash
git clone https://github.com/<your-username>/helion.git
cd helion

# 1. Full install: builds & DKMS-installs helion_ec, installs udev/Polkit/systemd/desktop icon
sudo ./helion install-driver

# 2. Optional: GNOME top-bar tray icon support
sudo dnf install -y gnome-shell-extension-appindicator
# (Log out & back in once, then run:)
gnome-extensions enable appindicatorsupport@rgcjonas.gmail.com

# 3. Verify hardware & driver stack
helion doctor
helion ctl status

# 4. Launch HELION desktop cockpit
helion
```

### Secure Boot (MOK Enrollment)
On Secure Boot systems, DKMS automatically signs `helion_ec.ko` with `/var/lib/dkms/mok.key`. To trust the key in UEFI once:
```bash
sudo mokutil --import /var/lib/dkms/mok.pub
```
Reboot, press any key on the blue **Perform MOK management** screen, choose **Enroll MOK → Continue → Yes**, enter your one-time enrollment code, and reboot. Future Fedora kernel updates re-sign automatically via DKMS.

---

## CLI Reference

| Command | Description |
| :--- | :--- |
| `helion` | Launch native GTK4 + WebKitGTK 6.0 desktop cockpit |
| `helion --mock` | Launch UI with simulated PHN16-73 telemetry (safe testing anywhere) |
| `helion serve --port 8420` | Serve local Web Cockpit + REST API on `127.0.0.1:8420` |
| `helion doctor` | Run 9-point DMI, CPU, thermals, WMI, HID, RAPL, GPU & driver check |
| `helion ctl status` | Print live colorized hardware telemetry dashboard |
| `helion ctl oc status` | Show live 275HX RAPL/PL4/TCC/MSR & RTX 5070 Ti NVML OC state |
| `helion ctl drivers` | Show EC, GPU, HID, and system driver status |
| `helion ctl lab` | Enumerate WMI GUIDs, HIDraw devices, PCIe, RAPL & thermal zones |
| `helion test` | Run automated contract, syntax & live hardware integration tests |

---

## Honest Notes on Overclocking & Firmware Locks
- **Intel `MSR 0x150` FIVR Undervolt & `MSR 0x1AD` Turbo Ratio Overrides**: Linux blocks `/dev/cpu/*/msr` writes when UEFI Secure Boot enables kernel lockdown (`integrity`). Disabling Secure Boot in BIOS (`F2`) lifts kernel lockdown; actual write acceptance additionally depends on whether your laptop's BIOS sets `IA32_OC_LOCK` / Undervolt Protection. HELION **never** attempts to bypass Secure Boot, kernel lockdown, or BIOS locks.
- **Safety First**: Hit **`RESET ALL TO STOCK`** in the OC tab (or `helion ctl oc reset`) at any time. CPU `0` cannot be parked, fan curves enforce a hard `≥95°C → 100%` override, and raw WMI/MSR actions require explicit confirmation + safety interlocks.

---

## Documentation
- [ARCHITECTURE.md](ARCHITECTURE.md) — 4-layer architecture, IPC & security boundaries
- [CONTRACT.md](CONTRACT.md) — Kernel sysfs, `hwmon`, and daemon ↔ UI JSON schema
- [CHANGELOG.md](CHANGELOG.md) — Release history (`v1.0.0` → `v2.0.0`)
- [CONTRIBUTING.md](CONTRIBUTING.md) — Adding new Predator/Nitro models, translations & PRs
- [SECURITY.md](SECURITY.md) — Threat model & responsible vulnerability disclosure

## License
- `driver/` kernel module: **GPL-2.0-or-later**
- `daemon/`, `ui/`, `packaging/`, `tests/`: see [LICENSE](LICENSE) (proposed **GPL-3.0-or-later**).

*Acer, Predator, Helios Neo, Intel, Core Ultra, NVIDIA, and GeForce RTX are trademarks of their respective owners. HELION is an independent community project.*
