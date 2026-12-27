"""HELION UI Backend Adapter & Realistic PHN16-73 Fallback Telemetry Provider.

Connects to the live Helion daemon (Unix socket or direct HelionController import)
when available, and seamlessly falls back to a rich, stateful PHN16-73 simulation
backend so the cockpit can always render, respond to actions, and be tested even
before the daemon or kernel driver is loaded.
"""

from __future__ import annotations

import copy
import json
import math
import os
import platform
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional


REPO_ROOT = Path(__file__).resolve().parent.parent
DAEMON_DIR = REPO_ROOT / "daemon"


class FallbackPHN1673Backend:
    """Rich stateful PHN16-73 (Macan_ARX) telemetry & control simulator."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._start_time = time.time()
        self._profile = "balanced"
        self._fan_mode = "auto"
        self._manual_cpu_pwm = 48
        self._manual_gpu_pwm = 46
        self._hysteresis_c = 3

        self._toggles: Dict[str, Any] = {
            "thermal_profile": "balanced",
            "lcd_override": True,
            "boot_sound": False,
            "battery_limiter": True,
            "battery_calibration": False,
            "usb_charging": True,
            "turbo_boost": True,
        }

        self._curves: Dict[str, List[List[int]]] = {
            "cpu": [[40, 22], [55, 36], [70, 58], [82, 82], [92, 100]],
            "gpu": [[40, 20], [55, 38], [68, 62], [78, 84], [87, 100]],
        }

        self._cpu_policy: Dict[str, Any] = {
            "governor": "powersave",
            "epp": "balance_performance",
            "p_max_mhz": 5400,
            "e_max_mhz": 4600,
        }

        self._rapl: Dict[str, float] = {
            "pl1_w": 65.0,
            "pl2_w": 157.0,
            "pl4_w": 291.0,
            "tau_s": 28.0,
        }

        self._oc_preset = "stock"
        self._gpu_oc: Dict[str, Any] = {
            "available": True,
            "sleeping": False,
            "runtime_status": "active",
            "reason": None,
            "name": "NVIDIA GeForce RTX 5070 Ti Mobile",
            "vbios": "98.05.3A.00.42",
            "driver_version": "570.133.07",
            "power_min_w": 5.0,
            "power_default_w": 115.0,
            "power_max_w": 140.0,
            "power_limit_w": 115.0,
            "gpu_clock_max_mhz": 2460,
            "mem_clock_max_mhz": 14001,
            "gpu_offset_mhz": 0,
            "mem_offset_mhz": 0,
            "locked_gpu_min_mhz": None,
            "locked_gpu_max_mhz": None,
            "locked_mem_min_mhz": None,
            "locked_mem_max_mhz": None,
            "persistence_mode": True,
        }
        self._cpu_oc: Dict[str, Any] = {
            "hwp_dynamic_boost": True,
            "min_perf_pct": 15,
            "max_perf_pct": 100,
            "p_min_mhz": 800,
            "p_max_mhz": 5400,
            "e_min_mhz": 800,
            "e_max_mhz": 4700,
            "p_core_max_ratio": 54,
            "p_core_all_ratio": 50,
            "e_core_max_ratio": 47,
            "e_core_all_ratio": 45,
            "voltage_offsets_mv": {
                "p_core": 0,
                "igpu": 0,
                "ring_cache": 0,
                "system_agent": 0,
                "e_core": 0,
            },
            "turbo_ratios": [54, 54, 53, 52, 51, 50, 50, 49],
            "msr_status": {
                "lockdown_mode": "none",
                "msr_device_present": True,
                "msr_writable": True,
                "oc_locked": False,
                "can_write": True,
                "reason": "Simulated unlocked MSR / FIVR OC Mailbox (0x150)",
            },
            "uncore_oc": {
                "ring_min_ratio": 8,
                "ring_max_ratio": 44,
                "ring_mv": 0,
                "sa_mv": 0,
                "igpu_mv": 0,
            },
        }
        self._igpu_oc: Dict[str, Any] = {
            "available": True,
            "vendor": "intel",
            "driver": "i915/xe",
            "cur_mhz": 400,
            "min_mhz": 300,
            "max_mhz": 2000,
            "boost_mhz": 2000,
            "hw_min_mhz": 300,
            "hw_max_mhz": 2000,
        }
        self._bench_stress: Dict[str, Any] = {
            "running": False,
            "target": "cpu",
            "mode": "benchmark",
            "phase": "idle",
            "elapsed_sec": 0.0,
            "duration_sec": 30,
            "progress_pct": 0.0,
            "live": {
                "score_rate": 0.0,
                "unit": "GFLOP/s",
                "clock_mhz": 0,
                "temp_c": 0.0,
                "power_w": 0.0,
                "checksum_ok": True,
                "errors": 0,
            },
            "result": None,
            "logs": ["[BENCH/STRESS] Ready. Select CPU or GPU Benchmark / Continuous Stress."],
        }
        self._oc_scan: Dict[str, Any] = {
            "running": False,
            "target": "gpu",
            "mode": "core",
            "phase": "idle",
            "progress_pct": 0.0,
            "current_step": None,
            "best_stable": None,
            "verified_result": None,
            "max_temp_c": 85,
            "history": [],
            "logs": [
                "[AUTO-SCAN] Ready. Select GPU (CUDA FP32 FMA self-verifying kernel) or CPU (24-core numerical benchmark) and press START."
            ],
            "error": None,
        }
        self._temp_limits: Dict[str, Any] = {
            "cpu_tjmax_c": 105,
            "cpu_max_temp_c": 92,
            "cpu_tcc_offset": 13,
            "cpu_tcc_available": True,
            "cpu_tcc_path": "/sys/devices/pci0000:00/0000:00:04.0/tcc_offset_degree_celsius",
            "gpu_max_temp_c": 83,
            "gpu_temp_guard_enabled": True,
            "gpu_vbios_gps_c": 87,
            "gpu_vbios_max_c": 89,
            "gpu_vbios_slowdown_c": 99,
            "gpu_vbios_shutdown_c": 102,
            "gpu_guard_active": False,
        }
        factory_vf = [
            [700, 1185], [725, 1335], [750, 1485], [775, 1635],
            [800, 1785], [825, 1935], [850, 2085], [875, 2220],
            [900, 2340], [925, 2445], [950, 2535], [975, 2610],
            [1000, 2670], [1050, 2730],
        ]
        self._vf_curve: Dict[str, Any] = {
            "factory_points": copy.deepcopy(factory_vf),
            "points": copy.deepcopy(factory_vf),
            "offset_mhz": 0,
            "flatten_enabled": False,
            "flatten_mv": None,
            "flatten_mhz": None,
        }
        self._driver_job: Dict[str, Any] = {
            "running": False,
            "job": None,
            "label": "Idle",
            "status": "idle",
            "exit_code": None,
            "requires_reboot": False,
            "progress_pct": 0,
            "logs": [
                "[HELION DRIVERS] Automated Driver & Kernel Stack Manager ready. Select an action above."
            ],
        }
        self._settings: Dict[str, Any] = {
            "theme": "obsidian-solar",
            "skin": "aerospace",
            "language": "en",
            "poll_interval_ms": 1000,
            "temp_unit": "C",
            "animation_mode": "smooth",
            "startup_view": "cockpit",
            "gpu_sleep_guard": True,
            "toast_notifications": True,
            "auto_restore_profile": True,
            "minimize_to_tray": True,
            "start_minimized": False,
            "auto_check_updates": True,
        }
        self._oc_saved_profiles: Dict[str, Dict[str, Any]] = {}
        self._startup_oc_profile: Optional[str] = None
        self._core_targets: List[int] = [
            5400 if cid in (1, 5) else (5300 if cid < 8 else 4700)
            for cid in range(24)
        ]
        self._game_boost = False
        self._audio_state: Dict[str, Any] = {
            "available": True,
            "volume_pct": 68,
            "muted": False,
            "mic_muted": False,
            "default_sink": "alsa_output.pci-0000_00_1f.3.analog-stereo",
            "sinks": [
                {"id": "46", "name": "alsa_output.pci-0000_00_1f.3.analog-stereo", "active": True},
                {"id": "51", "name": "alsa_output.pci-0000_02_00.1.hdmi-stereo", "active": False},
            ],
        }
        self._display_state: Dict[str, Any] = {
            "brightness_pct": 78,
            "displays": [
                {"connector": "eDP-1", "name": "Built-in Predator 16\" 2560x1600", "current_hz": 240.0, "available_hz": [240.0, 60.0]}
            ],
        }

        self._gpu_pm = "auto"
        self._cores_online: List[bool] = [True] * 24
        self._core_bounds: List[List[int]] = [
            [800, 5400 if cid in (1, 5) else (5300 if cid < 8 else 4700)]
            for cid in range(24)
        ]

        self._rgb: Dict[str, Any] = {
            "active_backend": "enek5130_hid",
            "mode": "wave",
            "brightness": 85,
            "speed": 5,
            "direction": "right",
            "zones": ["#FF5A1F", "#FFB800", "#00E5FF", "#FF5A1F"],
            "reactive_source": "none",
            "targets": [
                {"id": "0x21", "name": "4-Zone Keyboard", "zones": 4, "modes_mask": "0x7fb"},
                {"id": "0x65", "name": "Lid Crest Logo", "zones": 1, "modes_mask": "0x3b"},
                {"id": "0x83", "name": "Chassis Accent LED", "zones": 1, "modes_mask": "0x3b"},
            ],
            "hid_devices": [
                {
                    "path": "/dev/hidraw3",
                    "name": "ENEK5130",
                    "vid": "0CF2",
                    "pid": "5130",
                    "accessible": True,
                },
                {
                    "path": "/dev/hidraw2",
                    "name": "Acer Gaming HID",
                    "vid": "1025",
                    "pid": "174B",
                    "accessible": True,
                },
            ],
        }

        self._profiles: Dict[str, Dict[str, Any]] = {
            "Stealth Silence": {
                "thermal_profile": "quiet",
                "fan_mode": "auto",
                "rapl": {"pl1_w": 35.0, "pl2_w": 75.0, "tau_s": 14.0},
                "cpu_policy": {
                    "governor": "powersave",
                    "epp": "power",
                    "p_max_mhz": 3800,
                    "e_max_mhz": 3200,
                },
                "rgb": {
                    "mode": "static",
                    "brightness": 35,
                    "speed": 3,
                    "direction": "right",
                    "zones": ["#00E5FF", "#0088AA", "#0088AA", "#00E5FF"],
                    "reactive_source": "none",
                },
            },
            "Balanced Daily": {
                "thermal_profile": "balanced",
                "fan_mode": "auto",
                "rapl": {"pl1_w": 65.0, "pl2_w": 157.0, "tau_s": 28.0},
                "cpu_policy": {
                    "governor": "powersave",
                    "epp": "balance_performance",
                    "p_max_mhz": 5400,
                    "e_max_mhz": 4600,
                },
                "rgb": {
                    "mode": "wave",
                    "brightness": 85,
                    "speed": 5,
                    "direction": "right",
                    "zones": ["#FF5A1F", "#FFB800", "#00E5FF", "#FF5A1F"],
                    "reactive_source": "none",
                },
            },
            "Creator Studio": {
                "thermal_profile": "performance",
                "fan_mode": "curve",
                "rapl": {"pl1_w": 95.0, "pl2_w": 165.0, "tau_s": 36.0},
                "cpu_policy": {
                    "governor": "performance",
                    "epp": "balance_performance",
                    "p_max_mhz": 5400,
                    "e_max_mhz": 4600,
                },
                "rgb": {
                    "mode": "breathing",
                    "brightness": 75,
                    "speed": 4,
                    "direction": "right",
                    "zones": ["#FFB800", "#FF7A1A", "#FFB800", "#00E5FF"],
                    "reactive_source": "none",
                },
            },
            "Apex Overclock": {
                "thermal_profile": "turbo",
                "fan_mode": "turbo",
                "rapl": {"pl1_w": 120.0, "pl2_w": 190.0, "tau_s": 56.0},
                "cpu_policy": {
                    "governor": "performance",
                    "epp": "performance",
                    "p_max_mhz": 5400,
                    "e_max_mhz": 4600,
                },
                "rgb": {
                    "mode": "thermal",
                    "brightness": 100,
                    "speed": 7,
                    "direction": "right",
                    "zones": ["#FF3B1F", "#FF5A1F", "#FFB800", "#FF3B1F"],
                    "reactive_source": "cpu_temp",
                },
            },
        }

    def _profile_load_bias(self) -> tuple[float, float, float]:
        """Return (temp_offset, power_scale, fan_floor_pct) based on active profile."""
        return {
            "quiet": (-6.0, 0.62, 24.0),
            "balanced": (0.0, 1.0, 38.0),
            "performance": (7.5, 1.38, 56.0),
            "turbo": (12.0, 1.65, 84.0),
            "custom": (3.0, 1.15, 45.0),
        }.get(self._profile, (0.0, 1.0, 38.0))

    @staticmethod
    def _eval_curve(points: List[List[int]], temp_c: float) -> float:
        if not points:
            return 40.0
        pts = sorted(points, key=lambda p: p[0])
        if temp_c <= pts[0][0]:
            return float(pts[0][1])
        if temp_c >= pts[-1][0]:
            return float(pts[-1][1])
        for i in range(len(pts) - 1):
            x0, y0 = pts[i]
            x1, y1 = pts[i + 1]
            if x0 <= temp_c <= x1:
                if x1 == x0:
                    return float(y1)
                ratio = (temp_c - x0) / (x1 - x0)
                return float(y0 + ratio * (y1 - y0))
        return float(pts[-1][1])

    def get_telemetry(self) -> Dict[str, Any]:
        with self._lock:
            now = time.time()
            t = now - self._start_time
            temp_off, pwr_scale, fan_floor = self._profile_load_bias()

            wave_a = math.sin(t * 0.42) * 3.8 + math.sin(t * 1.17) * 1.6
            wave_b = math.cos(t * 0.31) * 4.2 + math.sin(t * 0.89) * 1.9

            pkg_temp = max(34.0, min(94.0, 56.5 + temp_off + wave_a))
            gpu_active = self._gpu_pm == "on" or self._profile in ("performance", "turbo")
            gpu_temp = (
                max(38.0, min(86.0, 52.0 + temp_off * 0.85 + wave_b))
                if gpu_active
                else 41.2 + math.sin(t * 0.25) * 1.1
            )

            pkg_w = max(12.0, min(self._rapl["pl2_w"], (38.5 + wave_a * 3.1) * pwr_scale))
            core_w = round(pkg_w * 0.64, 1)
            uncore_w = round(pkg_w * 0.14, 1)
            psys_w = round(pkg_w * 1.42 + (46.0 if gpu_active else 8.0), 1)

            # Build 24 authentic Arrow Lake-HX cores (8 P-Cores + 16 E-Cores)
            cores: List[Dict[str, Any]] = []
            usage_sum = 0.0
            freq_sum = 0.0
            online_count = 0
            turbo_mult = 1.0 if self._toggles["turbo_boost"] else 0.68

            for cid in range(24):
                is_p = cid < 8
                online = self._cores_online[cid]
                hw_max_mhz = 5400 if cid in (1, 5) else (5300 if is_p else 4700)
                hw_min_mhz = 800
                min_mhz, max_mhz = self._core_bounds[cid]
                phase = cid * 0.63
                if online:
                    base_load = (38.0 if is_p else 21.0) * pwr_scale
                    load = max(
                        2.0,
                        min(
                            99.0,
                            base_load
                            + math.sin(t * 0.9 + phase) * 18.0
                            + math.cos(t * 1.7 + phase * 1.4) * 9.0,
                        ),
                    )
                    freq = int(
                        min_mhz
                        + (max_mhz * turbo_mult - min_mhz)
                        * (0.38 + 0.58 * (load / 100.0))
                    )
                    freq = max(min_mhz, min(max_mhz, freq))
                    ctemp = round(
                        pkg_temp + (2.5 if is_p else -3.0) + math.sin(t * 0.6 + phase) * 2.1,
                        1,
                    )
                    usage_sum += load
                    freq_sum += freq
                    online_count += 1
                else:
                    load = 0.0
                    freq = 0
                    ctemp = round(pkg_temp - 9.0, 1)

                cores.append(
                    {
                        "id": cid,
                        "kind": "P" if is_p else "E",
                        "favored": cid in (1, 5),
                        "online": online,
                        "freq_mhz": freq,
                        "max_mhz": max_mhz,
                        "min_mhz": min_mhz,
                        "target_max_mhz": self._core_targets[cid],
                        "hw_max_mhz": hw_max_mhz,
                        "hw_min_mhz": hw_min_mhz,
                        "usage_percent": round(load, 1),
                        "temp_c": ctemp,
                    }
                )

            avg_usage = round(usage_sum / max(1, online_count), 1)
            avg_freq = round(freq_sum / max(1, online_count), 0)

            # Fan behavior
            if self._fan_mode == "turbo":
                cpu_pwm = 100
                gpu_pwm = 100
            elif self._fan_mode == "manual":
                cpu_pwm = int(self._manual_cpu_pwm)
                gpu_pwm = int(self._manual_gpu_pwm)
            elif self._fan_mode == "curve":
                cpu_pwm = int(round(self._eval_curve(self._curves["cpu"], pkg_temp)))
                gpu_pwm = int(round(self._eval_curve(self._curves["gpu"], gpu_temp)))
            else:
                cpu_pwm = int(max(fan_floor, min(100.0, (pkg_temp - 28.0) * 1.45)))
                gpu_pwm = int(max(fan_floor - 2.0, min(100.0, (gpu_temp - 28.0) * 1.42)))

            cpu_rpm = int(cpu_pwm * 56.5 + math.sin(t * 2.1) * 38) if cpu_pwm > 0 else 0
            gpu_rpm = int(gpu_pwm * 58.0 + math.cos(t * 1.9) * 42) if gpu_pwm > 0 else 0

            # Compute reactive RGB preview if active
            rgb_copy = copy.deepcopy(self._rgb)
            if rgb_copy["mode"] == "thermal":
                src = gpu_temp if rgb_copy.get("reactive_source") == "gpu_temp" else pkg_temp
                c = self._temp_to_hex(src)
                rgb_copy["zones"] = [c, c, c, c]
            elif rgb_copy["mode"] == "load":
                c = self._load_to_hex(avg_usage)
                rgb_copy["zones"] = [c, c, c, c]

            return {
                "timestamp": round(now, 2),
                "system": {
                    "product_name": "Predator PHN16-73",
                    "board_name": "Macan_ARX",
                    "bios_version": "V1.28",
                    "kernel": platform.release() or "7.2.11-300.fc45.x86_64",
                    "os_name": "Fedora Linux 45 (Workstation Edition)",
                    "uptime_sec": int(14820 + t),
                },
                "driver": {
                    "backend": "simulated",
                    "version": "1.0.0-phn16-73-sim",
                    "privileged": False,
                    "module_loaded": False,
                    "secure_boot": "enabled",
                    "features": {
                        "fan_control": True,
                        "thermal_profile": True,
                        "rgb_wmi": True,
                        "rgb_hid": True,
                        "battery_limiter": True,
                        "rapl_control": True,
                        "cpu_freq_control": True,
                    },
                },
                "cpu": {
                    "model": "Intel(R) Core(TM) Ultra 9 275HX",
                    "vendor": "intel",
                    "usage_percent": avg_usage,
                    "package_temp_c": round(pkg_temp, 1),
                    "avg_freq_mhz": avg_freq,
                    "max_freq_mhz": float(self._cpu_policy["p_max_mhz"]),
                    "min_freq_mhz": 800.0,
                    "governor": self._cpu_policy["governor"],
                    "epp": self._cpu_policy["epp"],
                    "turbo_enabled": bool(self._toggles["turbo_boost"]),
                    "rapl": {
                        "package_w": round(pkg_w, 1),
                        "core_w": core_w,
                        "uncore_w": uncore_w,
                        "psys_w": psys_w,
                        "pl1_w": self._rapl["pl1_w"],
                        "pl2_w": self._rapl["pl2_w"],
                        "tau_s": self._rapl["tau_s"],
                    },
                    "cores": cores,
                },
                "gpu": {
                    "igpu": {
                        "name": "Intel Arrow Lake-S Graphics",
                        "driver": "xe",
                        "pci": "00:02.0",
                        "status": "active",
                    },
                    "dgpu": {
                        "name": "NVIDIA GeForce RTX 5070 Ti Mobile",
                        "driver": "nvidia",
                        "pci": "02:00.0",
                        "runtime_status": "active" if gpu_active else "suspended",
                        "temp_c": round(gpu_temp, 1) if gpu_active else None,
                        "power_w": round(48.0 * pwr_scale + wave_b * 2.2, 1)
                        if gpu_active
                        else None,
                        "power_limit_w": 140.0,
                        "usage_percent": round(
                            max(4.0, min(98.0, 34.0 * pwr_scale + wave_b * 3.1)), 1
                        )
                        if gpu_active
                        else None,
                        "vram_used_mb": 3420 if gpu_active else 0,
                        "vram_total_mb": 12288,
                        "clock_mhz": int(1920 + wave_b * 45) if gpu_active else None,
                    },
                },
                "fans": {
                    "mode": self._fan_mode,
                    "cpu_rpm": cpu_rpm,
                    "gpu_rpm": gpu_rpm,
                    "cpu_pwm_pct": cpu_pwm,
                    "gpu_pwm_pct": gpu_pwm,
                    "telemetry_available": True,
                    "hysteresis_c": self._hysteresis_c,
                    "curves": copy.deepcopy(self._curves),
                },
                "thermals": {
                    "zones": [
                        {"name": "TCPU", "temp_c": round(pkg_temp - 1.2, 1)},
                        {"name": "TCPU_PCI", "temp_c": round(pkg_temp - 4.8, 1)},
                        {"name": "x86_pkg_temp", "temp_c": round(pkg_temp, 1)},
                        {"name": "SEN2", "temp_c": round(41.5 + wave_b * 0.4, 1)},
                        {"name": "SEN3", "temp_c": round(39.8 + wave_a * 0.35, 1)},
                        {"name": "SEN4", "temp_c": round(44.2 + wave_b * 0.5, 1)},
                        {"name": "SEN5", "temp_c": round(38.1 + wave_a * 0.25, 1)},
                        {"name": "acpitz", "temp_c": round(42.0 + wave_a * 0.3, 1)},
                    ],
                    "dimms": [
                        {"name": "DDR5 DIMM A (spd5118)", "temp_c": round(37.5 + wave_a * 0.25, 1)},
                        {"name": "DDR5 DIMM B (spd5118)", "temp_c": round(38.2 + wave_b * 0.25, 1)},
                    ],
                    "nvme": [
                        {"name": "NVMe 0 (System Gen4)", "temp_c": round(40.4 + wave_a * 0.2, 1)},
                        {"name": "NVMe 1 (Vault Gen4)", "temp_c": round(36.8 + wave_b * 0.2, 1)},
                    ],
                    "wifi_temp_c": round(35.2 + wave_a * 0.18, 1),
                },
                "memory": {
                    "total_gb": 32.0,
                    "used_gb": round(11.4 + math.sin(t * 0.15) * 0.3, 1),
                    "percent": round((11.4 / 32.0) * 100.0, 1),
                    "swap_used_gb": 0.0,
                },
                "power": {
                    "ac_online": True,
                    "battery_percent": 80 if self._toggles["battery_limiter"] else 96,
                    "battery_status": "Not charging"
                    if self._toggles["battery_limiter"]
                    else "Charging",
                    "state_label": "AC Bypass" if self._toggles["battery_limiter"] else "Charging",
                    "battery_power_w": 0.0 if self._toggles["battery_limiter"] else 28.4,
                    "signed_power_w": 0.0 if self._toggles["battery_limiter"] else 28.4,
                    "psys_w": psys_w,
                    "battery_voltage_v": 15.84,
                    "battery_health_pct": 99.1,
                    "battery_cycles": 14,
                    "battery_limiter": bool(self._toggles["battery_limiter"]),
                    "usb_charging": bool(self._toggles["usb_charging"]),
                    "usbc_ports": [
                        {"name": "USBC000:001 (TB4)", "online": True, "voltage_v": 20.0},
                        {"name": "USBC000:002 (USB4)", "online": False, "voltage_v": 0.0},
                    ],
                },
                "toggles": copy.deepcopy(self._toggles),
                "rgb": rgb_copy,
                "overclock": self._build_overclock_block(gpu_active, gpu_temp, pwr_scale, wave_b),
            }

    def _build_overclock_block(
        self, gpu_active: bool, gpu_temp: float, pwr_scale: float, wave_b: float
    ) -> Dict[str, Any]:
        g = self._gpu_oc
        base_clk = 1920 + int(wave_b * 42) + int(g["gpu_offset_mhz"])
        if g["locked_gpu_min_mhz"] and g["locked_gpu_max_mhz"]:
            base_clk = max(g["locked_gpu_min_mhz"], min(g["locked_gpu_max_mhz"], base_clk))
        mem_clk = 12000 + int(g["mem_offset_mhz"])
        if g["locked_mem_min_mhz"] and g["locked_mem_max_mhz"]:
            mem_clk = max(g["locked_mem_min_mhz"], min(g["locked_mem_max_mhz"], mem_clk))
        pwr_w = round(min(g["power_limit_w"], 58.0 * pwr_scale + wave_b * 4.0), 1)
        throttles: List[str] = []
        if not gpu_active:
            throttles.append("idle")
        if pwr_w >= g["power_limit_w"] - 3.0:
            throttles.append("sw_power_cap")
        if gpu_temp >= 83.0:
            throttles.append("sw_thermal")
        sleeping = not gpu_active or bool(g.get("sleeping", False))
        return {
            "active_preset": self._oc_preset,
            "presets": ["stock", "daily_uv_boost", "gaming_oc", "apex_bench"],
            "gpu": {
                **copy.deepcopy(g),
                "sleeping": sleeping,
                "runtime_status": "suspended" if sleeping else "active",
                "temp_c": None if sleeping else round(gpu_temp, 1),
                "power_w": 0.0 if sleeping else pwr_w,
                "gpu_clock_mhz": None if sleeping else max(210, base_clk),
                "mem_clock_mhz": None if sleeping else max(405, mem_clk),
                "pstate": "D3COLD" if sleeping else "P0",
                "pcie_gen": 4,
                "pcie_width": 8,
                "vram_used_mb": 0 if sleeping else 3420,
                "vram_total_mb": 12288,
                "usage_percent": 0.0 if sleeping else round(max(4.0, min(99.0, 42.0 * pwr_scale + wave_b * 4.0)), 1),
                "throttle_reasons": [] if sleeping else throttles,
                "throttle_bitmask": "0x0",
                "vf_curve": copy.deepcopy(self._vf_curve),
                "gpu_wake_processes": [] if sleeping else [{"pid": 3420, "name": "vulkan-bench"}],
            },
            "igpu_oc": copy.deepcopy(self._igpu_oc),
            "temp_limits": copy.deepcopy(self._temp_limits),
            "cpu": {
                "pl1_w": self._rapl["pl1_w"],
                "pl2_w": self._rapl["pl2_w"],
                "pl4_w": self._rapl["pl4_w"],
                "tau_s": self._rapl["tau_s"],
                "mmio_pl1_w": self._rapl["pl1_w"],
                "uncore_oc": copy.deepcopy(self._cpu_oc["uncore_oc"]),
                "mmio_pl2_w": self._rapl["pl2_w"],
                "hwp_dynamic_boost": self._cpu_oc["hwp_dynamic_boost"],
                "min_perf_pct": self._cpu_oc["min_perf_pct"],
                "max_perf_pct": self._cpu_oc["max_perf_pct"],
                "p_min_mhz": self._cpu_oc["p_min_mhz"],
                "p_max_mhz": self._cpu_policy["p_max_mhz"],
                "e_min_mhz": self._cpu_oc["e_min_mhz"],
                "e_max_mhz": self._cpu_policy["e_max_mhz"],
                "p_core_max_ratio": self._cpu_oc["p_core_max_ratio"],
                "p_core_all_ratio": self._cpu_oc["p_core_all_ratio"],
                "e_core_max_ratio": self._cpu_oc["e_core_max_ratio"],
                "e_core_all_ratio": self._cpu_oc["e_core_all_ratio"],
                "turbo_boost": bool(self._toggles["turbo_boost"]),
                "msr_status": copy.deepcopy(self._cpu_oc["msr_status"]),
                "voltage_offsets_mv": copy.deepcopy(self._cpu_oc["voltage_offsets_mv"]),
                "turbo_ratios": list(self._cpu_oc["turbo_ratios"]),
            },
            "scan": copy.deepcopy(self._oc_scan),
        }

    @staticmethod
    def _temp_to_hex(temp_c: float) -> str:
        t = max(0.0, min(1.0, (temp_c - 35.0) / 55.0))
        if t < 0.5:
            k = t * 2.0
            r = int(0 + k * 255)
            g = int(229 + k * (184 - 229))
            b = int(255 + k * (0 - 255))
        else:
            k = (t - 0.5) * 2.0
            r = 255
            g = int(184 + k * (42 - 184))
            b = int(0 + k * 42)
        return f"#{r:02X}{g:02X}{b:02X}"

    @staticmethod
    def _load_to_hex(load_pct: float) -> str:
        k = max(0.0, min(1.0, load_pct / 100.0))
        r = int(16 + k * 239)
        g = int(232 - k * 142)
        b = int(138 - k * 107)
        return f"#{r:02X}{g:02X}{b:02X}"

    def get_capabilities(self) -> Dict[str, Any]:
        return {
            "mode": "simulated",
            "product_name": "Predator PHN16-73",
            "board_name": "Macan_ARX",
            "driver_backend": "simulated",
            "privileged": False,
            "secure_boot": "enabled",
            "actions": [
                "set_thermal_profile",
                "set_fan_mode",
                "set_fan_curve",
                "set_toggle",
                "set_rgb",
                "set_cpu_policy",
                "set_core_online",
                "set_rapl",
                "set_gpu_pm",
                "save_profile",
                "load_profile",
                "delete_profile",
                "get_hardware_lab",
                "wmi_raw_query",
                "export_snapshot",
                "set_gpu_oc",
                "reset_gpu_oc",
                "set_cpu_oc",
                "set_cpu_voltage",
                "set_oc_preset",
                "reset_all_oc",
                "msr_raw_rw",
                "wake_gpu",
                "set_cpu_ratios",
                "start_oc_scan",
                "abort_oc_scan",
                "get_oc_scan_status",
                "apply_oc_scan_result",
                "set_temp_limits",
                "set_gpu_vf_curve",
                "reset_gpu_vf_curve",
                "get_driver_status",
                "start_driver_job",
                "get_driver_job_status",
                "cancel_driver_job",
                "get_settings",
                "set_settings",
                "set_core_clock",
                "reset_core_clocks",
                "get_system_hub",
                "process_action",
                "set_audio",
                "set_display",
                "set_game_boost",
                "apply_community_preset",
                "check_app_update",
                "list_oc_profiles",
                "save_oc_profile",
                "load_oc_profile",
                "delete_oc_profile",
                "set_startup_oc_profile",
                "get_tray_status",
                "enable_gnome_tray",
                "get_bug_report_preview",
                "submit_bug_report",
            ],
        }

    def get_state(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "thermal_profile": self._profile,
                "fan_mode": self._fan_mode,
                "manual_cpu_pwm": self._manual_cpu_pwm,
                "manual_gpu_pwm": self._manual_gpu_pwm,
                "hysteresis_c": self._hysteresis_c,
                "curves": copy.deepcopy(self._curves),
                "toggles": copy.deepcopy(self._toggles),
                "cpu_policy": copy.deepcopy(self._cpu_policy),
                "rapl": copy.deepcopy(self._rapl),
                "gpu_pm": self._gpu_pm,
                "rgb": copy.deepcopy(self._rgb),
                "profiles": copy.deepcopy(self._profiles),
                "overclock": self._build_overclock_block(True, 54.0, 1.0, 0.0),
                "settings": copy.deepcopy(self._settings),
            }

    def _get_hardware_lab(self) -> Dict[str, Any]:
        return {
            "driver": {
                "backend": "simulated",
                "module_loaded": False,
                "secure_boot": "enabled",
                "privileged": False,
                "sysfs_path": "/sys/devices/platform/helion-ec/",
            },
            "wmi_guids": [
                {
                    "guid": "7A4DDFE7-5B5D-40B4-8595-4408E0CC7F56",
                    "name": "Acer WMID Gaming v4 (PredatorSense Core)",
                    "category": "gaming",
                    "highlight": True,
                    "driver": "acer-wmi / helion_ec",
                },
                {
                    "guid": "79772EC5-04B1-4BFD-843C-61E7F77B6CC9",
                    "name": "Acer WMI Battery Health & Limiter Control",
                    "category": "power",
                    "highlight": True,
                    "driver": "helion_ec",
                },
                {
                    "guid": "676AA15E-6A47-4D9F-A2CC-1E6D18D14026",
                    "name": "Acer WMI Event & Hotkey Dispatcher",
                    "category": "input",
                    "highlight": False,
                    "driver": "acer-wmi",
                },
                {
                    "guid": "6AF4F258-B401-42FD-BE91-3D4AC2D7C0D3",
                    "name": "Acer WMID Legacy System Control",
                    "category": "system",
                    "highlight": False,
                    "driver": "acer-wmi",
                },
                {
                    "guid": "95764E09-FB56-4E83-B31A-37761F60994A",
                    "name": "Acer Gaming Thermal / Sensor Telemetry Block",
                    "category": "thermal",
                    "highlight": False,
                    "driver": "acer-wmi",
                },
                {
                    "guid": "05901221-D566-11D1-B2F0-00A0C9062910",
                    "name": "ACPI WMI MOF Binary Descriptor (BMOF)",
                    "category": "acpi",
                    "highlight": False,
                    "driver": "wmi-bmof",
                },
            ],
            "hidraw_devices": [
                {
                    "path": "/dev/hidraw3",
                    "name": "ENEK5130:00 0CF2:5130",
                    "vid": "0CF2",
                    "pid": "5130",
                    "bus": "I2C-HID",
                    "role": "4-Zone RGB Keyboard & Lighting MCU",
                    "accessible": False,
                },
                {
                    "path": "/dev/hidraw4",
                    "name": "Acer Predator HID 1025:174B",
                    "vid": "1025",
                    "pid": "174B",
                    "bus": "I2C-HID",
                    "role": "Predator / Turbo Mode Hotkey & Matrix",
                    "accessible": False,
                },
                {
                    "path": "/dev/hidraw0",
                    "name": "ELAN0521:00 04F3:326E Touchpad",
                    "vid": "04F3",
                    "pid": "326E",
                    "bus": "I2C-HID",
                    "role": "Precision Touchpad",
                    "accessible": True,
                },
            ],
            "pcie_devices": [
                {
                    "slot": "00:02.0",
                    "device": "Intel Arrow Lake-S Integrated Graphics",
                    "driver": "xe",
                    "runtime_pm": "active",
                },
                {
                    "slot": "02:00.0",
                    "device": "NVIDIA GeForce RTX 5070 Ti Mobile (GB205M)",
                    "driver": "nvidia",
                    "runtime_pm": "active" if self._gpu_pm == "on" else "auto",
                },
                {
                    "slot": "00:14.3",
                    "device": "Intel Wi-Fi 6E / 7 Wireless Network Controller",
                    "driver": "iwlwifi",
                    "runtime_pm": "active",
                },
                {
                    "slot": "04:00.0",
                    "device": "PCIe Gen4 x4 NVMe SSD (Primary)",
                    "driver": "nvme",
                    "runtime_pm": "active",
                },
                {
                    "slot": "05:00.0",
                    "device": "PCIe Gen4 x4 NVMe SSD (Secondary)",
                    "driver": "nvme",
                    "runtime_pm": "active",
                },
            ],
            "cooling_devices": [
                {"id": "cooling_device0", "type": "Processor (P-Core 0)", "cur_state": 0, "max_state": 10},
                {"id": "cooling_device1", "type": "intel_powerclamp", "cur_state": 0, "max_state": 50},
                {"id": "cooling_device2", "type": "TCC Offset", "cur_state": 3, "max_state": 63},
                {"id": "cooling_device3", "type": "AeroBlade CPU Fan", "cur_state": 4, "max_state": 10},
                {"id": "cooling_device4", "type": "AeroBlade GPU Fan", "cur_state": 4, "max_state": 10},
            ],
            "rapl_domains": [
                {"name": "intel-rapl:0 (package-0)", "pl1_w": self._rapl["pl1_w"], "pl2_w": self._rapl["pl2_w"]},
                {"name": "intel-rapl:0:0 (core)", "pl1_w": None, "pl2_w": None},
                {"name": "intel-rapl:0:1 (uncore)", "pl1_w": None, "pl2_w": None},
                {"name": "intel-rapl:1 (psys)", "pl1_w": 230.0, "pl2_w": 260.0},
            ],
        }

    def dispatch_action(self, action: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        params = params or {}
        with self._lock:
            if action == "set_thermal_profile":
                prof = str(params.get("profile", "balanced")).lower()
                if prof not in ("quiet", "balanced", "performance", "turbo", "custom"):
                    return {"ok": False, "result": None, "error": f"Unknown thermal profile: {prof}"}
                self._profile = prof
                self._toggles["thermal_profile"] = prof
                if prof == "turbo":
                    self._fan_mode = "turbo"
                elif prof in ("quiet", "balanced", "performance") and self._fan_mode == "turbo":
                    self._fan_mode = "auto"
                return {"ok": True, "result": {"profile": prof}, "error": None}

            if action == "set_fan_mode":
                mode = str(params.get("mode", "auto")).lower()
                if mode not in ("auto", "turbo", "manual", "curve"):
                    return {"ok": False, "result": None, "error": f"Invalid fan mode: {mode}"}
                self._fan_mode = mode
                if "cpu_pwm" in params and params["cpu_pwm"] is not None:
                    self._manual_cpu_pwm = max(0, min(100, int(params["cpu_pwm"])))
                if "gpu_pwm" in params and params["gpu_pwm"] is not None:
                    self._manual_gpu_pwm = max(0, min(100, int(params["gpu_pwm"])))
                return {
                    "ok": True,
                    "result": {
                        "mode": self._fan_mode,
                        "cpu_pwm": self._manual_cpu_pwm,
                        "gpu_pwm": self._manual_gpu_pwm,
                    },
                    "error": None,
                }

            if action == "set_fan_curve":
                target = str(params.get("target", "cpu")).lower()
                points = params.get("points")
                if target not in ("cpu", "gpu") or not isinstance(points, list) or len(points) < 2:
                    return {"ok": False, "result": None, "error": "Invalid fan curve parameters"}
                clean_pts = sorted(
                    [[max(30, min(105, int(p[0]))), max(0, min(100, int(p[1])))] for p in points],
                    key=lambda p: p[0],
                )
                self._curves[target] = clean_pts
                if "hysteresis_c" in params:
                    self._hysteresis_c = max(1, min(10, int(params["hysteresis_c"])))
                self._fan_mode = "curve"
                return {
                    "ok": True,
                    "result": {"target": target, "points": clean_pts, "hysteresis_c": self._hysteresis_c},
                    "error": None,
                }

            if action == "set_toggle":
                key = str(params.get("key", ""))
                val = bool(params.get("value", False))
                if key not in (
                    "battery_limiter",
                    "battery_calibration",
                    "usb_charging",
                    "lcd_override",
                    "boot_sound",
                    "turbo_boost",
                ):
                    return {"ok": False, "result": None, "error": f"Unknown toggle key: {key}"}
                self._toggles[key] = val
                return {"ok": True, "result": {key: val}, "error": None}

            if action == "set_rgb":
                for field in ("mode", "brightness", "speed", "direction", "zones", "reactive_source"):
                    if field in params and params[field] is not None:
                        self._rgb[field] = params[field]
                self._rgb["brightness"] = max(0, min(100, int(self._rgb["brightness"])))
                self._rgb["speed"] = max(1, min(9, int(self._rgb["speed"])))
                return {"ok": True, "result": copy.deepcopy(self._rgb), "error": None}

            if action == "set_cpu_policy":
                if "governor" in params and params["governor"] in ("powersave", "performance"):
                    self._cpu_policy["governor"] = params["governor"]
                if "epp" in params and params["epp"] in (
                    "power",
                    "balance_power",
                    "balance_performance",
                    "performance",
                ):
                    self._cpu_policy["epp"] = params["epp"]
                if "p_max_mhz" in params:
                    self._cpu_policy["p_max_mhz"] = max(1200, min(5400, int(params["p_max_mhz"])))
                if "e_max_mhz" in params:
                    self._cpu_policy["e_max_mhz"] = max(1200, min(4600, int(params["e_max_mhz"])))
                return {"ok": True, "result": copy.deepcopy(self._cpu_policy), "error": None}

            if action == "set_core_online":
                cid = int(params.get("core_id", -1))
                online = bool(params.get("online", True))
                if cid == 0:
                    return {"ok": False, "result": None, "error": "CPU 0 (bootstrap P-Core) cannot be parked"}
                if not (0 <= cid < 24):
                    return {"ok": False, "result": None, "error": f"Invalid core_id: {cid}"}
                self._cores_online[cid] = online
                return {"ok": True, "result": {"core_id": cid, "online": online}, "error": None}

            if action == "set_rapl":
                if "pl1_w" in params:
                    self._rapl["pl1_w"] = float(max(15.0, min(125.0, float(params["pl1_w"]))))
                if "pl2_w" in params:
                    self._rapl["pl2_w"] = float(max(25.0, min(190.0, float(params["pl2_w"]))))
                if self._rapl["pl2_w"] < self._rapl["pl1_w"]:
                    self._rapl["pl2_w"] = self._rapl["pl1_w"]
                if "tau_s" in params:
                    self._rapl["tau_s"] = float(max(1.0, min(56.0, float(params["tau_s"]))))
                return {"ok": True, "result": copy.deepcopy(self._rapl), "error": None}

            if action == "set_gpu_pm":
                ctrl = str(params.get("control", "auto")).lower()
                if ctrl not in ("auto", "on"):
                    return {"ok": False, "result": None, "error": f"Invalid GPU PM control: {ctrl}"}
                self._gpu_pm = ctrl
                return {"ok": True, "result": {"control": ctrl}, "error": None}

            if action == "save_profile":
                name = str(params.get("name", "")).strip()
                if not name:
                    return {"ok": False, "result": None, "error": "Profile name is required"}
                self._profiles[name] = {
                    "thermal_profile": self._profile,
                    "fan_mode": self._fan_mode,
                    "rapl": copy.deepcopy(self._rapl),
                    "cpu_policy": copy.deepcopy(self._cpu_policy),
                    "rgb": {
                        "mode": self._rgb["mode"],
                        "brightness": self._rgb["brightness"],
                        "speed": self._rgb["speed"],
                        "direction": self._rgb["direction"],
                        "zones": list(self._rgb["zones"]),
                        "reactive_source": self._rgb.get("reactive_source", "none"),
                    },
                }
                return {"ok": True, "result": {"name": name, "profiles": list(self._profiles.keys())}, "error": None}

            if action == "load_profile":
                name = str(params.get("name", "")).strip()
                prof = self._profiles.get(name)
                if not prof:
                    return {"ok": False, "result": None, "error": f"Profile not found: {name}"}
                self._profile = prof.get("thermal_profile", "balanced")
                self._toggles["thermal_profile"] = self._profile
                self._fan_mode = prof.get("fan_mode", "auto")
                if "rapl" in prof:
                    self._rapl.update(prof["rapl"])
                if "cpu_policy" in prof:
                    self._cpu_policy.update(prof["cpu_policy"])
                if "rgb" in prof:
                    self._rgb.update(prof["rgb"])
                return {"ok": True, "result": {"loaded": name}, "error": None}

            if action == "delete_profile":
                name = str(params.get("name", "")).strip()
                if name not in self._profiles:
                    return {"ok": False, "result": None, "error": f"Profile not found: {name}"}
                del self._profiles[name]
                return {"ok": True, "result": {"deleted": name}, "error": None}

            if action == "get_hardware_lab":
                return {"ok": True, "result": self._get_hardware_lab(), "error": None}

            if action == "wmi_raw_query":
                if not params.get("confirm"):
                    return {"ok": False, "result": None, "error": "Safety interlock not armed (confirm=true required)"}
                method_id = str(params.get("method_id", "0x05"))
                arg = str(params.get("arg", "0x00000001"))
                return {
                    "ok": True,
                    "result": {
                        "method_id": method_id,
                        "arg": arg,
                        "response_hex": "0x00000000010F4A20",
                        "note": "Simulated WMI response (load helion_ec with enable_raw_wmi=1 for live ACPI EC execution)",
                    },
                    "error": None,
                }

            if action == "export_snapshot":
                return {
                    "ok": True,
                    "result": {
                        "exported_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        "telemetry": self.get_telemetry(),
                        "state": self.get_state(),
                        "hardware_lab": self._get_hardware_lab(),
                    },
                    "error": None,
                }

            if action == "set_gpu_oc":
                expert = bool(params.get("expert", False))
                c_min, c_max = (-500, 500) if expert else (-300, 350)
                m_min, m_max = (-1000, 3000) if expert else (-500, 2000)
                if "core_offset_mhz" in params and params["core_offset_mhz"] is not None:
                    self._gpu_oc["gpu_offset_mhz"] = max(c_min, min(c_max, int(params["core_offset_mhz"])))
                if "mem_offset_mhz" in params and params["mem_offset_mhz"] is not None:
                    self._gpu_oc["mem_offset_mhz"] = max(m_min, min(m_max, int(params["mem_offset_mhz"])))
                if "power_limit_w" in params and params["power_limit_w"] is not None:
                    self._gpu_oc["power_limit_w"] = float(
                        max(self._gpu_oc["power_min_w"], min(self._gpu_oc["power_max_w"], float(params["power_limit_w"])))
                    )
                for k in ("locked_gpu_min_mhz", "locked_gpu_max_mhz", "locked_mem_min_mhz", "locked_mem_max_mhz"):
                    if k in params:
                        self._gpu_oc[k] = int(params[k]) if params[k] is not None else None
                if "persistence_mode" in params and params["persistence_mode"] is not None:
                    self._gpu_oc["persistence_mode"] = bool(params["persistence_mode"])
                self._oc_preset = "custom"
                return {"ok": True, "result": copy.deepcopy(self._gpu_oc), "error": None}

            if action == "reset_gpu_oc":
                self._gpu_oc["gpu_offset_mhz"] = 0
                self._gpu_oc["mem_offset_mhz"] = 0
                self._gpu_oc["power_limit_w"] = self._gpu_oc["power_default_w"]
                self._gpu_oc["locked_gpu_min_mhz"] = None
                self._gpu_oc["locked_gpu_max_mhz"] = None
                self._gpu_oc["locked_mem_min_mhz"] = None
                self._gpu_oc["locked_mem_max_mhz"] = None
                return {"ok": True, "result": copy.deepcopy(self._gpu_oc), "error": None}

            if action == "set_cpu_oc":
                expert = bool(params.get("expert", False))
                pl1_max = 175.0 if expert else 175.0
                pl2_max = 220.0 if expert else 220.0
                if "pl1_w" in params and params["pl1_w"] is not None:
                    self._rapl["pl1_w"] = float(max(15.0, min(pl1_max, float(params["pl1_w"]))))
                if "pl2_w" in params and params["pl2_w"] is not None:
                    self._rapl["pl2_w"] = float(max(25.0, min(pl2_max, float(params["pl2_w"]))))
                if "pl4_w" in params and params["pl4_w"] is not None:
                    self._rapl["pl4_w"] = float(max(100.0, min(320.0, float(params["pl4_w"]))))
                if "tau_s" in params and params["tau_s"] is not None:
                    self._rapl["tau_s"] = float(max(1.0, min(128.0, float(params["tau_s"]))))
                if "hwp_dynamic_boost" in params and params["hwp_dynamic_boost"] is not None:
                    self._cpu_oc["hwp_dynamic_boost"] = bool(params["hwp_dynamic_boost"])
                if "turbo_boost" in params and params["turbo_boost"] is not None:
                    self._toggles["turbo_boost"] = bool(params["turbo_boost"])
                if "min_perf_pct" in params and params["min_perf_pct"] is not None:
                    self._cpu_oc["min_perf_pct"] = max(10, min(100, int(params["min_perf_pct"])))
                if "max_perf_pct" in params and params["max_perf_pct"] is not None:
                    self._cpu_oc["max_perf_pct"] = max(10, min(100, int(params["max_perf_pct"])))
                if "p_min_mhz" in params and params["p_min_mhz"] is not None:
                    self._cpu_oc["p_min_mhz"] = max(800, min(5400, int(params["p_min_mhz"])))
                if "p_max_mhz" in params and params["p_max_mhz"] is not None:
                    self._cpu_policy["p_max_mhz"] = max(1200, min(5400, int(params["p_max_mhz"])))
                if "e_min_mhz" in params and params["e_min_mhz"] is not None:
                    self._cpu_oc["e_min_mhz"] = max(800, min(4700, int(params["e_min_mhz"])))
                if "e_max_mhz" in params and params["e_max_mhz"] is not None:
                    self._cpu_policy["e_max_mhz"] = max(1200, min(4700, int(params["e_max_mhz"])))
                self._oc_preset = "custom"
                return {"ok": True, "result": self._build_overclock_block(True, 54.0, 1.0, 0.0)["cpu"], "error": None}

            if action == "set_cpu_voltage":
                if not params.get("confirm"):
                    return {"ok": False, "result": None, "error": "Expert interlock confirmation required (confirm=true)"}
                mapping = {
                    "p_core_mv": ("p_core", -150, 50),
                    "igpu_mv": ("igpu", -150, 50),
                    "ring_cache_mv": ("ring_cache", -150, 50),
                    "system_agent_mv": ("system_agent", -100, 50),
                    "e_core_mv": ("e_core", -150, 50),
                }
                for pkey, (plane, lo, hi) in mapping.items():
                    if pkey in params and params[pkey] is not None:
                        self._cpu_oc["voltage_offsets_mv"][plane] = max(lo, min(hi, int(params[pkey])))
                return {"ok": True, "result": copy.deepcopy(self._cpu_oc["voltage_offsets_mv"]), "error": None}

            if action == "set_oc_preset":
                preset = str(params.get("preset", "stock")).lower()
                presets = {
                    "stock": (80.0, 157.0, 291.0, 28.0, 0, 0, 115.0),
                    "daily_uv_boost": (95.0, 165.0, 291.0, 42.0, 100, 400, 120.0),
                    "gaming_oc": (115.0, 180.0, 300.0, 56.0, 165, 800, 135.0),
                    "apex_bench": (145.0, 200.0, 320.0, 96.0, 240, 1400, 140.0),
                }
                if preset not in presets:
                    return {"ok": False, "result": None, "error": f"Unknown OC preset: {preset}"}
                pl1, pl2, pl4, tau, g_off, m_off, tgp = presets[preset]
                self._rapl.update({"pl1_w": pl1, "pl2_w": pl2, "pl4_w": pl4, "tau_s": tau})
                self._gpu_oc.update({"gpu_offset_mhz": g_off, "mem_offset_mhz": m_off, "power_limit_w": tgp})
                self._oc_preset = preset
                return {"ok": True, "result": {"preset": preset}, "error": None}

            if action == "reset_all_oc":
                self._rapl.update({"pl1_w": 80.0, "pl2_w": 157.0, "pl4_w": 291.0, "tau_s": 28.0})
                self._gpu_oc.update({
                    "gpu_offset_mhz": 0,
                    "mem_offset_mhz": 0,
                    "power_limit_w": self._gpu_oc["power_default_w"],
                    "locked_gpu_min_mhz": None,
                    "locked_gpu_max_mhz": None,
                    "locked_mem_min_mhz": None,
                    "locked_mem_max_mhz": None,
                })
                self._cpu_oc["voltage_offsets_mv"] = {k: 0 for k in self._cpu_oc["voltage_offsets_mv"]}
                self._cpu_oc["min_perf_pct"] = 15
                self._cpu_oc["max_perf_pct"] = 100
                self._cpu_oc["p_min_mhz"] = 800
                self._cpu_oc["e_min_mhz"] = 800
                self._cpu_policy["p_max_mhz"] = 5400
                self._cpu_policy["e_max_mhz"] = 4600
                self._toggles["turbo_boost"] = True
                self._oc_preset = "stock"
                return {"ok": True, "result": {"reset": True}, "error": None}

            if action == "msr_raw_rw":
                cpu_id = int(params.get("cpu_id", 0))
                reg_hex = str(params.get("reg_hex", "0x194"))
                val_hex = params.get("value_hex")
                if val_hex is not None and not params.get("confirm"):
                    return {"ok": False, "result": None, "error": "Expert interlock confirmation required for MSR write"}
                sim_val = val_hex if val_hex is not None else "0x0000000000003636"
                return {
                    "ok": True,
                    "result": {
                        "cpu_id": cpu_id,
                        "reg_hex": reg_hex,
                        "op": "write" if val_hex is not None else "read",
                        "value_hex": sim_val,
                        "note": "Simulated MSR register access",
                    },
                    "error": None,
                }

            if action == "wake_gpu":
                self._gpu_pm = "on"
                self._gpu_oc["sleeping"] = False
                self._gpu_oc["runtime_status"] = "active"
                return {
                    "ok": True,
                    "result": self._build_overclock_block(True, 52.0, 1.0, 0.0)["gpu"],
                    "error": None,
                }

            if action == "set_cpu_ratios":
                if not params.get("confirm"):
                    return {"ok": False, "result": None, "error": "Expert interlock confirmation required (confirm=true)"}
                self._cpu_oc["p_core_max_ratio"] = max(54, min(60, int(params.get("p_core_max_ratio", 54))))
                self._cpu_oc["p_core_all_ratio"] = max(46, min(56, int(params.get("p_core_all_ratio", 50))))
                self._cpu_oc["e_core_max_ratio"] = max(47, min(52, int(params.get("e_core_max_ratio", 47))))
                self._cpu_oc["e_core_all_ratio"] = max(42, min(50, int(params.get("e_core_all_ratio", 45))))
                return {
                    "ok": True,
                    "result": {
                        "p_core_max_ratio": self._cpu_oc["p_core_max_ratio"],
                        "p_core_all_ratio": self._cpu_oc["p_core_all_ratio"],
                        "e_core_max_ratio": self._cpu_oc["e_core_max_ratio"],
                        "e_core_all_ratio": self._cpu_oc["e_core_all_ratio"],
                    },
                    "error": None,
                }

            if action == "start_oc_scan":
                target = str(params.get("target", "gpu")).lower()
                mode = str(params.get("mode", "core" if target == "gpu" else "clocks_only")).lower()
                core_scope = str(params.get("core_scope", "both")).lower()
                clocks_only = bool(params.get("clocks_only", True))
                auto_fan_boost = bool(params.get("auto_fan_boost", True))
                workload_type = str(params.get("workload_type", "fp32_fma" if target == "gpu" else "fp64_fma")).lower()
                max_t = int(params.get("max_temp_c", 85))
                cpu_max_mhz = params.get("cpu_max_mhz")
                pace_events = 0
                if target == "gpu":
                    hist = [
                        {"step": 1, "label": "+0 MHz", "offset_mhz": 0, "score": 100.0, "clock_mhz": 2160, "temp_c": 64.0, "power_w": 112.0, "status": "pass"},
                        {"step": 2, "label": "+45 MHz", "offset_mhz": 45, "score": 102.4, "clock_mhz": 2205, "temp_c": 67.5, "power_w": 118.0, "status": "pass"},
                        {"step": 3, "label": "+90 MHz", "offset_mhz": 90, "score": 104.8, "clock_mhz": 2250, "temp_c": 71.0, "power_w": 124.0, "status": "pass"},
                        {"step": 4, "label": "+135 MHz", "offset_mhz": 135, "score": 107.1, "clock_mhz": 2295, "temp_c": 74.2, "power_w": 131.0, "status": "pass"},
                        {"step": 5, "label": "+180 MHz", "offset_mhz": 180, "score": 109.2, "clock_mhz": 2340, "temp_c": 77.8, "power_w": 136.0, "status": "pass"},
                        {"step": 6, "label": "+210 MHz", "offset_mhz": 210, "score": 108.9, "clock_mhz": 2370, "temp_c": 80.5, "power_w": 139.0, "status": "pass"},
                        {"step": 7, "label": "+225 MHz", "offset_mhz": 225, "score": 0.0, "clock_mhz": 2385, "temp_c": 82.1, "power_w": 140.0, "status": "failed"},
                        {"step": 8, "label": "+180 SAFE", "offset_mhz": 180, "score": 109.3, "clock_mhz": 2340, "temp_c": 77.4, "power_w": 135.0, "status": "verified"},
                    ]
                    best = {"core_offset_mhz": 210, "mem_offset_mhz": 600 if mode != "core" else 0}
                    ver = {"target": "gpu", "mode": mode, "core_offset_mhz": 180, "mem_offset_mhz": 450 if mode != "core" else 0}
                    wl_info = {
                        "engine": "CUDA PTX 8.0",
                        "title": "FP32 Shader FMA Math" if workload_type == "fp32_fma" else ("GDDR7 VRAM Integrity" if workload_type == "vram_integrity" else "Combined Shader + VRAM"),
                        "detail": "524,288 GPU threads executing fused multiply-add shader calculations & bitwise checksum checks (simulated).",
                        "core_scope": "RTX dGPU",
                        "voltage_policy": "STRICTLY CLOCKS ONLY (NO VOLTAGE)" if clocks_only else "ALLOWS VOLTAGE / POWER TUNING",
                    }
                    logs = [
                        f"[AUTO-SCAN] Starting RTX 5070 Ti CUDA FP32 FMA scanner (mode={mode}, guard={max_t}°C)",
                        "[STEP 1..6] Checksum verified 0x9F4A2C1E through +210 MHz (2370 MHz @ 80.5°C)",
                        "[STEP 7] +225 MHz checksum mismatch — stopping ascent",
                        "[BACKOFF] Stepping back -30 MHz safety margin → +180 MHz",
                        "[VERIFY] Final validation pass PASSED (2340 MHz @ 77.4°C, 0 Xids). Ready to apply.",
                    ]
                else:
                    cap_lbl = int(cpu_max_mhz) if (cpu_max_mhz and int(cpu_max_mhz) >= 2000) else (4700 if core_scope == "e_only" else 5200)
                    prefix = "E" if core_scope == "e_only" else "P"
                    pace_events = 1
                    hist = [
                        {"step": 1, "label": f"{prefix} {cap_lbl - 600}MHz", "offset_mhz": cap_lbl - 600, "score": 412.0, "clock_mhz": cap_lbl - 620, "temp_c": max(66.0, max_t - 9.0), "power_w": 65.0, "status": "passed", "thermal_paced": False, "pace_events": 0},
                        {"step": 2, "label": f"{prefix} {cap_lbl - 400}MHz", "offset_mhz": cap_lbl - 400, "score": 476.0, "clock_mhz": cap_lbl - 410, "temp_c": max(73.5, max_t - 4.0), "power_w": 85.0, "status": "passed", "thermal_paced": False, "pace_events": 0},
                        {"step": 3, "label": f"{prefix} {cap_lbl - 200}MHz", "offset_mhz": cap_lbl - 200, "score": 528.0, "clock_mhz": cap_lbl - 210, "temp_c": float(max_t) + 1.0, "power_w": 105.0, "status": "passed", "thermal_paced": True, "pace_events": 1},
                        {"step": 4, "label": f"Verified {prefix} {cap_lbl - 200}MHz", "offset_mhz": cap_lbl - 200, "score": 562.0, "clock_mhz": cap_lbl - 220, "temp_c": float(max_t) - 0.8, "power_w": 98.0, "status": "verified", "thermal_paced": False, "pace_events": 0},
                    ]
                    best = {"p_max_mhz": (cap_lbl - 200) if core_scope != "e_only" else None, "e_max_mhz": (cap_lbl - 200) if core_scope == "e_only" else (4600 if core_scope != "p_only" else None), "core_scope": core_scope}
                    ver = {"target": "cpu", "mode": mode, "core_scope": core_scope, "clocks_only": clocks_only, "p_max_mhz": (cap_lbl - 200) if core_scope != "e_only" else None, "e_max_mhz": (cap_lbl - 200) if core_scope == "e_only" else (4400 if core_scope != "p_only" else None)}
                    wl_info = {
                        "engine": "Native C Mixed Workload" if workload_type == "mixed_3d_cache" else "Native C AVX/FMA",
                        "title": "3D Physics, Int Hash & Cache Sweep" if workload_type == "mixed_3d_cache" else "Heavy FP64 Floating-Point Math",
                        "detail": "Affinity-pinned self-verifying stress calculations matching your selected cluster scope (simulated).",
                        "core_scope": {"both": "BOTH P + E CORES", "p_only": "P-CORES ONLY", "e_only": "E-CORES ONLY"}.get(core_scope, "BOTH P + E CORES"),
                        "voltage_policy": "STRICTLY CLOCKS ONLY (NO VOLTAGE)" if clocks_only else "ALLOWS VOLTAGE / POWER TUNING",
                    }
                    logs = [
                        f"[AUTO-SCAN] Starting CPU scanner (mode={mode}, scope={core_scope}, clocks_only={clocks_only}, target={max_t}°C, fan_boost={auto_fan_boost})",
                        f"[THERMAL PACE] {prefix} {cap_lbl - 200}MHz: CPU temp {max_t + 1.0:.1f}°C >= {max_t}°C — duty-cycle cooling & continuing scan",
                        "[VERIFY] Passed with zero voltage adjustments and 0 MCEs.",
                    ]
                self._oc_scan = {
                    "running": False,
                    "target": target,
                    "mode": mode,
                    "core_scope": core_scope,
                    "clocks_only": clocks_only,
                    "auto_fan_boost": auto_fan_boost,
                    "thermal_pace_events": pace_events,
                    "workload_type": workload_type,
                    "workload_info": wl_info,
                    "phase": "completed",
                    "progress_pct": 100.0,
                    "current_step": {"step": len(hist), "label": hist[-1]["label"]},
                    "best_stable": best,
                    "verified_result": ver,
                    "max_temp_c": max_t,
                    "history": hist,
                    "logs": logs,
                    "error": None,
                }
                return {"ok": True, "result": copy.deepcopy(self._oc_scan), "error": None}

            if action == "abort_oc_scan":
                self._oc_scan["running"] = False
                self._oc_scan["phase"] = "aborted"
                self._oc_scan["logs"].append("[AUTO-SCAN] Aborted by user — stock clocks & power restored.")
                return {"ok": True, "result": copy.deepcopy(self._oc_scan), "error": None}

            if action == "get_oc_scan_status":
                return {"ok": True, "result": copy.deepcopy(self._oc_scan), "error": None}

            if action == "apply_oc_scan_result":
                vr = self._oc_scan.get("verified_result")
                if not vr:
                    return {"ok": False, "result": None, "error": "No verified scan result available to apply"}
                if self._oc_scan.get("target") == "gpu":
                    if "core_offset_mhz" in vr:
                        self._gpu_oc["gpu_offset_mhz"] = int(vr["core_offset_mhz"])
                    if "mem_offset_mhz" in vr:
                        self._gpu_oc["mem_offset_mhz"] = int(vr["mem_offset_mhz"])
                else:
                    if "pl1_w" in vr:
                        self._rapl["pl1_w"] = float(vr["pl1_w"])
                    if "pl2_w" in vr:
                        self._rapl["pl2_w"] = float(vr["pl2_w"])
                self._oc_scan["logs"].append("[AUTO-SCAN] Applied verified result to hardware.")
                return {"ok": True, "result": {"applied": vr}, "error": None}

            if action == "set_temp_limits":
                if "cpu_max_temp_c" in params and params["cpu_max_temp_c"] is not None:
                    cmax = max(65, min(105, int(params["cpu_max_temp_c"])))
                    self._temp_limits["cpu_max_temp_c"] = cmax
                    self._temp_limits["cpu_tcc_offset"] = 105 - cmax
                if "gpu_max_temp_c" in params and params["gpu_max_temp_c"] is not None:
                    self._temp_limits["gpu_max_temp_c"] = max(60, min(87, int(params["gpu_max_temp_c"])))
                if "gpu_temp_guard_enabled" in params and params["gpu_temp_guard_enabled"] is not None:
                    self._temp_limits["gpu_temp_guard_enabled"] = bool(params["gpu_temp_guard_enabled"])
                return {"ok": True, "result": copy.deepcopy(self._temp_limits), "error": None}

            if action == "set_gpu_vf_curve":
                pts = params.get("points")
                if isinstance(pts, list) and len(pts) >= 2:
                    self._vf_curve["points"] = [[int(p[0]), int(p[1])] for p in pts]
                if "offset_mhz" in params and params["offset_mhz"] is not None:
                    off = max(-300, min(350, int(params["offset_mhz"])))
                    self._vf_curve["offset_mhz"] = off
                    self._gpu_oc["gpu_offset_mhz"] = off
                self._vf_curve["flatten_enabled"] = bool(params.get("flatten_enabled", False))
                self._vf_curve["flatten_mv"] = int(params["flatten_mv"]) if params.get("flatten_mv") is not None else None
                self._vf_curve["flatten_mhz"] = int(params["flatten_mhz"]) if params.get("flatten_mhz") is not None else None
                if self._vf_curve["flatten_enabled"] and self._vf_curve["flatten_mhz"]:
                    self._gpu_oc["locked_gpu_min_mhz"] = 210
                    self._gpu_oc["locked_gpu_max_mhz"] = self._vf_curve["flatten_mhz"]
                else:
                    self._gpu_oc["locked_gpu_min_mhz"] = None
                    self._gpu_oc["locked_gpu_max_mhz"] = None
                return {"ok": True, "result": copy.deepcopy(self._vf_curve), "error": None}

            if action == "reset_gpu_vf_curve":
                self._vf_curve["points"] = copy.deepcopy(self._vf_curve["factory_points"])
                self._vf_curve["offset_mhz"] = 0
                self._vf_curve["flatten_enabled"] = False
                self._vf_curve["flatten_mv"] = None
                self._vf_curve["flatten_mhz"] = None
                self._gpu_oc["gpu_offset_mhz"] = 0
                self._gpu_oc["locked_gpu_min_mhz"] = None
                self._gpu_oc["locked_gpu_max_mhz"] = None
                return {"ok": True, "result": copy.deepcopy(self._vf_curve), "error": None}

            if action == "get_driver_status":
                return {
                    "ok": True,
                    "result": {
                        "ec_driver": {
                            "loaded": True,
                            "version": "1.0.1-phn16-73",
                            "dkms_status": ["helion-ec/1.0.0, 7.2.11-300.fc45.x86_64: installed"],
                            "mok_enrolled": True,
                            "secure_boot": "enabled",
                            "heliond_active": True,
                            "udev_installed": True,
                            "acer_wmi_loaded": True,
                            "mok_info": {
                                "secure_boot": "enabled",
                                "mok_pub_path": "/var/lib/dkms/mok.pub",
                                "mok_pub_exists": True,
                                "dkms_key_enrolled": True,
                                "dkms_key_pending": False,
                                "enrolled_keys": ["CN=DKMS module signing key"],
                                "pending_keys": [],
                            },
                        },
                        "gpu_driver": {
                            "active_driver": "nvidia-open",
                            "kernel_module": "nvidia",
                            "version": "620.85.02",
                            "license": "Dual MIT/GPL",
                            "cuda_installed": True,
                            "nvml_available": True,
                            "rpmfusion_enabled": True,
                            "rtd3_status": "Enabled (fine-grained)",
                            "installed_packages": ["akmod-nvidia-open", "xorg-x11-drv-nvidia-cuda"],
                        },
                        "system_drivers": [
                            {"name": "Intel DTT TCC Offset", "device": "0000:00:04.0", "status": "ok", "detail": "HW TjMax 105°C · Offset 13°C (92°C)"},
                            {"name": "Intel RAPL Powercap", "device": "intel-rapl:0", "status": "ok", "detail": "PL1/PL2/PL4 active"},
                            {"name": "ENEK5130 RGB MCU", "device": "0CF2:5130", "status": "ok", "detail": "/dev/hidraw3 I2C-HID"},
                            {"name": "Acer Gaming HID", "device": "1025:174B", "status": "ok", "detail": "/dev/hidraw2 Mode/Predator keys"},
                            {"name": "thermald / tuned-ppd", "device": "systemd", "status": "ok", "detail": "Platform profile synced"},
                        ],
                    },
                    "error": None,
                }

            if action == "start_driver_job":
                job = str(params.get("job", "")).strip()
                if not params.get("confirm"):
                    return {"ok": False, "result": None, "error": "Confirmation required (confirm=true)"}
                allowed = {
                    "rebuild_helion_ec": ("Rebuild helion_ec DKMS", False),
                    "reload_helion_ec": ("Reload helion_ec Module", False),
                    "install_nvidia_open": ("Install NVIDIA Official Open (akmod-nvidia-open)", True),
                    "install_nvidia_proprietary": ("Install NVIDIA Proprietary (akmod-nvidia)", True),
                    "switch_nouveau": ("Switch to Open-Source Nouveau", True),
                    "install_cuda": ("Install CUDA / Compute Runtime", False),
                    "reload_udev": ("Reload Udev Seat & HIDraw Rules", False),
                    "enroll_mok": ("Queue DKMS MOK Key Enrollment", True),
                }
                if job not in allowed:
                    return {"ok": False, "result": None, "error": f"Unknown driver job: {job}"}
                lbl, reboot = allowed[job]
                self._driver_job = {
                    "running": False,
                    "job": job,
                    "label": lbl,
                    "status": "success",
                    "exit_code": 0,
                    "requires_reboot": reboot,
                    "progress_pct": 100,
                    "logs": [
                        f"[JOB] Starting allowlisted job: {lbl} ({job})",
                        "[JOB] Simulated execution complete (exit 0).",
                    ] + (["[NOTICE] Reboot required for kernel module change to take effect."] if reboot else []),
                }
                return {"ok": True, "result": copy.deepcopy(self._driver_job), "error": None}

            if action == "get_driver_job_status":
                return {"ok": True, "result": copy.deepcopy(self._driver_job), "error": None}

            if action == "cancel_driver_job":
                self._driver_job["running"] = False
                self._driver_job["status"] = "cancelled"
                self._driver_job["logs"].append("[JOB] Cancelled by user.")
                return {"ok": True, "result": copy.deepcopy(self._driver_job), "error": None}

            if action == "get_settings":
                return {"ok": True, "result": copy.deepcopy(self._settings), "error": None}

            if action == "set_settings":
                for k in self._settings:
                    if k in params and params[k] is not None:
                        self._settings[k] = params[k]
                return {"ok": True, "result": copy.deepcopy(self._settings), "error": None}

            if action == "set_core_clock":
                cid = int(params.get("core_id", -1))
                if not (0 <= cid < 24):
                    return {"ok": False, "result": None, "error": f"Invalid core_id: {cid}"}
                is_p = cid < 8
                hw_max = 5400 if cid in (1, 5) else (5300 if is_p else 4700)
                oc_ceil = 6200 if is_p else 5400
                cmin = max(800, min(hw_max, int(params.get("min_mhz", 800))))
                target_max = max(cmin, min(oc_ceil, int(params.get("max_mhz", hw_max))))
                applied_max = min(target_max, hw_max)
                self._core_bounds[cid] = [cmin, applied_max]
                self._core_targets[cid] = target_max
                return {
                    "ok": True,
                    "result": {
                        "core_id": cid,
                        "applied_cpufreq_mhz": applied_max,
                        "target_max_mhz": target_max,
                        "target_ratio": round(target_max / 100),
                        "msr_applied": target_max > hw_max,
                        "msr_note": "Simulated MSR 0x1AD overclock applied" if target_max > hw_max else None,
                    },
                    "error": None,
                }

            if action == "reset_core_clocks":
                self._core_bounds = [
                    [800, 5400 if cid in (1, 5) else (5300 if cid < 8 else 4700)]
                    for cid in range(24)
                ]
                self._core_targets = [
                    5400 if cid in (1, 5) else (5300 if cid < 8 else 4700)
                    for cid in range(24)
                ]
                return {"ok": True, "result": {"reset": True}, "error": None}

            if action == "get_system_hub":
                return {
                    "ok": True,
                    "result": {
                        "processes": [
                            {"pid": 2410, "name": "helion-ui", "user": "user", "cpu_pct": 2.4, "mem_mb": 148.2, "nice": 0, "affinity_label": "All 24", "status": "running"},
                            {"pid": 1842, "name": "gnome-shell", "user": "user", "cpu_pct": 4.1, "mem_mb": 412.6, "nice": 0, "affinity_label": "All 24", "status": "sleeping"},
                            {"pid": 3120, "name": "firefox", "user": "user", "cpu_pct": 6.8, "mem_mb": 1240.0, "nice": 0, "affinity_label": "P-Cores", "status": "sleeping"},
                            {"pid": 4012, "name": "pipewire", "user": "user", "cpu_pct": 0.9, "mem_mb": 34.5, "nice": -11, "affinity_label": "E-Cores", "status": "sleeping"},
                            {"pid": 5210, "name": "python3", "user": "user", "cpu_pct": 1.2, "mem_mb": 68.4, "nice": 0, "affinity_label": "All 24", "status": "sleeping"},
                        ],
                        "audio": copy.deepcopy(self._audio_state),
                        "display": copy.deepcopy(self._display_state),
                        "storage": [
                            {"device": "/dev/nvme0n1", "model": "Micron 3400 1TB Gen4", "temp_c": 37.0, "health_pct": 99, "wear_pct": 1, "power_on_hours": 412, "data_written_tb": 8.4, "read_mb_s": 14.2, "write_mb_s": 6.1},
                            {"device": "/dev/nvme1n1", "model": "WD_BLACK SN850X 2TB", "temp_c": 32.0, "health_pct": 100, "wear_pct": 0, "power_on_hours": 288, "data_written_tb": 4.2, "read_mb_s": 1.8, "write_mb_s": 0.4},
                        ],
                        "network": {
                            "interface": "wlp128s20f3",
                            "link_up": True,
                            "link_state": "up",
                            "rx_kb_s": 1842.4,
                            "tx_kb_s": 428.6,
                            "rx_mb_s": 1.80,
                            "tx_mb_s": 0.42,
                        },
                        "battery_eta": {
                            "status": "Not charging" if self._toggles["battery_limiter"] else "Charging",
                            "state_label": "AC Bypass" if self._toggles["battery_limiter"] else "Charging",
                            "percent": 80 if self._toggles["battery_limiter"] else 96,
                            "battery_power_w": 0.0 if self._toggles["battery_limiter"] else 28.4,
                            "signed_power_w": 0.0 if self._toggles["battery_limiter"] else 28.4,
                            "psys_w": 32.6,
                            "minutes_remaining": None,
                            "formatted": "AC Bypass (80% Held)" if self._toggles["battery_limiter"] else "18m to Full",
                            "label": "AC Bypass · 80% Guard",
                        },
                        "gpu_wake_processes": [],
                        "game_boost": {
                            "enabled": self._game_boost,
                            "previous_profile": "balanced",
                            "active_tweaks": ["EC Performance", "CPU EPP Performance", "HWP Dynamic Boost ON"] if self._game_boost else [],
                        },
                    },
                    "error": None,
                }

            if action == "process_action":
                pid = int(params.get("pid", 0))
                op = str(params.get("op", ""))
                if pid <= 1:
                    return {"ok": False, "result": None, "error": "Cannot modify PID 1"}
                return {"ok": True, "result": {"pid": pid, "op": op}, "error": None}

            if action == "set_audio":
                if "volume_pct" in params and params["volume_pct"] is not None:
                    self._audio_state["volume_pct"] = max(0, min(150, int(params["volume_pct"])))
                if "muted" in params and params["muted"] is not None:
                    self._audio_state["muted"] = bool(params["muted"])
                if "mic_muted" in params and params["mic_muted"] is not None:
                    self._audio_state["mic_muted"] = bool(params["mic_muted"])
                if params.get("sink_name"):
                    self._audio_state["default_sink"] = str(params["sink_name"])
                return {"ok": True, "result": copy.deepcopy(self._audio_state), "error": None}

            if action == "set_display":
                if "brightness_pct" in params and params["brightness_pct"] is not None:
                    self._display_state["brightness_pct"] = max(0, min(100, int(params["brightness_pct"])))
                if params.get("refresh_hz"):
                    self._display_state["displays"][0]["current_hz"] = float(params["refresh_hz"])
                return {"ok": True, "result": copy.deepcopy(self._display_state), "error": None}

            if action == "set_game_boost":
                self._game_boost = bool(params.get("enabled", False))
                self._profile = "performance" if self._game_boost else "balanced"
                self._toggles["thermal_profile"] = self._profile
                return {"ok": True, "result": {"enabled": self._game_boost}, "error": None}

            if action == "apply_community_preset":
                preset = str(params.get("preset", "")).strip()
                valid = ("275hx_cool_daily", "275hx_gaming_balanced", "275hx_max_bench", "rtx_uv_875", "rtx_uv_925", "rtx_max_oc")
                if preset not in valid:
                    return {"ok": False, "result": None, "error": f"Unknown community preset: {preset}"}
                return {"ok": True, "result": {"preset": preset, "applied": True}, "error": None}

            if action == "check_firmware_updates":
                return {
                    "ok": True,
                    "result": {
                        "checked_at": round(time.time(), 1),
                        "bios": {
                            "model_code": "PHN16-73",
                            "product_name": "Predator PHN16-73",
                            "board_name": "Macan_ARX",
                            "installed_version": "V1.28",
                            "bios_date": "09/01/2026",
                            "bios_vendor": "Insyde Corp.",
                            "ec_version": "1.28",
                            "latest_known_version": "V1.28",
                            "latest_release_date": "2026-09-01",
                            "manifest_source": "local",
                            "manifest_notes": "Verified baseline BIOS for PHN16-73 (Macan_ARX) with Acer WMI Gaming v4 and ENEK5130 I2C-HID RGB.",
                            "status": "up_to_date",
                            "official_acer_url": "https://www.acer.com/us-en/support/product-support/PHN16-73/downloads",
                            "bios_attributes_supported": False,
                            "bios_attributes_count": 0,
                            "bios_attributes_note": "Acer InsydeH2O BIOS does not expose /sys/class/firmware-attributes WMI knobs.",
                        },
                        "lvfs": {
                            "available": True,
                            "status": "up_to_date",
                            "device_count": 6,
                            "update_count": 0,
                            "devices": [
                                {"name": "Internal SPI Controller (BIOS)", "vendor": "Insyde Corp.", "version": "V1.28", "summary": "System UEFI & EC Flash", "updatable": False},
                                {"name": "Intel Core Ultra 9 275HX Microcode", "vendor": "Intel", "version": "0x118", "summary": "Arrow Lake-HX CPU Microcode", "updatable": True},
                                {"name": "Micron 3400 1TB NVMe", "vendor": "Micron", "version": "P7MU001", "summary": "NVMe PCIe Gen4 Controller", "updatable": True},
                                {"name": "Lexar SSD NQ790 1TB", "vendor": "Lexar", "version": "13314", "summary": "NVMe PCIe Gen4 Controller", "updatable": True},
                                {"name": "Intel Thunderbolt 4 Controller", "vendor": "Intel", "version": "44.00", "summary": "USB4 / TB4 Host Router", "updatable": True},
                                {"name": "FHD User Facing Camera", "vendor": "Quanta", "version": "0.09", "summary": "USB UVC Imaging Firmware", "updatable": False},
                            ],
                            "updates": [],
                            "note": None,
                        },
                    },
                    "error": None,
                }

            if action == "open_url":
                url = str(params.get("url", "")).strip()
                if not url.startswith("https://"):
                    return {"ok": False, "result": None, "error": "Only https:// URLs are permitted"}
                return {"ok": True, "result": {"url": url, "launched": True, "method": "simulated"}, "error": None}

            if action == "check_app_update":
                return {
                    "ok": True,
                    "result": {
                        "current_version": "3.2.1",
                        "latest_version": "3.2.1",
                        "update_available": False,
                        "status": "up_to_date",
                        "release_name": "HELION v3.2.1 — One-Click Multi-Distro Installers & Thermal-Paced Auto-OC",
                        "release_notes": "Simulated update check: running latest official release.",
                        "release_url": "https://github.com/ATO3FIX/helion/releases/tag/v3.2.1",
                        "checked_at": round(time.time(), 1),
                        "error": None,
                    },
                    "error": None,
                }

            if action == "list_oc_profiles":
                return {
                    "ok": True,
                    "result": {
                        "startup_profile": self._startup_oc_profile,
                        "active_oc_profile": self._oc_preset,
                        "profiles": copy.deepcopy(self._oc_saved_profiles),
                    },
                    "error": None,
                }

            if action == "save_oc_profile":
                pname = str(params.get("name", "")).strip()
                if not pname:
                    return {"ok": False, "result": None, "error": "OC profile name cannot be empty."}
                entry = {
                    "name": pname,
                    "description": str(params.get("description", "")).strip(),
                    "cpu": {
                        "pl1_w": self._rapl["pl1_w"],
                        "pl2_w": self._rapl["pl2_w"],
                        "pl4_w": self._rapl["pl4_w"],
                        "tau_s": self._rapl["tau_s"],
                        "turbo_boost": bool(self._toggles["turbo_boost"]),
                    },
                    "temp_limits": {
                        "cpu_max_temp_c": self._temp_limits["cpu_max_temp_c"],
                        "gpu_max_temp_c": self._temp_limits["gpu_max_temp_c"],
                    },
                    "gpu": {
                        "core_offset_mhz": self._gpu_oc["gpu_offset_mhz"],
                        "mem_offset_mhz": self._gpu_oc["mem_offset_mhz"],
                        "power_limit_w": self._gpu_oc["power_limit_w"],
                    },
                    "igpu": copy.deepcopy(self._igpu_oc),
                }
                self._oc_saved_profiles[pname] = entry
                if params.get("run_on_startup"):
                    self._startup_oc_profile = pname
                elif self._startup_oc_profile == pname:
                    self._startup_oc_profile = None
                self._oc_preset = pname
                return {
                    "ok": True,
                    "result": {
                        "name": pname,
                        "profile": copy.deepcopy(entry),
                        "startup_profile": self._startup_oc_profile,
                        "profiles": copy.deepcopy(self._oc_saved_profiles),
                    },
                    "error": None,
                }

            if action == "load_oc_profile":
                pname = str(params.get("name", "")).strip()
                prof = self._oc_saved_profiles.get(pname)
                if not prof:
                    return {"ok": False, "result": None, "error": f"Saved OC profile '{pname}' not found."}
                self._oc_preset = pname
                return {
                    "ok": True,
                    "result": {"profile": pname, "applied": {"simulated": True}, "warnings": [], "partial": False},
                    "error": None,
                }

            if action == "delete_oc_profile":
                pname = str(params.get("name", "")).strip()
                if pname not in self._oc_saved_profiles:
                    return {"ok": False, "result": None, "error": f"Saved OC profile '{pname}' not found."}
                del self._oc_saved_profiles[pname]
                if self._startup_oc_profile == pname:
                    self._startup_oc_profile = None
                return {
                    "ok": True,
                    "result": {
                        "deleted": pname,
                        "startup_profile": self._startup_oc_profile,
                        "profiles": copy.deepcopy(self._oc_saved_profiles),
                    },
                    "error": None,
                }

            if action == "set_startup_oc_profile":
                pname = params.get("name")
                self._startup_oc_profile = str(pname).strip() if pname else None
                return {"ok": True, "result": {"startup_profile": self._startup_oc_profile}, "error": None}

            if action == "get_tray_status":
                return {
                    "ok": True,
                    "result": {
                        "active": True,
                        "watcher_present": True,
                        "gnome_extension_installed": True,
                        "gnome_extension_enabled": True,
                        "gnome_extensions_cli": True,
                    },
                    "error": None,
                }

            if action == "enable_gnome_tray":
                return {
                    "ok": True,
                    "result": {
                        "active": True,
                        "watcher_present": True,
                        "gnome_extension_installed": True,
                        "gnome_extension_enabled": True,
                        "gnome_extensions_cli": True,
                    },
                    "error": None,
                }

            if action == "get_bug_report_preview":
                return {
                    "ok": True,
                    "result": {
                        "relay_configured": False,
                        "diagnostics": {"helion_version": "3.2.1", "product_name": "Predator PHN16-73"},
                        "diagnostic_text": "HELION Version: 3.2.1\nLaptop: Predator PHN16-73 (Simulated)",
                        "github_issues_url": "https://github.com/ATO3FIX/helion/issues/new",
                    },
                    "error": None,
                }

            if action == "submit_bug_report":
                return {
                    "ok": True,
                    "result": {
                        "sent": False,
                        "mode": "github_fallback",
                        "issue_url": "https://github.com/ATO3FIX/helion/issues/new",
                        "diagnostic_text": "HELION Version: 3.2.1\nLaptop: Predator PHN16-73 (Simulated)",
                        "message": "Simulated mode: ready to submit via GitHub Issue or copy diagnostics.",
                    },
                    "error": None,
                }

            if action == "set_igpu_oc":
                hw_min = int(self._igpu_oc["hw_min_mhz"])
                hw_max = int(self._igpu_oc["hw_max_mhz"])
                mn = max(hw_min, min(hw_max, int(params.get("min_mhz", self._igpu_oc["min_mhz"]))))
                mx = max(mn, min(hw_max, int(params.get("max_mhz", self._igpu_oc["max_mhz"]))))
                bst = max(mn, min(hw_max, int(params.get("boost_mhz", self._igpu_oc["boost_mhz"]))))
                self._igpu_oc["min_mhz"] = mn
                self._igpu_oc["max_mhz"] = mx
                self._igpu_oc["boost_mhz"] = bst
                return {"ok": True, "result": copy.deepcopy(self._igpu_oc), "error": None}

            if action == "set_uncore_oc":
                if not params.get("confirm"):
                    return {"ok": False, "result": None, "error": "Uncore OC requires confirm=true"}
                u = self._cpu_oc["uncore_oc"]
                if "ring_min_ratio" in params and params["ring_min_ratio"] is not None:
                    u["ring_min_ratio"] = max(8, min(50, int(params["ring_min_ratio"])))
                if "ring_max_ratio" in params and params["ring_max_ratio"] is not None:
                    u["ring_max_ratio"] = max(u["ring_min_ratio"], min(52, int(params["ring_max_ratio"])))
                for k, vkey in (("ring_mv", "ring_cache"), ("sa_mv", "system_agent"), ("igpu_mv", "igpu")):
                    if k in params and params[k] is not None:
                        val = max(-150, min(50, int(params[k])))
                        u[k] = val
                        self._cpu_oc["voltage_offsets_mv"][vkey] = val
                return {"ok": True, "result": copy.deepcopy(u), "error": None}

            if action == "start_bench_stress":
                tgt = str(params.get("target", "cpu")).lower()
                mode = str(params.get("mode", "benchmark")).lower()
                dur = int(params.get("duration_sec", 30))
                if tgt == "gpu":
                    self._bench_stress = {
                        "running": False,
                        "target": "gpu",
                        "mode": mode,
                        "phase": "complete",
                        "elapsed_sec": 20.0,
                        "duration_sec": dur,
                        "progress_pct": 100.0,
                        "live": {
                            "score_rate": 39.4,
                            "unit": "TFLOP/s",
                            "clock_mhz": 2685,
                            "temp_c": 74.2,
                            "power_w": 138.6,
                            "checksum_ok": True,
                            "errors": 0,
                        },
                        "result": {
                            "gpu_score": 18420,
                            "compute_tflops": 39.42,
                            "vram_gb_s": 648.5,
                            "peak_clock_mhz": 2685,
                            "peak_temp_c": 74.2,
                            "peak_power_w": 138.6,
                            "checksum_ok": True,
                        },
                        "logs": [
                            "[BENCH] Spawned isolated CUDA PTX worker (FP32 FMA + 128MB GDDR7 stream)...",
                            "[BENCH] Phase 1: Compute 39.42 TFLOP/s @ 2685 MHz (74.2°C, 138.6W) — checksum OK",
                            "[BENCH] Phase 2: VRAM Bandwidth 648.5 GB/s — bitwise checksum PASS",
                            "[BENCH] Worker exited cleanly -> GPU returned to 0.0W D3cold.",
                        ],
                    }
                else:
                    self._bench_stress = {
                        "running": False,
                        "target": "cpu",
                        "mode": mode,
                        "phase": "complete",
                        "elapsed_sec": 25.0,
                        "duration_sec": dur,
                        "progress_pct": 100.0,
                        "live": {
                            "score_rate": 812.6,
                            "unit": "GFLOP/s",
                            "clock_mhz": 5020,
                            "temp_c": 84.5,
                            "power_w": 132.4,
                            "checksum_ok": True,
                            "errors": 0,
                        },
                        "result": {
                            "single_score": 2345,
                            "multi_score": 34820,
                            "peak_gflops": 812.6,
                            "avg_clock_mhz": 5020,
                            "peak_temp_c": 84.5,
                            "avg_power_w": 132.4,
                            "throttled": False,
                            "checksum_ok": True,
                        },
                        "logs": [
                            "[BENCH] Compiled native C AVX2/FMA kernel (-O3 -march=native -pthread)...",
                            "[BENCH] Phase 1 (1T): Single-Core Score 2345 @ 5400 MHz (64.2°C) — checksum OK",
                            "[BENCH] Phase 2 (24T): Multi-Core Score 34820 · 812.6 GFLOP/s @ 5020 MHz (84.5°C, 132.4W)",
                            "[BENCH] Complete: 0 errors, bitwise checksum PASS.",
                        ],
                    }
                return {"ok": True, "result": copy.deepcopy(self._bench_stress), "error": None}

            if action == "stop_bench_stress":
                self._bench_stress["running"] = False
                self._bench_stress["phase"] = "stopped"
                self._bench_stress["logs"].append("[BENCH/STRESS] Stopped by user.")
                return {"ok": True, "result": copy.deepcopy(self._bench_stress), "error": None}

            if action == "get_bench_stress_status":
                return {"ok": True, "result": copy.deepcopy(self._bench_stress), "error": None}

            if action == "reboot_to_uefi":
                if not params.get("confirm"):
                    return {"ok": False, "result": None, "error": "reboot_to_uefi requires confirm=true"}
                return {"ok": True, "result": {"scheduled": True, "command": "systemctl reboot --firmware-setup (simulated)"}, "error": None}

            return {"ok": False, "result": None, "error": f"Unknown action: {action}"}


class UnixSocketClientBackend:
    """Client for a running privileged `heliond` Unix domain socket (matches daemon/heliond/server.py)."""

    def __init__(self, sock_path: str) -> None:
        self.sock_path = sock_path

    def _rpc(self, method: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"method": method}
        if params is not None:
            payload["params"] = params
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(3.0)
            s.connect(self.sock_path)
            s.sendall((json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8"))
            chunks: List[bytes] = []
            while True:
                data = s.recv(65536)
                if not data:
                    break
                chunks.append(data)
                if b"\n" in data:
                    break
        raw = b"".join(chunks).decode("utf-8").strip()
        if not raw:
            raise RuntimeError("Empty RPC response from heliond socket")
        resp = json.loads(raw)
        if not isinstance(resp, dict):
            raise RuntimeError(f"Malformed RPC response from heliond socket: {type(resp).__name__}")
        return resp

    def _unwrap_data(self, resp: Dict[str, Any], method: str) -> Dict[str, Any]:
        if resp.get("ok") is not True or "data" not in resp:
            raise RuntimeError(resp.get("error") or f"RPC {method} failed")
        data = resp["data"]
        if not isinstance(data, dict):
            raise RuntimeError(f"RPC {method} returned non-dict data")
        return data

    def get_telemetry(self) -> Dict[str, Any]:
        return self._unwrap_data(self._rpc("get_telemetry"), "get_telemetry")

    def get_capabilities(self) -> Dict[str, Any]:
        return self._unwrap_data(self._rpc("get_capabilities"), "get_capabilities")

    def get_state(self) -> Dict[str, Any]:
        return self._unwrap_data(self._rpc("get_state"), "get_state")

    def dispatch_action(self, action: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return self._rpc("dispatch_action", {"action": action, "params": params or {}})

    def close(self) -> None:
        return None


class HelionBackendAdapter:
    """Selects live HelionController / Unix socket if present, else realistic PHN16-73 fallback."""

    def __init__(self, force_mock: bool = False, socket_path: Optional[str] = None) -> None:
        self.source = "simulated"
        self._backend: Any = None

        if not force_mock:
            # 1. Try running Unix socket daemon first (allows root daemon + unprivileged UI)
            uid = os.getuid()
            candidates: List[str] = []
            if socket_path:
                candidates.append(socket_path)
            candidates.extend(["/run/helion/heliond.sock", f"/tmp/heliond-{uid}.sock"])
            for sock_path in candidates:
                if os.path.exists(sock_path):
                    try:
                        client = UnixSocketClientBackend(sock_path)
                        probe = client.get_capabilities()
                        if isinstance(probe, dict) and probe:
                            self._backend = client
                            self.source = f"socket:{sock_path}"
                            break
                    except Exception:
                        pass

            # 2. Try direct import of HelionController from daemon/heliond/controller.py
            if self._backend is None and (DAEMON_DIR / "heliond" / "controller.py").is_file():
                try:
                    daemon_str = str(DAEMON_DIR)
                    if daemon_str not in sys.path:
                        sys.path.insert(0, daemon_str)
                    from heliond.controller import HelionController  # type: ignore

                    self._backend = HelionController()
                    self.source = "direct:HelionController"
                except Exception as exc:
                    print(f"[helion-ui] Falling back to PHN16-73 simulation ({exc})", file=sys.stderr)

        if self._backend is None:
            self._backend = FallbackPHN1673Backend()
            self.source = "simulated"

    def get_telemetry(self) -> Dict[str, Any]:
        return self._backend.get_telemetry()

    def get_capabilities(self) -> Dict[str, Any]:
        caps = self._backend.get_capabilities()
        if isinstance(caps, dict):
            caps.setdefault("ui_bridge_source", self.source)
        return caps

    def get_state(self) -> Dict[str, Any]:
        return self._backend.get_state()

    def dispatch_action(self, action: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return self._backend.dispatch_action(action, params or {})

    def close(self) -> None:
        closer = getattr(self._backend, "close", None)
        if callable(closer):
            try:
                closer()
            except Exception:
                pass
