# HELION — Cross-Module Interface Contract
**Target Hardware:** Acer Predator Helios Neo 16 AI (`PHN16-73`, board `Macan_ARX`, BIOS `V1.28`)
**CPU:** Intel Core Ultra 9 275HX (24 cores: 8 P-Cores, 16 E-Cores)
**GPU:** Intel Arrow Lake-S iGPU (`xe`) + NVIDIA GeForce RTX 5070 Ti Mobile (`GB205M`)
**RGB/HID:** Acer WMI Gaming v4 (`7A4DDFE7-5B5D-40B4-8595-4408E0CC7F56`), Acer WMI Battery (`79772EC5-04B1-4BFD-843C-61E7F77B6CC9`), ENE I2C-HID (`0CF2:5130`, `ENEK5130`), Acer I2C-HID (`1025:174B`)
**Target OS:** Fedora 45 Workstation (Linux 7.2+, Wayland, Python 3.15, GTK4 + WebKitGTK 6.0)

---

## 1. Directory Ownership
- `driver/` & `packaging/` → **driver-eng**
- `daemon/` → **daemon-eng**
- `ui/` → **ui-designer**
- `tests/`, `helion`, `README.md`, `ARCHITECTURE.md` → **qa-integrator**

---

## 2. Kernel Driver (`helion_ec`) Sysfs Contract
Base platform path: `/sys/devices/platform/helion-ec/` (also check fallback `/sys/devices/platform/acer-wmi/predator_sense/` and `/sys/module/linuwu_sense/drivers/platform:acer-wmi/acer-wmi/predator_sense/`)

### Platform & Thermal Controls (`/sys/devices/platform/helion-ec/`)
- `thermal_profile` (rw): `quiet` | `balanced` | `performance` | `turbo` | `custom`
- `thermal_profile_choices` (ro): space-separated available profiles
- `fan_mode` (rw): `auto` | `turbo` | `manual`
- `cpu_fan_pwm` (rw): `0`..`100` (percent)
- `gpu_fan_pwm` (rw): `0`..`100` (percent)
- `battery_limiter` (rw): `0` | `1` (80% charge cap)
- `battery_calibration` (rw): `0` | `1`
- `usb_charging` (rw): `0` | `1` (power-off USB charging)
- `lcd_override` (rw): `0` | `1` (LCD overdrive)
- `boot_sound` (rw): `0` | `1` (Predator boot animation/sound)
- `four_zone_rgb` (rw): `"<mode>,<speed>,<brightness>,<direction>,<r>,<g>,<b>"`
  - modes: `0`=static, `1`=breathing, `2`=neon, `3`=wave, `4`=shifting, `5`=zoom
- `per_zone_rgb` (rw): `"<r1>,<g1>,<b1>,<r2>,<g2>,<b2>,<r3>,<g3>,<b3>,<r4>,<g4>,<b4>,<brightness>"`
- `wmi_raw_query` (rw, root-only, guarded): `"<method_id_hex> <arg_hex>"` -> returns hex result on read
- `driver_version` (ro): e.g. `"1.0.0-phn16-73"`

### Hwmon Device (`name` = `helion_ec`)
- `fan1_input` (CPU fan RPM), `fan1_label` = `"CPU Fan"`
- `fan2_input` (GPU fan RPM), `fan2_label` = `"GPU Fan"`
- `pwm1` (0..255), `pwm1_enable` (0=full/turbo, 1=manual, 2=auto)
- `pwm2` (0..255), `pwm2_enable` (0=full/turbo, 1=manual, 2=auto)
- `temp1_input` (CPU EC temp m°C), `temp2_input` (GPU EC temp m°C), `temp3_input` (System EC temp m°C)

### Standard ACPI Platform Profile
- Registers with Linux `platform_profile` subsystem (`low-power`, `quiet`, `balanced`, `balanced-performance`, `performance`).

---

## 3. Daemon (`heliond`) ↔ UI (`helion-ui`) API Contract

### Transport
1. **Direct Python Bridge (default in GTK4+WebKitGTK)**: `helion-ui` imports `HelionController` directly from `daemon/heliond/controller.py` (or connects to `heliond` Unix socket `/run/helion/heliond.sock` / user fallback `/tmp/heliond-$UID.sock` if daemon is running).
2. **HTTP/JSON Local Bridge (also supported by `heliond` & `helion-ui --serve`)**:
   - `GET /api/telemetry` → Live telemetry snapshot JSON
   - `GET /api/capabilities` → Hardware & driver capabilities JSON
   - `GET /api/state` → Full control state + profiles JSON
   - `POST /api/action` → `{"action": "<name>", "params": {...}}` → `{"ok": true|false, "result": ..., "error": ...}`

### Telemetry Snapshot Schema (`GET /api/telemetry`)
```json
{
  "timestamp": 1735166400.12,
  "system": {
    "product_name": "Predator PHN16-73",
    "board_name": "Macan_ARX",
    "bios_version": "V1.28",
    "kernel": "7.2.11-300.fc45.x86_64",
    "os_name": "Fedora Linux 45 (Workstation Edition)",
    "uptime_sec": 12345
  },
  "driver": {
    "backend": "helion_ec | linuwu_sense | acer_wmi | none",
    "version": "1.0.0",
    "privileged": false,
    "module_loaded": false,
    "secure_boot": "enabled | disabled | unknown",
    "features": {
      "fan_control": false,
      "thermal_profile": false,
      "rgb_wmi": false,
      "rgb_hid": true,
      "battery_limiter": false,
      "rapl_control": false,
      "cpu_freq_control": false
    }
  },
  "cpu": {
    "model": "Intel(R) Core(TM) Ultra 9 275HX",
    "usage_percent": 14.2,
    "package_temp_c": 42.0,
    "avg_freq_mhz": 2100.0,
    "max_freq_mhz": 5400.0,
    "min_freq_mhz": 800.0,
    "governor": "powersave",
    "epp": "balance_performance",
    "turbo_enabled": true,
    "rapl": {
      "package_w": 18.4,
      "core_w": 9.2,
      "uncore_w": 1.1,
      "psys_w": 31.5,
      "pl1_w": 55.0,
      "pl2_w": 157.0,
      "tau_s": 28.0
    },
    "cores": [
      {"id": 0, "kind": "P", "online": true, "freq_mhz": 3400, "max_mhz": 5400, "min_mhz": 800, "usage_percent": 22.0, "temp_c": 41.0}
    ]
  },
  "gpu": {
    "igpu": {"name": "Intel Arrow Lake-S Graphics", "driver": "xe", "pci": "00:02.0", "status": "active"},
    "dgpu": {
      "name": "NVIDIA GeForce RTX 5070 Ti Mobile",
      "driver": "nouveau | nvidia",
      "pci": "02:00.0",
      "runtime_status": "suspended | active",
      "temp_c": null,
      "power_w": null,
      "power_limit_w": null,
      "usage_percent": null,
      "vram_used_mb": null,
      "vram_total_mb": null,
      "clock_mhz": null
    }
  },
  "fans": {
    "mode": "auto",
    "cpu_rpm": 0,
    "gpu_rpm": 0,
    "cpu_pwm_pct": 0,
    "gpu_pwm_pct": 0,
    "telemetry_available": false,
    "curves": {
      "cpu": [[40, 20], [55, 35], [70, 58], [82, 80], [92, 100]],
      "gpu": [[40, 20], [55, 38], [68, 60], [78, 82], [87, 100]]
    }
  },
  "thermals": {
    "zones": [{"name": "TCPU", "temp_c": 41.0}],
    "dimms": [{"name": "DDR5 DIMM A", "temp_c": 36.5}],
    "nvme": [{"name": "NVMe 0", "temp_c": 38.0}],
    "wifi_temp_c": 34.0
  },
  "memory": {
    "total_gb": 32.0,
    "used_gb": 8.4,
    "percent": 26.2,
    "swap_used_gb": 0.0
  },
  "power": {
    "ac_online": true,
    "battery_percent": 80,
    "battery_status": "Not charging",
    "battery_power_w": 0.0,
    "battery_voltage_v": 15.8,
    "battery_health_pct": 98.5,
    "battery_cycles": 12,
    "battery_limiter": false,
    "usb_charging": false,
    "usbc_ports": [{"name": "USBC000:001", "online": false, "voltage_v": 0.0}]
  },
  "toggles": {
    "thermal_profile": "balanced",
    "lcd_override": false,
    "boot_sound": true,
    "battery_limiter": false,
    "battery_calibration": false,
    "usb_charging": false,
    "turbo_boost": true
  },
  "rgb": {
    "mode": "wave",
    "brightness": 80,
    "speed": 5,
    "direction": "right",
    "zones": ["#FF5A1F", "#FFB000", "#00E5FF", "#FF5A1F"],
    "reactive_source": "none | cpu_temp | gpu_temp | cpu_load",
    "hid_devices": [{"path": "/dev/hidraw3", "name": "ENEK5130", "vid": "0CF2", "pid": "5130", "accessible": false}]
  }
}
```

### Actions (`POST /api/action`)
- `set_thermal_profile`: `{"profile": "quiet|balanced|performance|turbo|custom"}`
- `set_fan_mode`: `{"mode": "auto|turbo|manual|curve", "cpu_pwm": 50, "gpu_pwm": 50}`
- `set_fan_curve`: `{"target": "cpu|gpu", "points": [[40,20], ...], "hysteresis_c": 3}`
- `set_toggle`: `{"key": "battery_limiter|battery_calibration|usb_charging|lcd_override|boot_sound|turbo_boost", "value": true}`
- `set_rgb`: `{"mode": "static|breathing|neon|wave|shifting|zoom|thermal|load", "brightness": 80, "speed": 5, "direction": "left|right", "zones": ["#FF5A1F", ...], "reactive_source": "none|cpu_temp|gpu_temp|cpu_load"}`
- `set_cpu_policy`: `{"governor": "powersave|performance", "epp": "power|balance_power|balance_performance|performance", "p_max_mhz": 5400, "e_max_mhz": 4600}`
- `set_core_online`: `{"core_id": 12, "online": false}`
- `set_rapl`: `{"pl1_w": 65, "pl2_w": 140, "tau_s": 28}`
- `set_gpu_pm`: `{"control": "auto|on"}`
- `save_profile`: `{"name": "Night Stealth"}`
- `load_profile`: `{"name": "Night Stealth"}`
- `delete_profile`: `{"name": "Night Stealth"}`
- `get_hardware_lab`: `{}` → returns full WMI GUIDs, HIDraw devices, PCIe tree, cooling devices, thermal zones, RAPL domains
- `wmi_raw_query`: `{"method_id": "0x...", "arg": "0x...", "confirm": true}`
- `export_snapshot`: `{}` → returns full JSON hardware diagnostic bundle
