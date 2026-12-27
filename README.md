# HELION v3.2.2

**Universal Linux Hardware Command Suite & Custom Kernel Driver for Acer Predator & Nitro Gaming Laptops**

[![Linux](https://img.shields.io/badge/Linux-Fedora%20%7C%20Arch%20%7C%20Ubuntu%20%7C%20openSUSE-51A2DA?style=flat-square&logo=linux&logoColor=white)](packaging/install.sh)
[![Kernel](https://img.shields.io/badge/Kernel%20Driver-helion__ec%201.1.0--universal-FF5A1F?style=flat-square&logo=linux&logoColor=white)](driver/)
[![Python](https://img.shields.io/badge/Deps-Zero%20pip%20deps-10E88A?style=flat-square)](daemon/)
[![License](https://img.shields.io/badge/License-All%20Rights%20Reserved%20%2F%20GPL--2.0%20driver-00E5FF?style=flat-square)](LICENSE)

> **HELION** replaces Windows-only PredatorSense / NitroSense — and goes far beyond them — with a universal out-of-tree Linux kernel driver (`helion_ec`), a zero-dependency telemetry/overclocking daemon (`heliond`), native **ENEK5130 I2C-HID RGB**, Wayland-native **NVML RTX** overclocking & V/F curve editing, **CPU/GPU Stress Tests & Benchmarks**, an **Auto-OC Scanner**, an **All-in-One System Hub**, a **BIOS & LVFS Firmware Center**, and a bespoke **GTK4 + WebKitGTK 6.0** cockpit with **3 structural UI skins × 4 color palettes**.

---

## Showcase

| Command Deck (Aerospace Default) | Cyber Rack // Afterburner Skin | Stealth HUD // Floating Glass Skin |
| :---: | :---: | :---: |
| ![Command Deck](docs/screenshots/deck-aerospace.png) | ![Afterburner Skin](docs/screenshots/skin-afterburner.png) | ![Holo-HUD Skin](docs/screenshots/skin-holohud.png) |

| Overclocking Studio (Basic + Temp Caps) | GPU V/F Curve Editor (Afterburner-Style) | Stress Tests & Benchmarks |
| :---: | :---: | :---: |
| ![OC Basic](docs/screenshots/oc-basic.png) | ![V/F Curve](docs/screenshots/oc-vfcurve.png) | ![Stress & Bench](docs/screenshots/bench-stress.png) |

| 24-Core Per-Core Tuner (`P01`/`P05` ★) | Cache/Ring, SA & Live iGPU OC | Auto-OC Scanner (CUDA PTX + 24C) |
| :---: | :---: | :---: |
| ![Per-Core OC](docs/screenshots/oc-percore.png) | ![Uncore & iGPU OC](docs/screenshots/oc-uncore-igpu.png) | ![Auto-OC Scanner](docs/screenshots/oc-autoscan.png) |

| Acoustic Bezier Fan Curves | Native `ENEK5130` 3-Target RGB | All-in-One System Hub |
| :---: | :---: | :---: |
| ![Thermal Curves](docs/screenshots/thermal-curves.png) | ![Chroma RGB](docs/screenshots/chroma-enek5130.png) | ![System Hub](docs/screenshots/system-hub.png) |

| BIOS & LVFS Firmware Center | Drivers & UEFI MOK Guide | Secure Boot, UVP & D3cold Guide |
| :---: | :---: | :---: |
| ![BIOS & LVFS](docs/screenshots/drivers-bios.png) | ![Drivers & MOK](docs/screenshots/drivers-mok.png) | ![Secure Boot & UVP](docs/screenshots/manual-security.png) |

---

## Supported Distributions & Hardware

### Linux Distributions (Auto-Detected by `packaging/install.sh`)
- **Fedora / Nobara / Bazzite / RHEL** (`dnf` + `akmods` + `dracut`) — primary verified target (Fedora 45, kernels `7.2.x` / `7.3.x`)
- **Arch Linux / CachyOS / EndeavourOS / Manjaro** (`pacman` + DKMS + `mkinitcpio`)
- **Ubuntu / Debian / Pop!_OS / Linux Mint** (`apt-get` + DKMS + `update-initramfs`)
- **openSUSE Tumbleweed / Leap** (`zypper` + DKMS + `dracut`)

### Supported Laptops, CPUs & GPUs
- **Acer Predator & Nitro Gaming v4 (`helion_ec 1.1.0-universal`)**: 23 explicit DMI entries (`PHN16-71/72/73`, `PHN16S-71`, `PHN18-71`, `PH16/18-71/72`, `PH315-55`, `PH317-56`, `PT14/16-51`, `PTX17-71`, `AN16-41/42/51`, `AN16S-61`, `ANV15-51`, `ANV16-41`, `AN515-58`) **plus automatic generic Acer WMI Gaming v4 GUID detection** (`7A4DDFE7-5B5D-40B4-8595-4408E0CC7F56`).
- **CPUs:** **Intel** (Core Ultra 200HX/Arrow Lake, 12th–14th Gen HX — RAPL PL1/PL2/PL4/Tau, Hardware DTT TCC Offset, HWP EPP, P/E die map, per-core tuning) & **AMD Ryzen** (`k10temp`/`zenpower`, `amd-pstate-epp`, Turbo Boost toggle, `ryzenadj` detection, unified/CCD die map).
- **GPUs:** **NVIDIA GeForce RTX** (Wayland-native NVML via isolated worker — zero D3cold wake!), **AMD Radeon (`amdgpu`)**, and **Intel iGPU/Arc (`i915`/`xe`)** with live clock tuning.

---

## Key Features
- **Custom Universal Kernel Driver (`helion_ec`)**: Acer WMI Gaming v4 thermal profiles (`quiet`, `balanced`, `performance`, `turbo`, `custom`), dual-fan `hwmon` RPM & manual PWM, 80% battery charge limiter, calibration, LCD overdrive, USB off-charge, boot audio, `platform_profile` integration, and root/module-param-gated raw WMI lab.
- **Overclocking Studio (`BASIC` · `EXPERT` · `AUTO-SCAN` · `STRESS & BENCH`)**:
  - **NVIDIA NVML GPU OC**: Core/VRAM offsets, VBIOS-clamped TGP, GPU/VRAM clock locks, persistence mode, live throttle LEDs, and **MSI Afterburner-style 14-bin V/F Curve Editor** with Shift+Flatten undervolting.
  - **CPU, Cache/Ring, SA & iGPU OC**: RAPL PL1/PL2/PL4/Tau, hardware-native **Intel DTT TCC Offset** max temp ceiling (`65–105°C`, works with Secure Boot ON!), individual **per-core sliders (`800–6200 MHz` P / `800–5400 MHz` E)**, live Intel/AMD **iGPU clock tuning**, plus FIVR (`MSR 0x150`), Turbo Ratio (`MSR 0x1AD`), and Ring/Cache (`MSR 0x620`) controls when Secure Boot lockdown is lifted and BIOS allows writes.
  - **Auto-OC Scanner & Stress/Benchmark Suite**: real CUDA Driver API (`libcuda.so.1`) PTX FP32 FMA + 128 MB GDDR7 integrity kernels and compiled 24-thread FP64 FMA C engine (`1T + All-Core`) with automatic safety backoff and restore.
- **Zero-Stutter GPU-Composited AeroBlade Fans**: Web Animations API off-main-thread rotors driven independently by live CPU and GPU RPM with `±150 RPM` hysteresis deadband; UI compositing strictly pinned to **Mesa iGPU** so opening HELION never wakes the dGPU.
- **Native `ENEK5130` 3-Target RGB Studio**: direct 11-byte `0xA4` HID Feature Reports for `0x21` (4-Zone Keyboard), `0x65` (Lid Crest), and `0x83` (Chassis LED) — supporting Static, Breathing, Neon, Wave, Shifting, Zoom, **Meteor**, **Twinkle**, **Thermal-Sync**, **CPU-Load**, and Off.
- **All-in-One `SYSTEM` Hub**: Game Boost toggle, display brightness & `gdctl` refresh rate, PipeWire volume/mute/sink control, live NVMe SMART health & I/O, non-loopback network throughput, signed battery charge/discharge watts (`+W`/`-W`) + ETA, GPU Wake Process Inspector, and top-30 process manager with P-Core pinning.
- **Drivers, BIOS/LVFS Center, Settings & Manual**: multi-distro GPU driver switcher (`nvidia-open` / `nvidia-proprietary` / `nouveau` / CUDA), streaming install console, **BIOS & LVFS Firmware Update Center**, visual UEFI MOK Manager guide, guarded **Reboot to UEFI BIOS Setup**, **3 structural UI skins × 4 color palettes**, **10 languages** (`i18n.js`), searchable step-by-step **Manual**, **Multi-CPU/GPU Tuning Playbooks**, **`SECURE BOOT & UVP`** guide, and GNOME top-bar **System Tray** (`StatusNotifierItem`).

---

## Download & Install (Recommended — No Source Code Needed)

Grab the ready-to-install file for your Linux distro directly from **[GitHub Releases (Latest)](https://github.com/ATO3FIX/helion/releases/latest)**:

| Your Linux Distro | File to Download | How to Install |
| :--- | :--- | :--- |
| **Fedora / Nobara / RHEL / Rocky / AlmaLinux** | `helion-3.2.2-1.fedora.noarch.rpm` | Double-click in Software, or run: `sudo dnf install ./helion-3.2.2-1.fedora.noarch.rpm` |
| **Ubuntu / Debian / Pop!_OS / Linux Mint** | `helion_3.2.2-1_all.deb` | Double-click, or run: `sudo apt install ./helion_3.2.2-1_all.deb` |
| **Arch Linux / CachyOS / EndeavourOS / Manjaro** | `helion-3.2.2-1-any.pkg.tar.zst` | Run: `sudo pacman -U ./helion-3.2.2-1-any.pkg.tar.zst` |
| **openSUSE Tumbleweed / Leap** | `helion-3.2.2-1.opensuse.noarch.rpm` | Run: `sudo zypper install ./helion-3.2.2-1.opensuse.noarch.rpm` |
| **Any Linux Distro (Universal One-File)** | `helion-3.2.2-linux-installer.run` | Run: `chmod +x helion-3.2.2-linux-installer.run && ./helion-3.2.2-linux-installer.run` |

After installing, launch **HELION** from your application menu or run `helion`. Verify integrity anytime with `sha256sum -c SHA256SUMS.txt`.

> **Tip:** To enable the optional GNOME top-bar tray icon next to Wi-Fi/Sound/Battery, install `gnome-shell-extension-appindicator`, log out and back in once, and click **ENABLE TRAY** inside `Settings`.

### Install from Source (Developers)

```bash
git clone https://github.com/ATO3FIX/helion.git
cd helion

# 1. Universal multi-distro install (auto-detects Fedora, Arch, Ubuntu/Debian, openSUSE)
sudo ./helion install-driver

# 2. Optional: build all native distro packages locally into dist/
bash packaging/build-packages.sh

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
Reboot, press any key on the blue **Perform MOK management** screen, choose **Enroll MOK → Continue → Yes**, enter your one-time enrollment code, and reboot. Future kernel updates re-sign automatically via DKMS.

---

## CLI Reference

| Command | Description |
| :--- | :--- |
| `helion` | Launch native GTK4 + WebKitGTK 6.0 desktop cockpit |
| `helion --mock` | Launch UI with simulated PHN16-73 telemetry (safe testing anywhere) |
| `helion serve --port 8420` | Serve local Web Cockpit + REST API on `127.0.0.1:8420` |
| `helion install-driver` | Run universal multi-distro DKMS + udev + Polkit + systemd installer |
| `helion doctor` | Run 9-point DMI, CPU, thermals, WMI, HID, RAPL, GPU & driver check |
| `helion ctl status` | Print live colorized hardware telemetry dashboard |
| `helion ctl oc status` | Show live CPU RAPL/PL4/TCC/MSR, iGPU & RTX NVML OC state |
| `helion ctl drivers` | Show EC, GPU, HID, distro, and system driver status |
| `helion ctl firmware [--refresh]` | Check installed BIOS vs manifest and Linux LVFS (`fwupdmgr`) |
| `helion ctl lab` | Enumerate WMI GUIDs, HIDraw devices, PCIe, RAPL & thermal zones |
| `helion test` | Run automated contract, syntax & live hardware integration tests |

---

## Documentation
- [ARCHITECTURE.md](ARCHITECTURE.md) — 4-layer architecture, IPC & security boundaries
- [CONTRACT.md](CONTRACT.md) — Kernel sysfs, `hwmon`, and daemon ↔ UI JSON schema
- [CHANGELOG.md](CHANGELOG.md) — Release history (`v1.0.0` → `v3.2.2`)
- [CONTRIBUTING.md](CONTRIBUTING.md) — Reporting bugs, hardware diagnostics & sole-developer policy
- [SECURITY.md](SECURITY.md) — Threat model & responsible vulnerability disclosure

## License
- `driver/` kernel module: **GPL-2.0-or-later** — see [driver/LICENSE](driver/LICENSE) (required for Linux kernel `EXPORT_SYMBOL_GPL` compatibility).
- `daemon/`, `ui/`, `packaging/`, `tests/`, docs & assets: **All Rights Reserved (Source-Available)** — see [LICENSE](LICENSE). Personal, unmodified use only; no unauthorized modification, rebranding, or redistribution.

*Copyright © 2026 ATO3FIX. HELION™ and the HELION crest logo are marks of ATO3FIX. Acer, Predator, Helios Neo, Nitro, Intel, Core Ultra, AMD, Ryzen, NVIDIA, and GeForce RTX are trademarks of their respective owners. HELION™ is an independent project not affiliated with Acer Inc.*
