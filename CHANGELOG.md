# Changelog

All notable changes to **HELION** are documented in this file.

## [3.2.2] — Dedicated OC Playbooks Tab
### Added
- **Dedicated `OC → PLAYBOOKS` Sub-Tab**: surfaced the multi-hardware CPU & GPU Tuning Playbooks (auto-detected Intel & AMD CPU and NVIDIA & AMD GPU profiles with one-click recipes) directly inside **Overclocking Studio** right next to `BASIC`.
- **Quick Jump from `OC → BASIC`**: added a `CPU / GPU PLAYBOOKS →` button next to the active preset indicator so users spot tuned recipes immediately.
- **Two-Way Sync**: profile selectors, tuning notes, and recipe buttons stay synchronized between `OC → PLAYBOOKS` and `Manual → Hardware Playbooks`.

## [3.2.1] — Multi-Distro Native Installers & Thermal-Paced Auto-OC
### Added
- **Downloadable Installers on GitHub Releases**: added ready-to-install packages for every major Linux family (`helion-3.2.1-1.fedora.noarch.rpm` for Fedora/Nobara/RHEL, `helion-3.2.1-1.opensuse.noarch.rpm` for openSUSE, `helion_3.2.1-1_all.deb` for Ubuntu/Debian/Pop!_OS/Linux Mint, `helion-3.2.1-1-any.pkg.tar.zst` for Arch/CachyOS/EndeavourOS/Manjaro, universal self-extracting `helion-3.2.1-linux-installer.run`, and `SHA256SUMS.txt`).
- **Automated Package Builder (`packaging/build-packages.sh`) & Release Workflow (`.github/workflows/release.yml`)**: builds and validates all 5 distro packages automatically on every tagged release.
- **Window Maximize/Restore & Spring Morph Transitions**: added `[Restore] [Maximize] [Close]` headerbar controls with fluid MacBook-style spring transitions and widescreen layout safeguards.
- **Auto-OC Scanner Upgrades**: added CPU core cluster scope (`BOTH P + E`, `P-CORES ONLY`, `E-CORES ONLY`), **Strictly Clocks Only (No Voltage)** mode, live Stress Workload breakdown card, **3D Physics + Int Hash + Cache Sweep** workload, and **Auto-Boost Fans During Scan**.

### Fixed
- **CPU/GPU Auto-Scan Thermal Abort at Target Temp (e.g. `85°C` on E-Cores)**: implemented 4-layer adaptive thermal pacing — temporary hardware Intel DTT TCC Offset ceiling, automatic AeroBlade Turbo fan boost (restoring the true live pre-scan hardware fan mode), sliced `0.65s`/`0.35s` self-verifying compute bursts with adaptive duty-cycle cooldown pauses, and emergency-only hard aborts (`>= 96–99°C` CPU / `>= 90–92°C` GPU).
- **Auto-OC Backoff Tooltip & Ceiling Inputs**: preserved the `?` tooltip when switching backoff units and defaulted CPU `MAX CEIL` to `4700 MHz` when `E-CORES ONLY` is selected.

## [3.2.0] — Saved OC Profiles, Tray Controls, About & Bug Reporter
### Added
- **Saved Overclock Profiles Tab (`OC → SAVED PROFILES`)**: name, save, load, and delete complete OC snapshots (CPU PL1/PL2/PL4/Tau, Turbo Boost, per-core targets, CPU/GPU max temp limits, GPU offsets/TGP/V/F curve, and iGPU clocks) with a **"Run on Startup"** checkbox that auto-applies your chosen profile when `heliond` starts.
- **Top-Bar System Tray & Start Minimized**: added **Start Minimized to Tray** toggle (`--minimized`), native `StatusNotifierItem` status check + 1-click GNOME AppIndicator enable button inside Settings, and custom icon resolution from `/usr/share/icons/hicolor/scalable/apps/helion.svg`.
- **About the Developer (`ATO3FIX`) Card**: added dedicated sole-developer info card inside Settings with GitHub, Releases, and Bug Report shortcuts.
- **Privacy-Preserving Bug Reporter (`Settings → REPORT A BUG`)**: collects anonymized system diagnostics (no hostname, IP, serials, or usernames) and submits privately through an optional opaque HTTPS relay (`packaging/bug-relay.json` / `HELION_BUG_RELAY_URL`) without ever exposing a maintainer email address — falling back cleanly to a pre-filled GitHub Issue or clipboard copy.

### Fixed
- **dGPU Staying Awake at Idle (~5W)**: replaced `lspci -D` and PCIe config-space reads (`current_link_speed`/`width`) on suspended devices with pure `pci.ids` lookup, filtered tiny idle desktop compositors (`<96 MB`) in the NVML worker so RTD3 idle backoff fires properly, and force-killed stale workers when suspended instead of calling `nvmlShutdown()`.
- **Auto-Restore Turbo Boost**: persisted `turbo_boost` across restarts so `auto_restore_profile` restores it cleanly alongside `thermal_profile`.

## [3.1.0] — Multi-Distro Linux Release
### Added
- **Universal Multi-Distro Installer (`packaging/install.sh`)**: auto-detects and installs dependencies across **Fedora / Nobara / RHEL** (`dnf`), **Arch / CachyOS / EndeavourOS / Manjaro** (`pacman`), **Ubuntu / Debian / Pop!_OS / Linux Mint** (`apt-get`), and **openSUSE Tumbleweed / Leap** (`zypper`).
- **Multi-Distro Driver Manager (`daemon/heliond/driver_manager.py`)**: GPU driver & CUDA install/switch jobs and package detection now adapt automatically across `dnf`, `pacman`, `apt-get`, and `zypper` (with `distro_family` & `distro_name` reported in `get_driver_status`).

### Fixed
- Cleared `DRI_PRIME=0` notice on launch in `ui/helion_ui.py` while keeping compositing strictly pinned to Mesa iGPU.

## [3.0.0] — Universal Edition
### Added
- **Universal Predator & Nitro Driver (`helion_ec` `1.1.0-universal`)**: expanded DMI table to 23 Intel & AMD entries (`PHN*`, `PH*`, `PT*`, `AN*`, `ANV*`) plus Generic Acer Gaming v4 WMI GUID auto-probe.
- **Multi-Vendor CPU & GPU Support**: AMD Ryzen (`k10temp`/`zenpower`, `amd-pstate`, `cpufreq/boost`, `ryzenadj` detection), AMD Radeon (`amdgpu`), and adaptive Intel/AMD silicon die maps.
- **Live Intel/AMD iGPU + CPU Cache/Ring & SA OC (`OC → EXPERT`)**: live Intel `gt0/rps_*_freq_mhz` & AMD `pp_dpm_sclk` control (works with Secure Boot ON), plus `MSR 0x620` Ring/Cache ratios & `MSR 0x150` Ring/SA/iGPU voltages.
- **CPU & GPU Stress Tests & Benchmarks (`OC → STRESS & BENCH`)**: compiled 24-thread C FP64 FMA engine (`1T + All-Core`) & isolated CUDA PTX FP32 FMA + GDDR7 bandwidth benchmark/stress suite with thermal auto-stop and checksum verification.
- **Live Signed Battery Power (`+W` Charging / `-W` Discharging / `AC Bypass`) & GPU Wake Process Inspector** (`/proc/*/fd` non-waking scanner showing processes holding `/dev/nvidia0`).
- **Multi-CPU/GPU Tuning Playbooks, `SECURE BOOT & UVP` Guide, `?` Tooltips on Expert/Auto-Scan/Bench, `/sys/class/firmware-attributes/` Detection & Guarded `REBOOT TO UEFI BIOS SETUP`**.

### Fixed
- **Keyboard flashing on every click**: scoped `[data-profile]` listeners to `button[data-profile]` so `<body data-profile>` never triggers `set_thermal_profile` on event bubble.
- **Fan animation stutter on poll**: added early-return change guard in `updateKineticDial()`, removed SVG `<feGaussianBlur>` filter, and added `contain: strict; isolation: isolate;` on `.turbine-stack`.
- **HELION UI waking dGPU (5W idle)**: pinned GTK4/WebKitGTK compositing strictly to Mesa iGPU (`DRI_PRIME=0`, `50_mesa.json`, Mesa Vulkan ICD).
- **Network I/O showing 0.00 MB/s**: filtered out `lo` and virtual NICs so live Wi-Fi/Ethernet (`wlp*`/`enp*`) throughput displays accurately.

## [2.1.0]
### Added
- **BIOS & LVFS Firmware Update Center** inside the `DRIVERS` tab (`daemon/heliond/firmware_checker.py`, `packaging/firmware-manifest.json`):
  - Live DMI BIOS readout (`V1.28`, vendor, date, EC release), extensible local/optional HTTPS BIOS manifest with semantic version comparison (`up_to_date` / `update_available` / `newer_than_manifest`).
  - Live Linux LVFS / `fwupdmgr` device inventory & update checks (handles exit code `2` cleanly and never auto-flashes BIOS).
  - Safe `open_url` desktop browser handler (strict `https://` validation) launching the official Acer PHN16-73 BIOS downloads page.
  - New `check_firmware_updates` action and `helionctl firmware [--refresh]` CLI command.

## [2.0.0]
### Added
- **3 Structural UI Skins (MSI Afterburner-style)** independent of the 4 color schemes: `Helion Aerospace` (default), `Cyber Rack // Afterburner` (horizontal riveted top rack), and `Stealth HUD // Floating Glass` (translucent bottom dock) — 12 unique visual combinations.
- **All-in-One `SYSTEM` Hub**: one-click **Game Boost**, display brightness & `gdctl` refresh rate switcher, PipeWire audio command (`0–150%` volume, mute, mic, output sink), live NVMe SMART health & I/O (`nvme`/`smartctl`), network throughput, battery ETA, and top-30 process manager with 1-click **P-Core pinning**, priority boost, and kill.
- **Dedicated `MANUAL` Tab** with 3 sub-tabs: interactive **Step-by-Step by Tab** guide, **Core Ultra 9 275HX + RTX 5070 Ti Community Tuning Playbook** with 6 one-click apply recipes, and **Troubleshooting & Recovery**.
- **Per-Core CPU Clock OC Above Stock**: unlocked individual sliders up to `6200 MHz` (`62x`) on P-Cores and `5400 MHz` (`54x`) on E-Cores (with MSR lock-state reporting and persisted target ratios).
- **GNOME Top-Bar System Tray Icon** (`ui/tray.py`) using pure-Python D-Bus `StatusNotifierItem` + `com.canonical.dbusmenu` with live temperature status, profile submenu, Game Boost, 80% Battery Guard, and Minimize-to-Tray on close.
- **GitHub Readiness**: CI workflow, issue templates, `CONTRIBUTING.md`, `SECURITY.md`, `.gitignore`, scrubbed local paths, and screenshot showcase.

### Fixed
- Eliminated AeroBlade fan animation stutter during 1 Hz telemetry polling by removing the `40ms` `setInterval` loop, adding a `±150 RPM` hysteresis deadband, and switching to single async `updatePlaybackRate()` commits driven independently by CPU and GPU fan RPM.

## [1.2.0]
### Added
- Native **ENEK5130 (`0CF2:5130`) I2C-HID RGB Engine** using verified 11-byte `0xA4` HID Feature Reports across all 3 physical PHN16-73 targets (`0x21` 4-Zone Keyboard, `0x65` Lid Crest, `0x83` Chassis LED), plus `Meteor`, `Twinkle`, and `Off` modes.
- **24-Core Individual Per-Core Clock Tuner** with favored `5.4 GHz` P-Core (`P01`, `P05`) indicators.
- **3 Additional Futuristic Color Schemes** (`Cryo Valkyrie`, `Emerald Matrix`, `Aether Ultraviolet`) while preserving `Obsidian Solar` as default.
- **Built-in Hover `?` Tooltips** across controls (viewport-clamped).
- **UEFI Secure Boot & MOK Manager Visual Guide** inside `DRIVERS` with live `mok_info` and 1-click key enrollment queue.

### Fixed
- Fixed Chroma RGB flashing/reverting on PHN16-73 by prioritizing direct `ENEK5130` HIDraw over WMI Method 2.

## [1.1.0]
### Added
- **Max CPU & GPU Temperature Limits** (`65–105°C` CPU via hardware-native Intel DTT TCC Offset working even with Secure Boot ON; `60–87°C` GPU via NVML thresholds + RTD3-safe closed-loop thermal guard).
- **MSI Afterburner-Style Interactive GPU V/F Curve Editor** (14 draggable voltage-bin nodes, Shift+Flatten undervolt ceiling, live operating crosshair, 4 presets).
- **New `DRIVERS` Tab** with live GPU driver detection (`nvidia-open` / `nvidia-proprietary` / `nouveau`), allowlisted streaming Fedora `dnf`/`akmods`/`dkms`/`udev` job runner, and live log console.
- **New `SETTINGS` Tab** with instant 10-language localization (`i18n.js`), poll interval, `°C`/`°F` live conversion, animation quality, startup view, and D3cold sleep guard toggle.

### Fixed
- Fixed `power_limit_w` reporting `NoneW` on RTX 5070 Ti Mobile via `nvmlDeviceGetEnforcedPowerLimit` fallback.
- Offscreen-cached turbine housing/rotor rendering and active-tab-scoped telemetry polling.

## [1.0.1]
### Fixed
- **Kinetic Mode Dial Snap-Back Bug** (`driver/helion_ec.h`, `helion_ec.c`): fixed Acer WMI Gaming v4 bitmasks (`ACER_MISC_SETTING_IDX_MASK = GENMASK_ULL(7, 0)`, `VAL_MASK = GENMASK_ULL(15, 8)`).
- **RTX 5070 Ti 5W Idle Bug (RTD3 D3cold)**: isolated NVML and CUDA inside on-demand child workers with PCIe `runtime_status` checking and `20s` passive cooldown so the GPU returns to `0.0W` D3cold.

### Added
- **Auto-OC Scanner** (`daemon/heliond/oc_scanner.py`): real CUDA Driver API (`libcuda.so.1`) PTX FP32 FMA + 128 MB GDDR7 integrity kernels and 24-thread FP64 FMA C benchmark with automatic safety backoff and restore.
- **CPU Turbo Ratio Multiplier Controls (`MSR 0x1AD` / `0x650`)**.

## [1.0.0]
### Added
- Initial release of **HELION** for **Acer Predator Helios Neo 16 AI (`PHN16-73` / `Macan_ARX`)** on Fedora Linux 45:
  - Custom DKMS kernel module `helion_ec` (`platform_profile`, `hwmon`, WMI Gaming v4 & BatteryControl sysfs, Secure Boot MOK signing scripts).
  - Zero-dependency `heliond` daemon, `helionctl` CLI, and native GTK4 + libadwaita + WebKitGTK 6.0 desktop cockpit (`DECK`, `SILICON`, `OC`, `THERMAL`, `CHROMA`, `FORGE`).
  - Wayland-native NVML RTX 5070 Ti Mobile overclocking (`ctypes`) and Intel Core Ultra 9 275HX RAPL PL1/PL2/PL4/Tau + FIVR MSR `0x150` lab.
