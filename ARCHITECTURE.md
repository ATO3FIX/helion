# HELION Architecture

HELION is structured into four strictly decoupled layers bound together by [CONTRACT.md](CONTRACT.md):

```text
┌─────────────────────────────────────────────────────────────────────────┐
│  Layer 4: Presentation (ui/)                                            │
│  GTK4 + libadwaita + WebKitGTK 6.0 (ui/helion_ui.py)                    │
│  5-View Cockpit (HTML/CSS/Canvas/SVG, zero npm) + Embedded 127.0.0.1    │
│  HTTP Bridge + Zero-Flash __HELION_BOOTSTRAP__ Hydration                │
└───────────────────────────────┬─────────────────────────────────────────┘
                                │ Unix Socket JSON-RPC (/run/helion/heliond.sock)
                                │ OR Direct Python Import (HelionController)
┌───────────────────────────────▼─────────────────────────────────────────┐
│  Layer 3: Hardware Control Daemon (daemon/heliond/)                     │
│  HelionController  ──► TelemetryReader (24-core P/E, coretemp, RAPL,    │
│                    │   DRM/PCIe GPU, thermal_zone, spd5118, nvme, BAT1) │
│                    ├── DriverBridge + FanCurveEngine (PID/hysteresis,   │
│                    │   hard >=95°C emergency 100% override)             │
│                    ├── RgbEngine (WMI sysfs + ENE 0CF2:5130 HIDraw +    │
│                    │   4Hz Thermal/Load Reactive Loop)                  │
│                    ├── SiliconController + ProfileManager (CPU policy,  │
│                    │   CPU 0 lock, clamped RAPL MSR+MMIO, dGPU PM)      │
│                    └── HardwareLab (WMI/HID/PCIe/RAPL/guarded raw WMI)  │
└───────────────┬───────────────────────────────────┬─────────────────────┘
                │ Sysfs / hwmon / platform_profile  │ Direct sysfs / ioctl
┌───────────────▼───────────────────────┐ ┌─────────▼─────────────────────┐
│  Layer 2: Kernel Driver (driver/)     │ │  Standard Linux Subsystems    │
│  helion_ec.ko (DKMS + MOK signed)     │ │  • /sys/devices/system/cpu/   │
│  • /sys/devices/platform/helion-ec/   │ │  • /sys/class/powercap/       │
│  • hwmon "helion_ec"                  │ │  • /sys/class/hwmon/          │
│  • Linux platform_profile (6.12–7.2+) │ │  • /sys/class/drm/ & pci/     │
│  • Softdep coexistence w/ acer-wmi    │ │  • /dev/hidraw* (ENEK5130)    │
└───────────────┬───────────────────────┘ └───────────────────────────────┘
                │ ACPI WMI Method Execution (wmi_lock serialized)
┌───────────────▼─────────────────────────────────────────────────────────┐
│  Layer 1: Acer Predator PHN16-73 (Macan_ARX, BIOS V1.28) Firmware/EC    │
│  • GUID 7A4DDFE7-5B5D-40B4-8595-4408E0CC7F56 (Acer WMID Gaming v4)      │
│  • GUID 79772EC5-04B1-4BFD-843C-61E7F77B6CC9 (Acer BatteryControl)      │
│  • ENE I2C-HID 0CF2:5130 (4-Zone RGB MCU) & Acer 1025:174B              │
└─────────────────────────────────────────────────────────────────────────┘
```

---

## 1. Kernel Driver Layer (`driver/helion_ec.c`, `driver/helion_ec.h`)

- **Hardware Binding & Safety**:
  - DMI match table strictly targets `Acer` / `Predator PHN16-73` / `Macan_ARX` (overridable via `force_phn16_73=1`).
  - All ACPI WMI transactions are serialized under `data->wmi_lock` mutex, emit sysfs values with `sysfs_emit()`, and validate every range before calling firmware.
  - Coexists cleanly with upstream `acer-wmi` via `MODULE_SOFTDEP("pre: wmi acer-wmi")` and an independent platform device `/sys/devices/platform/helion-ec/` (with optional full-takeover `blacklist acer-wmi` documented in `packaging/helion-ec.conf`).
- **Acer WMI Protocol Implemented**:
  - **Gaming v4 (`7A4DDFE7-5B5D-40B4-8595-4408E0CC7F56`)**:
    - Method `5` (`GET_GAMING_SYS_INFO`): EC CPU/GPU/System temps (`0x0101`, `0x0A01`, `0x0501`) and CPU/GPU fan RPM (`0x0201`, `0x0601`).
    - Method `14` (`SET_GAMING_FAN_BEHAVIOR`): fan bitmap (`BIT(0)` CPU, `BIT(3)` GPU) + mode bits `17:16` / `23:22` (`1`=auto, `2`=turbo, `3`=manual).
    - Method `16` (`SET_GAMING_FAN_SPEED`): fan index (`0x01` CPU, `0x04` GPU) + PWM percentage `0..100`.
    - Methods `22`/`23` (`SET`/`GET_GAMING_MISC_SETTING`): USB off-charge (`0x0003`), boot audio/logo (`0x0005`), LCD overdrive (`0x0008`), supported profiles (`0x000A`), Predator v4 thermal profile (`0x000B`).
    - Methods `2`, `6`, `20`/`21`: LED controller wake, per-zone static RGB `[BIT(zone), r, g, b]`, and 16-byte 4-zone effect RGB (`direction`: `1`=right-to-left / left, `2`=left-to-right / right).
  - **BatteryControl (`79772EC5-04B1-4BFD-843C-61E7F77B6CC9`)**:
    - Methods `20`/`21`: 80% battery charge limiter (`mask 0x01`) and battery calibration (`mask 0x02`).
- **Kernel Subsystem Integration**:
  - Exposes all 14 contracted sysfs attributes under `/sys/devices/platform/helion-ec/`.
  - Registers `hwmon` device `helion_ec` (`fan1..2_input/label`, `pwm1..2`, `pwm1..2_enable`, `temp1..3_input/label`).
  - Registers Linux `platform_profile` using compile-time `#if LINUX_VERSION_CODE >= KERNEL_VERSION(6, 14, 0)` guards so it builds cleanly on both Fedora Linux 6.12–6.13 and 6.14–7.2+/7.3+.

---

## 2. Daemon & Telemetry Layer (`daemon/heliond/`)

- **Zero External Dependencies**: Pure Python 3.15 stdlib + Fedora system `psutil`.
- **`telemetry.py` (`TelemetryReader`)**:
  - Classifies Arrow Lake-HX hybrid cores via `/sys/devices/cpu_core/cpus` (`0–7` P-Cores) and `/sys/devices/cpu_atom/cpus` (`8–23` E-Cores) with frequency-based fallback.
  - Maps non-contiguous Arrow Lake physical `topology/core_id` values (`0,4,16,20,24,28,40,44` and `8..15,32..39`) accurately to all 24 `coretemp` sensors.
  - Computes instantaneous Intel RAPL power via `energy_uj` delta + `max_energy_range_uj` wrap-around handling, degrading gracefully on `EACCES` when unprivileged while still reading PL1/PL2/Tau limits.
  - Avoids waking a `D3Cold`-suspended RTX 5070 Ti dGPU during telemetry polls; queries `nvidia-smi` only when `driver == "nvidia"` and active.
- **`driver_bridge.py` (`DriverBridge` & `FanCurveEngine`)**:
  - Auto-detects backends in priority order: `helion_ec` → `linuwu_sense` → `acer_wmi` → `none`.
  - Runs a background hysteresis fan-curve thread with immediate ramp-up, smooth 8%/tick ramp-down after dropping `hysteresis_c` below peak, and a hard **`>=95°C → 100%`** thermal emergency override.
- **`rgb_engine.py` (`RgbEngine`)**:
  - Writes through `helion_ec` sysfs (`four_zone_rgb` / `per_zone_rgb`) or falls back to direct ENE `0CF2:5130` `HIDIOCSFEATURE`/output reports on `/dev/hidraw*`.
  - Drives a 4 Hz software reactive loop for `thermal` (35–90 °C Cryo-Cyan → Solar-Amber → Crimson) and `load` (per-cluster CPU utilization) modes.
- **`silicon_ctrl.py` (`SiliconController` & `ProfileManager`)**:
  - Enforces CPU 0 hard online lock, clamps RAPL bounds (`PL1 15–125 W`, `PL2 25–190 W`, `PL2 >= PL1`, `Tau 1–128 s`) across both MSR (`intel-rapl:0`) and MMIO (`intel-rapl-mmio:0`) domains, and persists state/profiles to `$HELION_CONFIG_DIR` (systemd `/var/lib/helion`) or `~/.config/helion`.
- **`server.py` (`HelionDaemonServer`)**:
  - Exposes a strictly loopback (`127.0.0.1`) HTTP/JSON server with optional `X-Helion-Token` authentication alongside a Unix Domain Socket JSON-RPC server (`/run/helion/heliond.sock` or `/tmp/heliond-$UID.sock`) so a privileged systemd daemon safely serves an unprivileged Wayland desktop UI.

---

## 3. Native UI Layer (`ui/`)

- **`ui/helion_ui.py`**: Launches a native GTK 4 + libadwaita (`Adw.ApplicationWindow`, `app_id = org.helion.CommandSuite`) hosting a `WebKitGTK 6.0` `WebView` pointed at an embedded ephemeral `127.0.0.1` HTTP bridge. Injects `window.__HELION_BOOTSTRAP__` into `index.html` for zero-flash first paint.
- **`ui/fallback_backend.py` (`HelionBackendAdapter`)**: Connects in priority order:
  1. Running privileged `heliond` Unix socket (`UnixSocketClientBackend`, verified against the exact `server.py` JSON-RPC wire protocol)
  2. Direct in-process `HelionController` import (`direct:HelionController`)
  3. Stateful PHN16-73 fallback simulator (`--mock` or daemon absent)
- **`ui/web/`**: Five modular views (`app.js`, `styles.css`, `index.html`) backed by dedicated high-DPI Canvas/DOM instruments: `turbines.js`, `oscilloscope.js`, `silicon.js`, `fancurve.js`, and `keyboard.js`.

---

## 4. Security & Privilege Model

- **Defense-in-Depth for Raw WMI**: `wmi_raw_query` requires four independent gates: UI interlock checkbox (`confirm: true`), root `CAP_SYS_ADMIN`, sysfs mode `0600` (excluded from `99-helion.rules`), and kernel module parameter `enable_raw_wmi=1` (defaults to `0`).
- **Hardened `heliond.service`**: Runs with `NoNewPrivileges=yes`, `PrivateTmp=yes`, `ProtectHome=yes`, `StateDirectory=helion`, `Environment=HELION_CONFIG_DIR=/var/lib/helion`, `RestrictAddressFamilies=AF_UNIX AF_INET`, minimal `CapabilityBoundingSet`, and loopback-only HTTP + `X-Helion-Token`.
- **Secure Boot Compatibility**: DKMS + `packaging/sign-mok.sh` + `driver/sign-helion-dkms.sh` maintain persistent X.509 RSA-4096 signing keys in `/etc/pki/helion` (`0700`/`0600`) so `helion_ec.ko` remains signed across Fedora kernel upgrades.
