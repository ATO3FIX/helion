"""Unified thread-safe HelionController facade and Unix-socket HelionClient."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import __version__
from .app_updater import AppUpdateChecker
from .bench_stress import BenchStressEngine
from .bug_reporter import get_bug_report_preview, submit_bug_report
from .driver_bridge import DriverBridge, FanCurveEngine, VALID_FAN_MODES
from .driver_manager import DriverManager
from .firmware_checker import FirmwareChecker
from .hardware_lab import HardwareLab
from .igpu_ctrl import IgpuController
from .msr_oc import MsrOverclockController
from .nvml_oc import FACTORY_VF_POINTS, NvmlOverclockController
from .oc_scanner import OcScanner
from .rgb_engine import RgbEngine
from .silicon_ctrl import ProfileManager, SiliconController
from .sysfs_utils import HardwareAccessError, is_privileged
from .system_hub import SystemHub, scan_gpu_wake_processes
from .telemetry import TelemetryReader
from .thermal_limits import ThermalLimitsController

SYSTEM_SOCKET_PATH = "/run/helion/heliond.sock"

VALID_LANGUAGES = ("en", "es", "fr", "de", "ja", "zh", "pt", "ko", "pl", "ru")
VALID_THEMES = ("obsidian-solar", "cryo-valkyrie", "emerald-matrix", "aether-ultraviolet")
VALID_SKINS = ("aerospace", "afterburner", "holo-hud")
VALID_STARTUP_VIEWS = ("cockpit", "silicon", "overclock", "thermal", "chroma", "system", "drivers", "forge", "settings", "manual")

DEFAULT_SETTINGS: Dict[str, Any] = {
    "theme": "obsidian-solar",
    "skin": "aerospace",
    "language": "en",
    "poll_interval_ms": 1000,
    "temp_unit": "C",
    "animation_mode": "smooth",
    "startup_view": "cockpit",
    "gpu_sleep_guard": True,
    "toast_notifications": True,
    "auto_restore_profile": False,
    "minimize_to_tray": True,
    "start_minimized": False,
    "auto_check_updates": True,
}

COMMUNITY_PRESETS: Dict[str, Dict[str, Any]] = {
    "275hx_cool_daily": {
        "label": "275HX Cool Daily",
        "kind": "cpu",
        "pl1_w": 65.0,
        "pl2_w": 115.0,
        "cpu_max_temp_c": 85,
        "p_max_mhz": 5000,
        "epp": "balance_power",
    },
    "275hx_gaming_balanced": {
        "label": "275HX Gaming Balanced",
        "kind": "cpu",
        "pl1_w": 95.0,
        "pl2_w": 150.0,
        "pl4_w": 291.0,
        "cpu_max_temp_c": 88,
        "hwp_dynamic_boost": True,
        "epp": "balance_performance",
    },
    "275hx_max_bench": {
        "label": "275HX Max Benchmark",
        "kind": "cpu",
        "pl1_w": 145.0,
        "pl2_w": 190.0,
        "pl4_w": 320.0,
        "cpu_max_temp_c": 95,
        "hwp_dynamic_boost": True,
        "epp": "performance",
        "expert": True,
    },
    "rtx_uv_875": {
        "label": "RTX 5070 Ti Cool UV (875mV / 2650 MHz)",
        "kind": "gpu",
        "flatten_enabled": True,
        "flatten_mv": 875,
        "flatten_mhz": 2650,
        "core_offset_mhz": 250,
        "mem_offset_mhz": 1500,
        "power_limit_w": 115.0,
        "gpu_max_temp_c": 80,
    },
    "rtx_uv_925": {
        "label": "RTX 5070 Ti Balanced UV+OC (925mV / 2820 MHz)",
        "kind": "gpu",
        "flatten_enabled": True,
        "flatten_mv": 925,
        "flatten_mhz": 2820,
        "core_offset_mhz": 250,
        "mem_offset_mhz": 2000,
        "power_limit_w": 140.0,
        "gpu_max_temp_c": 83,
    },
    "rtx_max_oc": {
        "label": "RTX 5070 Ti Max OC (+275 / +2000 MHz)",
        "kind": "gpu",
        "flatten_enabled": False,
        "core_offset_mhz": 275,
        "mem_offset_mhz": 2000,
        "power_limit_w": 140.0,
        "gpu_max_temp_c": 86,
    },
}

OC_PRESET_SPECS: Dict[str, Dict[str, Any]] = {
    "stock": {
        "label": "Stock Safe",
        "expert": False,
        "cpu": {
            "pl1_w": 80.0,
            "pl2_w": 140.0,
            "pl4_w": 291.0,
            "tau_s": 28.0,
            "hwp_dynamic_boost": False,
            "min_perf_pct": 15,
            "max_perf_pct": 100,
            "p_min_mhz": 800,
            "p_max_mhz": 5400,
            "e_min_mhz": 800,
            "e_max_mhz": 4700,
            "turbo_boost": True,
        },
        "gpu": {"reset": True},
    },
    "daily_uv_boost": {
        "label": "Daily Boost",
        "expert": False,
        "cpu": {
            "pl1_w": 95.0,
            "pl2_w": 155.0,
            "pl4_w": 291.0,
            "tau_s": 56.0,
            "hwp_dynamic_boost": True,
            "min_perf_pct": 15,
            "max_perf_pct": 100,
            "turbo_boost": True,
        },
        "gpu": {"core_offset_mhz": 100, "mem_offset_mhz": 300},
    },
    "gaming_oc": {
        "label": "Gaming OC",
        "expert": False,
        "cpu": {
            "pl1_w": 125.0,
            "pl2_w": 175.0,
            "pl4_w": 300.0,
            "tau_s": 56.0,
            "hwp_dynamic_boost": True,
            "min_perf_pct": 25,
            "max_perf_pct": 100,
            "turbo_boost": True,
        },
        "gpu": {"core_offset_mhz": 175, "mem_offset_mhz": 750, "use_max_power": True},
    },
    "apex_bench": {
        "label": "Apex Benchmark",
        "expert": True,
        "cpu": {
            "pl1_w": 160.0,
            "pl2_w": 210.0,
            "pl4_w": 320.0,
            "tau_s": 128.0,
            "hwp_dynamic_boost": True,
            "min_perf_pct": 50,
            "max_perf_pct": 100,
            "turbo_boost": True,
        },
        "gpu": {"core_offset_mhz": 250, "mem_offset_mhz": 1200, "use_max_power": True, "persistence_mode": True},
    },
}


def default_user_socket_path() -> str:
    return f"/tmp/heliond-{os.getuid()}.sock"


def discover_active_socket() -> Optional[str]:
    """Return the first responsive heliond Unix domain socket path, or None."""
    env_sock = os.environ.get("HELION_SOCKET")
    candidates = [env_sock] if env_sock else [SYSTEM_SOCKET_PATH, default_user_socket_path()]
    for path in candidates:
        if not path or not os.path.exists(path):
            continue
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(0.4)
                s.connect(path)
                return path
        except OSError:
            continue
    return None


class HelionController:
    """Unified thread-safe controller shared by GTK4 UI, HTTP/Socket daemon, and CLI."""

    def __init__(self, config_dir: Optional[Path] = None) -> None:
        self._lock = threading.RLock()
        self.telemetry = TelemetryReader()
        self.driver = DriverBridge()
        self.silicon = SiliconController(self.telemetry.p_cores, self.telemetry.e_cores)
        self.nvml = NvmlOverclockController()
        self.msr = MsrOverclockController()
        self.igpu = IgpuController()
        self.thermal_limits = ThermalLimitsController(self.nvml)
        self.profiles = ProfileManager(config_dir=config_dir)
        self.rgb = RgbEngine(self.driver, metrics_cb=self._rgb_metrics)
        self.lab = HardwareLab(self.driver, self.rgb)
        self.driver_mgr = DriverManager(self.driver, self.rgb)
        self.firmware = FirmwareChecker()
        self.app_updater = AppUpdateChecker(current_version=__version__)
        self.system_hub = SystemHub(
            self.telemetry.p_cores,
            self.telemetry.e_cores,
            apply_game_boost_cb=self._apply_game_boost,
        )
        self.bench_stress = BenchStressEngine(
            nvml=self.nvml,
            read_cpu_metrics_cb=self._scanner_cpu_metrics,
        )
        self.fan_engine = FanCurveEngine(
            apply_pwm_cb=self._apply_curve_pwm,
            read_temps_cb=self._read_curve_temps,
        )
        self.oc_scanner = OcScanner(
            nvml=self.nvml,
            silicon=self.silicon,
            msr=self.msr,
            read_cpu_metrics_cb=self._scanner_cpu_metrics,
            persist_cb=self._persist_state,
            thermal_limits=self.thermal_limits,
            fan_boost_enter_cb=self._scan_enter_fan_boost,
            fan_boost_exit_cb=self._scan_exit_fan_boost,
        )

        # Persisted control state (authoritative when driver sysfs is absent)
        # Note: Untested MSR FIVR offsets are NEVER auto-applied on startup unless explicitly verified_boot_apply=True.
        saved = self.profiles.get_state()
        self._active_profile: str = str(saved.get("active_profile", "Balanced Daily"))
        self._active_oc_preset: str = str(saved.get("active_oc_preset", "stock"))
        self._fan_mode: str = str(saved.get("fan_mode", "auto"))
        self._manual_cpu_pwm: int = int(saved.get("manual_cpu_pwm", 50))
        self._manual_gpu_pwm: int = int(saved.get("manual_gpu_pwm", 50))
        self._toggles: Dict[str, Any] = {
            "thermal_profile": str(saved.get("thermal_profile", "balanced")),
            "lcd_override": bool(saved.get("lcd_override", False)),
            "boot_sound": bool(saved.get("boot_sound", True)),
            "battery_limiter": bool(saved.get("battery_limiter", False)),
            "battery_calibration": bool(saved.get("battery_calibration", False)),
            "usb_charging": bool(saved.get("usb_charging", False)),
            "turbo_boost": bool(saved.get("turbo_boost", True)),
        }
        self._settings: Dict[str, Any] = dict(DEFAULT_SETTINGS)
        if isinstance(saved.get("settings"), dict):
            self._merge_settings_in_memory(saved["settings"])
        self._core_targets: Dict[int, int] = {}
        if isinstance(saved.get("core_targets"), dict):
            for k_str, v in saved["core_targets"].items():
                try:
                    self._core_targets[int(k_str)] = int(v)
                except (ValueError, TypeError):
                    pass
        self.nvml.set_sleep_guard(bool(self._settings["gpu_sleep_guard"]))
        self.nvml.restore_vf_curve_state(saved.get("vf_curve"))
        self.thermal_limits.restore_state(saved.get("temp_limits"))

        # Restore saved fan curves if present
        saved_curves = saved.get("fan_curves")
        if isinstance(saved_curves, dict):
            hyst = saved_curves.get("hysteresis_c")
            for target in ("cpu", "gpu"):
                pts = saved_curves.get(target)
                if isinstance(pts, list) and len(pts) >= 2:
                    try:
                        self.fan_engine.set_curve(target, pts, hysteresis_c=hyst)
                    except HardwareAccessError:
                        pass

        # Restore saved RGB state (preview-safe, never raises)
        saved_rgb = saved.get("rgb")
        if isinstance(saved_rgb, dict):
            try:
                self.rgb.apply_config(
                    mode=saved_rgb.get("mode"),
                    brightness=saved_rgb.get("brightness"),
                    speed=saved_rgb.get("speed"),
                    direction=saved_rgb.get("direction"),
                    zones=saved_rgb.get("zones"),
                    reactive_source=saved_rgb.get("reactive_source"),
                )
            except HardwareAccessError:
                pass

        # Safe delayed boot restore: apply auto_restore_profile (thermal/turbo) and/or startup OC profile
        startup_oc = self.profiles.list_oc_profiles().get("startup_profile")
        if self._settings.get("auto_restore_profile") or startup_oc:
            t = threading.Thread(
                target=self._run_boot_restore,
                args=(bool(self._settings.get("auto_restore_profile")), startup_oc, dict(self._toggles)),
                name="helion-boot-restore",
                daemon=True,
            )
            t.start()

    def _run_boot_restore(self, restore_basic: bool, startup_oc: Optional[str], saved_toggles: Dict[str, Any]) -> None:
        import time

        time.sleep(1.5)
        if restore_basic:
            tp = saved_toggles.get("thermal_profile")
            if tp:
                try:
                    self.driver.set_thermal_profile(str(tp))
                except HardwareAccessError:
                    pass
            if "turbo_boost" in saved_toggles:
                try:
                    self.silicon.set_turbo_boost(bool(saved_toggles["turbo_boost"]))
                except HardwareAccessError:
                    pass
        if startup_oc:
            try:
                self._apply_saved_oc_profile(startup_oc)
            except Exception:
                pass

    def _scanner_cpu_metrics(self) -> Dict[str, Any]:
        cpu = self.telemetry.get_cpu_telemetry()
        return {
            "package_temp_c": cpu.get("package_temp_c"),
            "avg_freq_mhz": cpu.get("avg_freq_mhz"),
            "package_w": cpu.get("rapl", {}).get("package_w"),
        }

    def _rgb_metrics(self) -> Dict[str, Any]:
        cpu = self.telemetry.get_cpu_telemetry()
        gpu = self.telemetry.get_gpu_telemetry(skip_nvidia_smi=True)
        cores = cpu.get("cores", [])
        cluster_loads: List[float] = []
        if len(cores) >= 4:
            chunk = max(1, len(cores) // 4)
            for i in range(4):
                sl = cores[i * chunk : (i + 1) * chunk if i < 3 else len(cores)]
                cluster_loads.append(sum(c["usage_percent"] for c in sl) / max(1, len(sl)))
        return {
            "cpu_temp_c": cpu.get("package_temp_c"),
            "gpu_temp_c": gpu.get("dgpu", {}).get("temp_c"),
            "cpu_load_pct": cpu.get("usage_percent", 0.0),
            "cluster_loads": cluster_loads,
        }

    def _read_curve_temps(self) -> Tuple[Optional[float], Optional[float]]:
        cpu = self.telemetry.get_cpu_telemetry()
        gpu = self.telemetry.get_gpu_telemetry(skip_nvidia_smi=True)
        ec = self.driver.read_ec_temps()
        cpu_t = cpu.get("package_temp_c") or ec.get("cpu_c")
        gpu_t = gpu.get("dgpu", {}).get("temp_c") or ec.get("gpu_c")
        return cpu_t, gpu_t

    def _apply_curve_pwm(self, cpu_pwm: int, gpu_pwm: int) -> Tuple[bool, Optional[str]]:
        try:
            self.driver.set_fan_pwm(cpu_pwm, gpu_pwm)
            return True, None
        except HardwareAccessError as exc:
            return False, exc.message

    def _scan_enter_fan_boost(self) -> Dict[str, Any]:
        """Temporarily engage Turbo fans for Auto-OC Scan thermal headroom; return snapshot to restore."""
        with self._lock:
            live_mode = self.driver.read_fan_telemetry(self._fan_mode).get("mode") or self._fan_mode
            snap_mode = "curve" if (self._fan_mode == "curve" and self.fan_engine.is_active) else str(live_mode)
            snap: Dict[str, Any] = {
                "changed": False,
                "mode": snap_mode,
                "cpu_pwm": self._manual_cpu_pwm,
                "gpu_pwm": self._manual_gpu_pwm,
                "curve_was_active": self.fan_engine.is_active,
            }
            feats = self.driver.get_capabilities()
            if not feats.get("fan_control") or snap_mode == "turbo":
                return snap
            if self.fan_engine.is_active:
                self.fan_engine.stop()
            try:
                self.driver.set_fan_mode("turbo")
                self._fan_mode = "turbo"
                snap["changed"] = True
            except HardwareAccessError:
                if snap["curve_was_active"]:
                    self.fan_engine.start()
            return snap

    def _scan_exit_fan_boost(self, snap: Optional[Dict[str, Any]]) -> None:
        """Restore exact previous fan mode / manual PWMs / custom curve after Auto-OC Scan exits."""
        if not snap or not snap.get("changed"):
            return
        with self._lock:
            mode = str(snap.get("mode") or "auto")
            try:
                if mode == "manual":
                    cpu_p = int(snap.get("cpu_pwm", 50))
                    gpu_p = int(snap.get("gpu_pwm", 50))
                    self.driver.set_fan_pwm(cpu_p, gpu_p)
                    self._fan_mode = "manual"
                elif mode == "curve":
                    self._fan_mode = "curve"
                    self.fan_engine.start()
                elif mode in VALID_FAN_MODES:
                    self.driver.set_fan_mode(mode)
                    self._fan_mode = mode
            except HardwareAccessError:
                pass

    def _persist_state(self) -> None:
        rgb_blk = self.rgb.get_telemetry_block()
        self.profiles.update_state(
            {
                "active_profile": self._active_profile,
                "active_oc_preset": self._active_oc_preset,
                "thermal_profile": self._toggles["thermal_profile"],
                "fan_mode": self._fan_mode,
                "manual_cpu_pwm": self._manual_cpu_pwm,
                "manual_gpu_pwm": self._manual_gpu_pwm,
                "lcd_override": self._toggles["lcd_override"],
                "boot_sound": self._toggles["boot_sound"],
                "battery_limiter": self._toggles["battery_limiter"],
                "battery_calibration": self._toggles["battery_calibration"],
                "usb_charging": self._toggles["usb_charging"],
                "turbo_boost": self._toggles["turbo_boost"],
                "fan_curves": {
                    **self.fan_engine.get_curves(),
                    "hysteresis_c": self.fan_engine.hysteresis_c,
                },
                "rgb": {
                    "mode": rgb_blk["mode"],
                    "brightness": rgb_blk["brightness"],
                    "speed": rgb_blk["speed"],
                    "direction": rgb_blk["direction"],
                    "zones": rgb_blk["zones"],
                    "reactive_source": rgb_blk["reactive_source"],
                },
                "vf_curve": self.nvml.get_vf_curve(),
                "core_targets": {str(k): v for k, v in self._core_targets.items()},
                "temp_limits": {
                    "gpu_max_temp_c": self.thermal_limits.get_status()["gpu_max_temp_c"],
                    "gpu_temp_guard_enabled": self.thermal_limits.get_status()["gpu_temp_guard_enabled"],
                },
                "settings": dict(self._settings),
            }
        )

    def _merge_settings_in_memory(self, patch: Dict[str, Any]) -> None:
        if "theme" in patch and str(patch["theme"]) in VALID_THEMES:
            self._settings["theme"] = str(patch["theme"])
        if "skin" in patch and str(patch["skin"]) in VALID_SKINS:
            self._settings["skin"] = str(patch["skin"])
        if "language" in patch and str(patch["language"]) in VALID_LANGUAGES:
            self._settings["language"] = str(patch["language"])
        if "poll_interval_ms" in patch and patch["poll_interval_ms"] is not None:
            ms = int(patch["poll_interval_ms"])
            self._settings["poll_interval_ms"] = max(250, min(10000, ms))
        if "temp_unit" in patch and str(patch["temp_unit"]).upper() in ("C", "F"):
            self._settings["temp_unit"] = str(patch["temp_unit"]).upper()
        if "animation_mode" in patch and str(patch["animation_mode"]) in ("smooth", "eco", "reduced"):
            self._settings["animation_mode"] = str(patch["animation_mode"])
        if "startup_view" in patch and str(patch["startup_view"]) in VALID_STARTUP_VIEWS:
            self._settings["startup_view"] = str(patch["startup_view"])
        for bkey in ("gpu_sleep_guard", "toast_notifications", "auto_restore_profile", "minimize_to_tray", "start_minimized", "auto_check_updates"):
            if bkey in patch and patch[bkey] is not None:
                self._settings[bkey] = bool(patch[bkey])

    def get_settings(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._settings)

    def set_settings(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            if patch.get("reset"):
                self._settings = dict(DEFAULT_SETTINGS)
            else:
                self._merge_settings_in_memory(patch)
            self.nvml.set_sleep_guard(bool(self._settings["gpu_sleep_guard"]))
            self._persist_state()
            return dict(self._settings)

    def _current_toggles_block(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "thermal_profile": self.driver.read_thermal_profile(self._toggles["thermal_profile"]),
                "lcd_override": self.driver.read_toggle("lcd_override", self._toggles["lcd_override"]),
                "boot_sound": self.driver.read_toggle("boot_sound", self._toggles["boot_sound"]),
                "battery_limiter": self.driver.read_toggle("battery_limiter", self._toggles["battery_limiter"]),
                "battery_calibration": self.driver.read_toggle(
                    "battery_calibration", self._toggles["battery_calibration"]
                ),
                "usb_charging": self.driver.read_toggle("usb_charging", self._toggles["usb_charging"]),
                "turbo_boost": self._toggles["turbo_boost"],
            }

    def get_telemetry(self) -> Dict[str, Any]:
        """Return exact CONTRACT.md Section 3 Telemetry Snapshot."""
        drv_caps = self.driver.get_capabilities()
        driver_block = self.telemetry.check_driver_features(
            driver_backend=drv_caps["backend"],
            driver_features=drv_caps,
            rgb_hid_available=self.rgb.has_hid_controller(),
        )
        fans_live = self.driver.read_fan_telemetry(desired_mode=self._fan_mode)
        if not fans_live["telemetry_available"] and self._fan_mode == "manual":
            fans_live["cpu_pwm_pct"] = self._manual_cpu_pwm
            fans_live["gpu_pwm_pct"] = self._manual_gpu_pwm
        elif not fans_live["telemetry_available"] and self._fan_mode == "curve":
            c_pwm, g_pwm = self.fan_engine.get_computed_pwm()
            fans_live["cpu_pwm_pct"] = c_pwm
            fans_live["gpu_pwm_pct"] = g_pwm

        fans_block = {
            **fans_live,
            "curves": self.fan_engine.get_curves(),
        }
        toggles_block = self._current_toggles_block()
        rgb_block = self.rgb.get_telemetry_block()
        oc_block = self.get_overclock_block()
        return self.telemetry.collect_snapshot(
            driver_block=driver_block,
            fans_block=fans_block,
            toggles_block=toggles_block,
            rgb_block=rgb_block,
            overclock_block=oc_block,
            core_targets=dict(self._core_targets),
        )

    def get_overclock_block(self) -> Dict[str, Any]:
        """Build the unified `overclock` section shared by get_telemetry() and get_state()."""
        gpu_tel = self.nvml.get_telemetry()
        gpu_tel["wake_processes"] = scan_gpu_wake_processes()
        igpu_st = self.igpu.get_status()
        return {
            "gpu": gpu_tel,
            "igpu": igpu_st,
            "cpu": self.silicon.read_cpu_oc_telemetry(self.msr, self.igpu),
            "temp_limits": self.thermal_limits.get_status(),
            "presets": list(OC_PRESET_SPECS.keys()),
            "active_preset": self._active_oc_preset,
            "scan": self.oc_scanner.get_status(),
            "bench_stress": self.bench_stress.get_status(),
        }

    def get_capabilities(self) -> Dict[str, Any]:
        """Return hardware & driver capabilities for UI feature gating and CLI diagnostics."""
        drv_caps = self.driver.get_capabilities()
        driver_block = self.telemetry.check_driver_features(
            driver_backend=drv_caps["backend"],
            driver_features=drv_caps,
            rgb_hid_available=self.rgb.has_hid_controller(),
        )
        return {
            "daemon_version": __version__,
            "privileged": is_privileged(),
            "driver": driver_block,
            "driver_paths": {
                "sysfs_root": drv_caps["sysfs_root"],
                "hwmon_path": drv_caps["hwmon_path"],
            },
            "thermal_profiles": drv_caps["thermal_profile_choices"],
            "fan_modes": list(VALID_FAN_MODES),
            "cpu": {
                "p_cores": self.telemetry.p_cores,
                "e_cores": self.telemetry.e_cores,
                "available_governors": self.silicon.get_available_governors(),
                "available_epps": self.silicon.get_available_epps(),
                "rapl_bounds": {
                    "pl1_min_w": 15.0,
                    "pl1_max_w": 125.0,
                    "pl1_expert_max_w": 175.0,
                    "pl2_min_w": 25.0,
                    "pl2_max_w": 190.0,
                    "pl2_expert_max_w": 220.0,
                    "pl4_min_w": 100.0,
                    "pl4_max_w": 320.0,
                    "tau_min_s": 1.0,
                    "tau_max_s": 128.0,
                },
            },
            "overclock": {
                "nvml_available": bool(self.nvml.get_telemetry().get("available")),
                "msr_status": self.msr.get_msr_status(),
                "presets": list(OC_PRESET_SPECS.keys()),
            },
            "rgb": {
                "wmi_available": bool(drv_caps["rgb_wmi"]),
                "hid_detected": self.rgb.has_hid_controller(),
                "hid_writable": self.rgb.has_writable_hid(),
                "hid_devices": self.rgb.scan_hid_devices(include_all=False),
            },
            "wmi_raw_query_available": bool(drv_caps["wmi_raw_query"]),
        }

    def get_state(self) -> Dict[str, Any]:
        """Return full control state, fan curves, RGB config, and built-in + custom profiles."""
        with self._lock:
            toggles = self._current_toggles_block()
            return {
                "active_profile": self._active_profile,
                "thermal_profile": toggles["thermal_profile"],
                "fan_mode": self._fan_mode,
                "manual_cpu_pwm": self._manual_cpu_pwm,
                "manual_gpu_pwm": self._manual_gpu_pwm,
                "fan_curves": self.fan_engine.get_curves(),
                "fan_hysteresis_c": self.fan_engine.hysteresis_c,
                "fan_emergency_active": self.fan_engine.emergency_active,
                "toggles": toggles,
                "rgb": self.rgb.get_telemetry_block(),
                "overclock": self.get_overclock_block(),
                "settings": dict(self._settings),
                "profiles": self.profiles.list_profiles(),
            }

    def dispatch_action(self, action: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Execute any CONTRACT.md Section 3 action safely with structured response."""
        p = params if isinstance(params, dict) else {}
        try:
            result = self._dispatch_inner(str(action).strip(), p)
            return {"ok": True, "result": result, "error": None}
        except HardwareAccessError as exc:
            return {"ok": False, "result": None, "error": exc.message, "error_detail": exc.to_dict()}
        except (ValueError, TypeError, KeyError) as exc:
            return {"ok": False, "result": None, "error": f"Invalid parameters for '{action}': {exc}"}
        except Exception as exc:
            return {"ok": False, "result": None, "error": f"Unexpected error in '{action}': {exc}"}

    def _dispatch_inner(self, action: str, p: Dict[str, Any]) -> Any:
        if action == "set_thermal_profile":
            profile = str(p["profile"])
            res = self.driver.set_thermal_profile(profile)
            with self._lock:
                self._toggles["thermal_profile"] = profile
                self._persist_state()
            return res

        if action == "set_fan_mode":
            mode = str(p["mode"]).strip().lower()
            if mode not in VALID_FAN_MODES:
                raise HardwareAccessError(
                    f"Invalid fan mode '{mode}'. Valid: {', '.join(VALID_FAN_MODES)}",
                    code="invalid_param",
                )
            cpu_pwm = int(p["cpu_pwm"]) if p.get("cpu_pwm") is not None else self._manual_cpu_pwm
            gpu_pwm = int(p["gpu_pwm"]) if p.get("gpu_pwm") is not None else self._manual_gpu_pwm

            if mode == "curve":
                with self._lock:
                    self._fan_mode = "curve"
                    self._persist_state()
                self.fan_engine.start()
                c_pwm, g_pwm = self.fan_engine.step_once()
                # Check if driver actually supports writing PWM
                drv_caps = self.driver.get_capabilities()
                return {
                    "mode": "curve",
                    "computed_cpu_pwm": c_pwm,
                    "computed_gpu_pwm": g_pwm,
                    "driver_applied": bool(drv_caps.get("fan_control")),
                }

            self.fan_engine.stop()
            res = self.driver.set_fan_mode(mode, cpu_pwm=cpu_pwm, gpu_pwm=gpu_pwm)
            with self._lock:
                self._fan_mode = mode
                if mode == "manual":
                    self._manual_cpu_pwm = max(0, min(100, cpu_pwm))
                    self._manual_gpu_pwm = max(0, min(100, gpu_pwm))
                self._persist_state()
            return res

        if action == "set_fan_curve":
            target = str(p["target"]).strip().lower()
            points = p["points"]
            hyst = p.get("hysteresis_c")
            res = self.fan_engine.set_curve(target, points, hysteresis_c=hyst)
            with self._lock:
                self._persist_state()
            return res

        if action == "set_toggle":
            key = str(p["key"]).strip()
            value = bool(p["value"])
            if key == "turbo_boost":
                res = self.silicon.set_turbo_boost(value)
            else:
                res = self.driver.set_toggle(key, value)
            with self._lock:
                self._toggles[key] = value
                self._persist_state()
            return res

        if action == "set_rgb":
            res = self.rgb.apply_config(
                mode=p.get("mode"),
                brightness=p.get("brightness"),
                speed=p.get("speed"),
                direction=p.get("direction"),
                zones=p.get("zones"),
                reactive_source=p.get("reactive_source"),
            )
            with self._lock:
                self._persist_state()
            return res

        if action == "set_cpu_policy":
            return self.silicon.set_cpu_policy(
                governor=p.get("governor"),
                epp=p.get("epp"),
                p_max_mhz=p.get("p_max_mhz"),
                e_max_mhz=p.get("e_max_mhz"),
            )

        if action == "set_core_online":
            return self.silicon.set_core_online(int(p["core_id"]), bool(p["online"]))

        if action == "set_core_clock":
            res = self.silicon.set_core_clock(
                int(p["core_id"]),
                min_mhz=p.get("min_mhz"),
                max_mhz=p.get("max_mhz"),
                msr=self.msr,
            )
            with self._lock:
                self._core_targets[int(p["core_id"])] = int(res["target_max_mhz"])
                self._persist_state()
            return res

        if action == "reset_core_clocks":
            res = self.silicon.reset_core_clocks()
            with self._lock:
                self._core_targets.clear()
                self._persist_state()
            return res

        if action == "set_rapl":
            return self.silicon.set_rapl(
                pl1_w=p.get("pl1_w"),
                pl2_w=p.get("pl2_w"),
                tau_s=p.get("tau_s"),
            )

        if action == "set_gpu_pm":
            return self.silicon.set_gpu_pm(
                str(p["control"]),
                power_limit_w=p.get("power_limit_w"),
            )

        if action == "save_profile":
            name = str(p["name"])
            snap = self.get_telemetry()
            cfg = {
                "description": str(p.get("description", "User custom hardware profile")),
                "thermal_profile": snap["toggles"]["thermal_profile"],
                "fan_mode": self._fan_mode,
                "fan_curves": {
                    **self.fan_engine.get_curves(),
                    "hysteresis_c": self.fan_engine.hysteresis_c,
                },
                "cpu_policy": {
                    "governor": snap["cpu"]["governor"],
                    "epp": snap["cpu"]["epp"],
                    "p_max_mhz": int(
                        max((c["max_mhz"] for c in snap["cpu"]["cores"] if c["kind"] == "P"), default=5400)
                    ),
                    "e_max_mhz": int(
                        max((c["max_mhz"] for c in snap["cpu"]["cores"] if c["kind"] == "E"), default=4700)
                    ),
                    "turbo_boost": bool(snap["cpu"]["turbo_enabled"]),
                },
                "rapl": {
                    "pl1_w": snap["cpu"]["rapl"]["pl1_w"] or 65.0,
                    "pl2_w": snap["cpu"]["rapl"]["pl2_w"] or 135.0,
                    "tau_s": snap["cpu"]["rapl"]["tau_s"] or 28.0,
                },
                "gpu_pm": "auto",
                "rgb": {
                    "mode": snap["rgb"]["mode"],
                    "brightness": snap["rgb"]["brightness"],
                    "speed": snap["rgb"]["speed"],
                    "direction": snap["rgb"]["direction"],
                    "zones": snap["rgb"]["zones"],
                    "reactive_source": snap["rgb"]["reactive_source"],
                },
            }
            return self.profiles.save_profile(name, cfg)

        if action == "load_profile":
            req_name = str(p["name"])
            resolved = self.profiles.resolve_profile_name(req_name)
            if not resolved:
                raise HardwareAccessError(f"Profile '{req_name}' not found.", code="not_found")
            prof = self.profiles.get_profile(resolved)
            assert prof is not None
            return self._apply_profile(resolved, prof)

        if action == "delete_profile":
            return self.profiles.delete_profile(str(p["name"]))

        if action == "get_hardware_lab":
            return self.lab.get_full_lab_report()

        if action == "wmi_raw_query":
            return self.lab.wmi_raw_query(
                str(p["method_id"]),
                str(p["arg"]),
                confirm=bool(p.get("confirm", False)),
            )

        if action == "export_snapshot":
            return self.lab.export_snapshot(
                telemetry=self.get_telemetry(),
                capabilities=self.get_capabilities(),
                state=self.get_state(),
            )

        if action == "set_gpu_oc":
            return self.nvml.set_gpu_oc(
                core_offset_mhz=p.get("core_offset_mhz"),
                mem_offset_mhz=p.get("mem_offset_mhz"),
                power_limit_w=p.get("power_limit_w"),
                locked_gpu_min_mhz=p.get("locked_gpu_min_mhz"),
                locked_gpu_max_mhz=p.get("locked_gpu_max_mhz"),
                locked_mem_min_mhz=p.get("locked_mem_min_mhz"),
                locked_mem_max_mhz=p.get("locked_mem_max_mhz"),
                persistence_mode=p.get("persistence_mode"),
                expert=bool(p.get("expert", False)),
            )

        if action == "reset_gpu_oc":
            return self.nvml.reset_gpu_oc()

        if action == "set_cpu_oc":
            return self.silicon.set_cpu_oc(
                pl1_w=p.get("pl1_w"),
                pl2_w=p.get("pl2_w"),
                pl4_w=p.get("pl4_w"),
                tau_s=p.get("tau_s"),
                hwp_dynamic_boost=p.get("hwp_dynamic_boost"),
                min_perf_pct=p.get("min_perf_pct"),
                max_perf_pct=p.get("max_perf_pct"),
                p_min_mhz=p.get("p_min_mhz"),
                p_max_mhz=p.get("p_max_mhz"),
                e_min_mhz=p.get("e_min_mhz"),
                e_max_mhz=p.get("e_max_mhz"),
                turbo_boost=p.get("turbo_boost"),
                expert=bool(p.get("expert", False)),
            )

        if action == "set_cpu_voltage":
            return self.msr.set_voltage_offsets(
                p_core_mv=p.get("p_core_mv"),
                igpu_mv=p.get("igpu_mv"),
                ring_cache_mv=p.get("ring_cache_mv"),
                system_agent_mv=p.get("system_agent_mv"),
                e_core_mv=p.get("e_core_mv"),
                confirm=bool(p.get("confirm", False)),
                verified_boot_apply=p.get("verified_boot_apply"),
            )

        if action == "set_oc_preset":
            preset = str(p.get("preset", "")).strip().lower()
            if preset not in OC_PRESET_SPECS:
                raise HardwareAccessError(
                    f"Unknown OC preset '{preset}'. Valid: {', '.join(OC_PRESET_SPECS.keys())}",
                    code="invalid_param",
                )
            return self._apply_oc_preset(preset)

        if action == "reset_all_oc":
            return self._reset_all_oc()

        if action == "msr_raw_rw":
            return self.msr.raw_msr_rw(
                cpu_id=int(p.get("cpu_id", 0)),
                reg_hex=str(p["reg_hex"]),
                value_hex=p.get("value_hex"),
                confirm=bool(p.get("confirm", False)),
            )

        if action == "wake_gpu":
            return self.nvml.wake_gpu()

        if action == "set_cpu_ratios":
            return self.msr.set_cpu_ratios(
                p_core_max_ratio=p.get("p_core_max_ratio"),
                p_core_all_ratio=p.get("p_core_all_ratio"),
                e_core_max_ratio=p.get("e_core_max_ratio"),
                e_core_all_ratio=p.get("e_core_all_ratio"),
                confirm=bool(p.get("confirm", False)),
            )

        if action == "start_oc_scan":
            return self.oc_scanner.start_scan(p)

        if action == "abort_oc_scan":
            return self.oc_scanner.abort_scan()

        if action == "get_oc_scan_status":
            return self.oc_scanner.get_status()

        if action == "apply_oc_scan_result":
            return self.oc_scanner.apply_verified_result()

        if action == "set_temp_limits":
            res = self.thermal_limits.set_temp_limits(
                cpu_max_temp_c=p.get("cpu_max_temp_c"),
                gpu_max_temp_c=p.get("gpu_max_temp_c"),
                gpu_temp_guard_enabled=p.get("gpu_temp_guard_enabled"),
            )
            with self._lock:
                self._persist_state()
            return res

        if action == "set_gpu_vf_curve":
            res = self.nvml.set_vf_curve(
                points=p.get("points"),
                offset_mhz=p.get("offset_mhz"),
                flatten_enabled=bool(p.get("flatten_enabled", False)),
                flatten_mv=p.get("flatten_mv"),
                flatten_mhz=p.get("flatten_mhz"),
                expert=bool(p.get("expert", False)),
            )
            with self._lock:
                self._persist_state()
            return res

        if action == "reset_gpu_vf_curve":
            res = self.nvml.reset_vf_curve()
            with self._lock:
                self._persist_state()
            return res

        if action == "get_driver_status":
            return self.driver_mgr.get_driver_status()

        if action == "start_driver_job":
            return self.driver_mgr.start_job(
                str(p.get("job", "")),
                confirm=bool(p.get("confirm", False)),
                mok_code=p.get("mok_code"),
            )

        if action == "get_driver_job_status":
            return self.driver_mgr.get_job_status()

        if action == "cancel_driver_job":
            return self.driver_mgr.cancel_job()

        if action == "get_settings":
            return self.get_settings()

        if action == "set_settings":
            return self.set_settings(p)

        if action == "get_system_hub":
            psys_w = self.telemetry._read_rapl().get("psys_w")
            return self.system_hub.get_snapshot(psys_w=psys_w)

        if action == "process_action":
            return self.system_hub.process_action(int(p["pid"]), str(p["op"]))

        if action == "set_audio":
            return self.system_hub.set_audio(
                volume_pct=p.get("volume_pct"),
                muted=p.get("muted"),
                mic_muted=p.get("mic_muted"),
                sink_name=p.get("sink_name"),
            )

        if action == "set_display":
            return self.system_hub.set_display(
                brightness_pct=p.get("brightness_pct"),
                connector=p.get("connector"),
                refresh_hz=p.get("refresh_hz"),
            )

        if action == "set_game_boost":
            return self.system_hub.set_game_boost(bool(p.get("enabled", False)))

        if action == "apply_community_preset":
            return self._apply_community_preset(str(p.get("preset", "")).strip().lower())

        if action == "check_firmware_updates":
            return self.firmware.check_updates(refresh_lvfs=bool(p.get("refresh_lvfs", False)))

        if action == "check_app_update":
            return self.app_updater.check_for_updates()

        if action == "list_oc_profiles":
            data = self.profiles.list_oc_profiles()
            data["active_oc_profile"] = self._active_oc_preset
            return data

        if action == "save_oc_profile":
            return self._save_current_oc_profile(
                name=str(p.get("name", "")),
                description=str(p.get("description", "")),
                run_on_startup=bool(p.get("run_on_startup", False)),
            )

        if action == "load_oc_profile":
            return self._apply_saved_oc_profile(str(p.get("name", "")))

        if action == "delete_oc_profile":
            res = self.profiles.delete_oc_profile(str(p.get("name", "")))
            if self._active_oc_preset == res.get("deleted"):
                with self._lock:
                    self._active_oc_preset = "custom"
                    self._persist_state()
            return res

        if action == "set_startup_oc_profile":
            raw_name = p.get("name")
            return self.profiles.set_startup_oc_profile(str(raw_name) if raw_name else None)

        if action == "get_bug_report_preview":
            return get_bug_report_preview(self)

        if action == "submit_bug_report":
            return submit_bug_report(
                title=str(p.get("title", "")),
                category=str(p.get("category", "bug")),
                description=str(p.get("description", "")),
                contact=str(p.get("contact", "")),
                attach_diagnostics=bool(p.get("attach_diagnostics", True)),
                controller=self,
            )

        if action == "set_igpu_oc":
            return self.igpu.set_igpu_oc(
                min_mhz=p.get("min_mhz"),
                max_mhz=p.get("max_mhz"),
                boost_mhz=p.get("boost_mhz"),
            )

        if action == "set_uncore_oc":
            return self.msr.set_uncore_oc(
                ring_min_ratio=p.get("ring_min_ratio"),
                ring_max_ratio=p.get("ring_max_ratio"),
                ring_mv=p.get("ring_mv"),
                sa_mv=p.get("sa_mv"),
                igpu_mv=p.get("igpu_mv"),
                confirm=bool(p.get("confirm", False)),
            )

        if action == "start_bench_stress":
            if self.oc_scanner.get_status().get("running"):
                raise HardwareAccessError("Cannot start benchmark/stress while Auto-OC scan is running.", code="scan_busy")
            return self.bench_stress.start(p)

        if action == "stop_bench_stress":
            return self.bench_stress.stop()

        if action == "get_bench_stress_status":
            return self.bench_stress.get_status()

        if action == "reboot_to_uefi":
            if not bool(p.get("confirm", False)):
                raise HardwareAccessError(
                    "Reboot to UEFI BIOS Setup requires explicit confirm=true.",
                    code="confirmation_required",
                )
            if not is_privileged():
                raise HardwareAccessError(
                    "Rebooting into UEFI firmware setup requires root / privileged heliond service.",
                    code="requires_root",
                    hint="Ensure heliond.service is active (`sudo systemctl start heliond`).",
                )
            proc = subprocess.run(
                ["systemctl", "reboot", "--firmware-setup"],
                capture_output=True,
                text=True,
                timeout=5.0,
                check=False,
            )
            if proc.returncode != 0:
                raise HardwareAccessError(
                    f"systemctl reboot --firmware-setup failed: {(proc.stderr or proc.stdout).strip()}",
                    code="reboot_failed",
                )
            return {"rebooting": True, "target": "uefi_firmware_setup"}

        raise HardwareAccessError(f"Unknown action '{action}'", code="unknown_action")

    def _apply_game_boost(self, enabled: bool, prev_state: Dict[str, Any]) -> Dict[str, Any]:
        warnings: List[str] = []
        tweaks: List[str] = []
        new_state = dict(prev_state)

        if enabled:
            cur_cpu = self.telemetry.get_cpu_telemetry()
            cur_oc = self.silicon.read_cpu_oc_telemetry(self.msr)
            if not prev_state.get("enabled"):
                new_state["previous_profile"] = self.driver.read_thermal_profile(self._toggles["thermal_profile"])
                new_state["previous_epp"] = cur_cpu.get("epp", "balance_performance")
                new_state["previous_hwp_boost"] = bool(cur_oc.get("hwp_dynamic_boost", False))

            # 1. EC Thermal Profile -> performance
            try:
                self.driver.set_thermal_profile("performance")
                self._toggles["thermal_profile"] = "performance"
                tweaks.append("EC Profile: Performance")
            except HardwareAccessError as exc:
                warnings.append(f"thermal_profile: {exc.message}")

            # 2. CPU EPP -> performance
            try:
                self.silicon.set_cpu_policy(epp="performance")
                tweaks.append("CPU HWP EPP: Performance")
            except HardwareAccessError as exc:
                warnings.append(f"cpu_epp: {exc.message}")

            # 3. HWP Dynamic Boost -> ON
            try:
                self.silicon.set_pstate_controls(hwp_dynamic_boost=True)
                tweaks.append("Intel HWP Dynamic Boost: ON")
            except HardwareAccessError as exc:
                warnings.append(f"hwp_dynamic_boost: {exc.message}")

            new_state["enabled"] = True
            new_state["active_tweaks"] = tweaks
        else:
            prev_prof = prev_state.get("previous_profile") or "balanced"
            prev_epp = prev_state.get("previous_epp") or "balance_performance"
            prev_hwp = bool(prev_state.get("previous_hwp_boost", False))

            try:
                self.driver.set_thermal_profile(prev_prof)
                self._toggles["thermal_profile"] = prev_prof
            except HardwareAccessError as exc:
                warnings.append(f"restore_profile: {exc.message}")
            try:
                self.silicon.set_cpu_policy(epp=prev_epp)
            except HardwareAccessError as exc:
                warnings.append(f"restore_epp: {exc.message}")
            try:
                self.silicon.set_pstate_controls(hwp_dynamic_boost=prev_hwp)
            except HardwareAccessError as exc:
                warnings.append(f"restore_hwp: {exc.message}")

            new_state["enabled"] = False
            new_state["active_tweaks"] = []

        with self._lock:
            self._persist_state()
        return {"game_boost": new_state, "warnings": warnings, "partial": len(warnings) > 0}

    def _apply_community_preset(self, preset: str) -> Dict[str, Any]:
        if preset not in COMMUNITY_PRESETS:
            raise HardwareAccessError(
                f"Unknown community preset '{preset}'. Allowed: {', '.join(COMMUNITY_PRESETS.keys())}",
                code="invalid_param",
            )
        spec = COMMUNITY_PRESETS[preset]
        applied: Dict[str, Any] = {}
        warnings: List[str] = []

        if spec["kind"] == "cpu":
            expert = bool(spec.get("expert", False))
            try:
                applied["cpu_oc"] = self.silicon.set_cpu_oc(
                    pl1_w=spec.get("pl1_w"),
                    pl2_w=spec.get("pl2_w"),
                    pl4_w=spec.get("pl4_w"),
                    hwp_dynamic_boost=spec.get("hwp_dynamic_boost"),
                    p_max_mhz=spec.get("p_max_mhz"),
                    expert=expert,
                )
            except HardwareAccessError as exc:
                warnings.append(f"cpu_oc: {exc.message}")

            if spec.get("epp"):
                try:
                    applied["epp"] = self.silicon.set_cpu_policy(epp=spec["epp"])
                except HardwareAccessError as exc:
                    warnings.append(f"epp: {exc.message}")

            if spec.get("cpu_max_temp_c") is not None:
                try:
                    applied["temp_limits"] = self.thermal_limits.set_temp_limits(
                        cpu_max_temp_c=int(spec["cpu_max_temp_c"])
                    )
                except HardwareAccessError as exc:
                    warnings.append(f"cpu_max_temp_c: {exc.message}")

        elif spec["kind"] == "gpu":
            flatten_on = bool(spec.get("flatten_enabled", False))
            f_mv = spec.get("flatten_mv")
            f_mhz = spec.get("flatten_mhz")
            core_off = int(spec.get("core_offset_mhz", 0))
            mem_off = int(spec.get("mem_offset_mhz", 0))
            pl_w = spec.get("power_limit_w")

            if flatten_on and f_mv and f_mhz:
                pts = [
                    [mv, min(int(f_mhz), mhz + core_off) if mv >= int(f_mv) else (mhz + core_off)]
                    for mv, mhz in FACTORY_VF_POINTS
                ]
                try:
                    applied["vf_curve"] = self.nvml.set_vf_curve(
                        points=pts,
                        offset_mhz=core_off,
                        flatten_enabled=True,
                        flatten_mv=int(f_mv),
                        flatten_mhz=int(f_mhz),
                        expert=False,
                    )
                except HardwareAccessError as exc:
                    warnings.append(f"vf_curve: {exc.message}")

            try:
                applied["gpu_oc"] = self.nvml.set_gpu_oc(
                    core_offset_mhz=None if flatten_on else core_off,
                    mem_offset_mhz=mem_off,
                    power_limit_w=pl_w,
                    locked_gpu_min_mhz=None if flatten_on else 0,
                    locked_gpu_max_mhz=None if flatten_on else 0,
                    expert=False,
                )
            except HardwareAccessError as exc:
                warnings.append(f"gpu_oc: {exc.message}")

            if spec.get("gpu_max_temp_c") is not None:
                try:
                    applied["temp_limits"] = self.thermal_limits.set_temp_limits(
                        gpu_max_temp_c=int(spec["gpu_max_temp_c"]),
                        gpu_temp_guard_enabled=True,
                    )
                except HardwareAccessError as exc:
                    warnings.append(f"gpu_max_temp_c: {exc.message}")

        with self._lock:
            self._persist_state()

        return {
            "preset": preset,
            "label": spec["label"],
            "applied": applied,
            "warnings": warnings,
            "partial": len(warnings) > 0,
            "overclock": self.get_overclock_block(),
        }

    def _apply_oc_preset(self, preset: str) -> Dict[str, Any]:
        spec = OC_PRESET_SPECS[preset]
        expert = bool(spec.get("expert", False))
        applied: Dict[str, Any] = {}
        warnings: List[str] = []

        cpu_cfg = spec.get("cpu", {})
        if cpu_cfg:
            try:
                applied["cpu"] = self.silicon.set_cpu_oc(**cpu_cfg, expert=expert)
            except HardwareAccessError as exc:
                warnings.append(f"cpu: {exc.message}")

        gpu_cfg = spec.get("gpu", {})
        if gpu_cfg:
            try:
                if gpu_cfg.get("reset"):
                    applied["gpu"] = self.nvml.reset_gpu_oc()
                else:
                    gpu_tel = self.nvml.get_telemetry()
                    pl_w = gpu_tel.get("power_max_w") if gpu_cfg.get("use_max_power") else None
                    applied["gpu"] = self.nvml.set_gpu_oc(
                        core_offset_mhz=gpu_cfg.get("core_offset_mhz"),
                        mem_offset_mhz=gpu_cfg.get("mem_offset_mhz"),
                        power_limit_w=pl_w,
                        persistence_mode=gpu_cfg.get("persistence_mode"),
                        expert=expert,
                    )
            except HardwareAccessError as exc:
                warnings.append(f"gpu: {exc.message}")

        with self._lock:
            self._active_oc_preset = preset
            self._persist_state()

        return {
            "preset": preset,
            "applied": applied,
            "warnings": warnings,
            "partial": len(warnings) > 0,
            "overclock": self.get_overclock_block(),
        }

    def _reset_all_oc(self) -> Dict[str, Any]:
        """Reset CPU power/P-state limits, GPU NVML OC, and (if unlocked) FIVR voltage offsets to 0."""
        applied: Dict[str, Any] = {}
        warnings: List[str] = []

        try:
            applied["cpu"] = self.silicon.set_cpu_oc(**OC_PRESET_SPECS["stock"]["cpu"], expert=False)
        except HardwareAccessError as exc:
            warnings.append(f"cpu: {exc.message}")

        try:
            applied["gpu"] = self.nvml.reset_gpu_oc()
        except HardwareAccessError as exc:
            warnings.append(f"gpu: {exc.message}")

        msr_st = self.msr.get_msr_status()
        if msr_st.get("can_write"):
            try:
                applied["voltage"] = self.msr.set_voltage_offsets(
                    p_core_mv=0.0,
                    igpu_mv=0.0,
                    ring_cache_mv=0.0,
                    system_agent_mv=0.0,
                    e_core_mv=0.0,
                    confirm=True,
                )
            except HardwareAccessError as exc:
                warnings.append(f"voltage: {exc.message}")

        with self._lock:
            self._active_oc_preset = "stock"
            self._persist_state()

        return {
            "reset": True,
            "applied": applied,
            "warnings": warnings,
            "partial": len(warnings) > 0,
            "overclock": self.get_overclock_block(),
        }

    def _save_current_oc_profile(self, name: str, description: str = "", run_on_startup: bool = False) -> Dict[str, Any]:
        oc = self.get_overclock_block()
        cpu = oc.get("cpu") or {}
        gpu = oc.get("gpu") or {}
        igpu = oc.get("igpu") or {}
        tl = oc.get("temp_limits") or {}
        cfg = {
            "description": description.strip()[:160],
            "cpu": {
                "pl1_w": cpu.get("pl1_w"),
                "pl2_w": cpu.get("pl2_w"),
                "pl4_w": cpu.get("pl4_w"),
                "tau_s": cpu.get("tau_s"),
                "hwp_dynamic_boost": bool(cpu.get("hwp_dynamic_boost", False)),
                "turbo_boost": bool(cpu.get("turbo_boost", True)),
                "min_perf_pct": cpu.get("min_perf_pct"),
                "max_perf_pct": cpu.get("max_perf_pct"),
                "p_min_mhz": cpu.get("p_min_mhz"),
                "p_max_mhz": cpu.get("p_max_mhz"),
                "e_min_mhz": cpu.get("e_min_mhz"),
                "e_max_mhz": cpu.get("e_max_mhz"),
                "core_targets": {str(k): int(v) for k, v in self._core_targets.items()},
            },
            "temp_limits": {
                "cpu_max_temp_c": tl.get("cpu_max_temp_c"),
                "gpu_max_temp_c": tl.get("gpu_max_temp_c"),
                "gpu_temp_guard_enabled": bool(tl.get("gpu_temp_guard_enabled", False)),
            },
            "gpu": {
                "core_offset_mhz": gpu.get("gpu_offset_mhz", 0),
                "mem_offset_mhz": gpu.get("mem_offset_mhz", 0),
                "power_limit_w": gpu.get("power_limit_w"),
                "locked_gpu_min_mhz": gpu.get("locked_gpu_min_mhz"),
                "locked_gpu_max_mhz": gpu.get("locked_gpu_max_mhz"),
                "locked_mem_min_mhz": gpu.get("locked_mem_min_mhz"),
                "locked_mem_max_mhz": gpu.get("locked_mem_max_mhz"),
                "persistence_mode": bool(gpu.get("persistence_mode", False)),
                "vf_curve": self.nvml.get_vf_curve(),
            },
            "igpu": {
                "min_mhz": igpu.get("min_mhz"),
                "max_mhz": igpu.get("max_mhz"),
                "boost_mhz": igpu.get("boost_mhz"),
            },
        }
        res = self.profiles.save_oc_profile(name, cfg, run_on_startup=run_on_startup)
        with self._lock:
            self._active_oc_preset = res["name"]
            self._persist_state()
        return res

    def _apply_saved_oc_profile(self, name: str) -> Dict[str, Any]:
        prof = self.profiles.get_oc_profile(name)
        if not prof:
            raise HardwareAccessError(f"Saved OC profile '{name}' not found.", code="not_found")
        applied: Dict[str, Any] = {}
        warnings: List[str] = []

        cpu_cfg = prof.get("cpu") or {}
        if isinstance(cpu_cfg, dict):
            if cpu_cfg.get("turbo_boost") is not None:
                try:
                    self.silicon.set_turbo_boost(bool(cpu_cfg["turbo_boost"]))
                    with self._lock:
                        self._toggles["turbo_boost"] = bool(cpu_cfg["turbo_boost"])
                    applied["turbo_boost"] = bool(cpu_cfg["turbo_boost"])
                except HardwareAccessError as exc:
                    warnings.append(f"turbo_boost: {exc.message}")
            cpu_oc_keys = {k: cpu_cfg[k] for k in ("pl1_w", "pl2_w", "pl4_w", "tau_s", "hwp_dynamic_boost", "min_perf_pct", "max_perf_pct", "p_min_mhz", "p_max_mhz", "e_min_mhz", "e_max_mhz") if cpu_cfg.get(k) is not None}
            if cpu_oc_keys:
                try:
                    applied["cpu_oc"] = self.silicon.set_cpu_oc(**cpu_oc_keys, expert=True)
                except HardwareAccessError as exc:
                    warnings.append(f"cpu_oc: {exc.message}")
            ct = cpu_cfg.get("core_targets")
            if isinstance(ct, dict) and ct:
                ct_applied = 0
                for cid_s, target_mhz in ct.items():
                    try:
                        cid = int(cid_s)
                        r = self.silicon.set_core_clock(cid, max_mhz=int(target_mhz), msr=self.msr)
                        with self._lock:
                            self._core_targets[cid] = int(r["target_max_mhz"])
                        ct_applied += 1
                    except Exception as exc:
                        warnings.append(f"core_{cid_s}: {exc}")
                if ct_applied:
                    applied["core_targets"] = ct_applied

        tl_cfg = prof.get("temp_limits") or {}
        if isinstance(tl_cfg, dict) and (tl_cfg.get("cpu_max_temp_c") is not None or tl_cfg.get("gpu_max_temp_c") is not None):
            try:
                applied["temp_limits"] = self.thermal_limits.set_temp_limits(
                    cpu_max_temp_c=tl_cfg.get("cpu_max_temp_c"),
                    gpu_max_temp_c=tl_cfg.get("gpu_max_temp_c"),
                    gpu_temp_guard_enabled=tl_cfg.get("gpu_temp_guard_enabled"),
                )
            except HardwareAccessError as exc:
                warnings.append(f"temp_limits: {exc.message}")

        igpu_cfg = prof.get("igpu") or {}
        if isinstance(igpu_cfg, dict) and any(igpu_cfg.get(k) is not None for k in ("min_mhz", "max_mhz", "boost_mhz")):
            try:
                applied["igpu"] = self.igpu.set_igpu_oc(
                    min_mhz=igpu_cfg.get("min_mhz"),
                    max_mhz=igpu_cfg.get("max_mhz"),
                    boost_mhz=igpu_cfg.get("boost_mhz"),
                )
            except HardwareAccessError as exc:
                warnings.append(f"igpu: {exc.message}")

        gpu_cfg = prof.get("gpu") or {}
        if isinstance(gpu_cfg, dict):
            vf = gpu_cfg.get("vf_curve")
            has_nondefault_gpu = bool(
                (gpu_cfg.get("core_offset_mhz") or 0) != 0
                or (gpu_cfg.get("mem_offset_mhz") or 0) != 0
                or gpu_cfg.get("locked_gpu_max_mhz") is not None
                or gpu_cfg.get("locked_mem_max_mhz") is not None
                or (isinstance(vf, dict) and (vf.get("flatten_enabled") or (vf.get("offset_mhz") or 0) != 0))
            )
            if has_nondefault_gpu:
                if isinstance(vf, dict) and vf.get("points"):
                    try:
                        applied["vf_curve"] = self.nvml.set_vf_curve(
                            points=vf.get("points"),
                            offset_mhz=vf.get("offset_mhz"),
                            flatten_enabled=bool(vf.get("flatten_enabled", False)),
                            flatten_mv=vf.get("flatten_mv"),
                            flatten_mhz=vf.get("flatten_mhz"),
                            expert=True,
                        )
                    except HardwareAccessError as exc:
                        warnings.append(f"vf_curve: {exc.message}")
                try:
                    applied["gpu_oc"] = self.nvml.set_gpu_oc(
                        core_offset_mhz=gpu_cfg.get("core_offset_mhz"),
                        mem_offset_mhz=gpu_cfg.get("mem_offset_mhz"),
                        power_limit_w=gpu_cfg.get("power_limit_w"),
                        locked_gpu_min_mhz=gpu_cfg.get("locked_gpu_min_mhz"),
                        locked_gpu_max_mhz=gpu_cfg.get("locked_gpu_max_mhz"),
                        locked_mem_min_mhz=gpu_cfg.get("locked_mem_min_mhz"),
                        locked_mem_max_mhz=gpu_cfg.get("locked_mem_max_mhz"),
                        persistence_mode=gpu_cfg.get("persistence_mode"),
                        expert=True,
                    )
                except HardwareAccessError as exc:
                    warnings.append(f"gpu_oc: {exc.message}")

        with self._lock:
            self._active_oc_preset = str(prof.get("name") or name)
            self._persist_state()

        return {
            "profile": self._active_oc_preset,
            "applied": applied,
            "warnings": warnings,
            "partial": len(warnings) > 0,
            "overclock": self.get_overclock_block(),
        }

    def _apply_profile(self, name: str, prof: Dict[str, Any]) -> Dict[str, Any]:
        """Apply every subsystem configured in a profile, recording per-step status & warnings."""
        applied: Dict[str, Any] = {}
        warnings: List[str] = []

        # 1. Fan curves first
        curves = prof.get("fan_curves")
        if isinstance(curves, dict):
            hyst = curves.get("hysteresis_c")
            for target in ("cpu", "gpu"):
                if target in curves:
                    try:
                        self.fan_engine.set_curve(target, curves[target], hysteresis_c=hyst)
                        applied[f"curve_{target}"] = True
                    except HardwareAccessError as exc:
                        warnings.append(f"fan_curve.{target}: {exc.message}")

        # 2. Thermal profile
        if "thermal_profile" in prof:
            try:
                self.driver.set_thermal_profile(prof["thermal_profile"])
                self._toggles["thermal_profile"] = prof["thermal_profile"]
                applied["thermal_profile"] = prof["thermal_profile"]
            except HardwareAccessError as exc:
                self._toggles["thermal_profile"] = prof["thermal_profile"]
                warnings.append(f"thermal_profile: {exc.message}")

        # 3. Fan mode
        if "fan_mode" in prof:
            fm = prof["fan_mode"]
            if fm == "curve":
                self._fan_mode = "curve"
                self.fan_engine.start()
                applied["fan_mode"] = "curve"
            else:
                self.fan_engine.stop()
                try:
                    self.driver.set_fan_mode(fm)
                    self._fan_mode = fm
                    applied["fan_mode"] = fm
                except HardwareAccessError as exc:
                    self._fan_mode = fm
                    warnings.append(f"fan_mode: {exc.message}")

        # 4. CPU policy + turbo
        cpu_pol = prof.get("cpu_policy")
        if isinstance(cpu_pol, dict):
            if "turbo_boost" in cpu_pol:
                try:
                    self.silicon.set_turbo_boost(bool(cpu_pol["turbo_boost"]))
                    applied["turbo_boost"] = bool(cpu_pol["turbo_boost"])
                except HardwareAccessError as exc:
                    warnings.append(f"turbo_boost: {exc.message}")
            try:
                res = self.silicon.set_cpu_policy(
                    governor=cpu_pol.get("governor"),
                    epp=cpu_pol.get("epp"),
                    p_max_mhz=cpu_pol.get("p_max_mhz"),
                    e_max_mhz=cpu_pol.get("e_max_mhz"),
                )
                applied["cpu_policy"] = res
            except HardwareAccessError as exc:
                warnings.append(f"cpu_policy: {exc.message}")

        # 5. RAPL power limits
        rapl = prof.get("rapl")
        if isinstance(rapl, dict):
            try:
                applied["rapl"] = self.silicon.set_rapl(
                    pl1_w=rapl.get("pl1_w"),
                    pl2_w=rapl.get("pl2_w"),
                    tau_s=rapl.get("tau_s"),
                )
            except HardwareAccessError as exc:
                warnings.append(f"rapl: {exc.message}")

        # 6. GPU PCIe PM
        if "gpu_pm" in prof:
            try:
                applied["gpu_pm"] = self.silicon.set_gpu_pm(str(prof["gpu_pm"]))
            except HardwareAccessError as exc:
                warnings.append(f"gpu_pm: {exc.message}")

        # 7. RGB lighting
        rgb = prof.get("rgb")
        if isinstance(rgb, dict):
            try:
                res = self.rgb.apply_config(
                    mode=rgb.get("mode"),
                    brightness=rgb.get("brightness"),
                    speed=rgb.get("speed"),
                    direction=rgb.get("direction"),
                    zones=rgb.get("zones"),
                    reactive_source=rgb.get("reactive_source"),
                )
                applied["rgb"] = res["backend"]
                if res.get("note"):
                    warnings.append(f"rgb: {res['note']}")
            except HardwareAccessError as exc:
                warnings.append(f"rgb: {exc.message}")

        with self._lock:
            self._active_profile = name
            self._persist_state()

        return {
            "profile": name,
            "applied": applied,
            "warnings": warnings,
            "partial": len(warnings) > 0,
        }

    def close(self) -> None:
        """Stop background fan curve, reactive RGB threads, active OC scan, bench/stress, temp guard, driver jobs, and NVML worker."""
        if self.oc_scanner.get_status().get("running"):
            self.oc_scanner.abort_scan()
        self.bench_stress.close()
        self.thermal_limits.close()
        self.driver_mgr.close()
        self.fan_engine.stop()
        self.rgb.stop()
        self.nvml.close()

    def __enter__(self) -> "HelionController":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()


class HelionClient:
    """Smart client: uses running heliond Unix socket if present, else local HelionController."""

    def __init__(self, socket_path: Optional[str] = None, force_local: bool = False) -> None:
        self._socket_path = None if force_local else (socket_path or discover_active_socket())
        self._local: Optional[HelionController] = None
        if self._socket_path is None:
            self._local = HelionController()

    @property
    def via_daemon(self) -> bool:
        return self._socket_path is not None

    @property
    def socket_path(self) -> Optional[str]:
        return self._socket_path

    def _rpc(self, method: str, params: Optional[Dict[str, Any]] = None) -> Any:
        assert self._socket_path is not None
        req = json.dumps({"method": method, "params": params or {}}) + "\n"
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(5.0)
            sock.connect(self._socket_path)
            sock.sendall(req.encode("utf-8"))
            chunks: List[bytes] = []
            while True:
                data = sock.recv(65536)
                if not data:
                    break
                chunks.append(data)
                if b"\n" in data:
                    break
        raw = b"".join(chunks).decode("utf-8", errors="replace").strip()
        resp = json.loads(raw)
        if isinstance(resp, dict) and "data" in resp and resp.get("ok") is True:
            return resp["data"]
        if isinstance(resp, dict) and "ok" in resp and method == "dispatch_action":
            return resp
        raise RuntimeError(resp.get("error", "Daemon RPC error") if isinstance(resp, dict) else "Invalid RPC reply")

    def get_telemetry(self) -> Dict[str, Any]:
        if self._socket_path:
            return self._rpc("get_telemetry")
        assert self._local is not None
        return self._local.get_telemetry()

    def get_capabilities(self) -> Dict[str, Any]:
        if self._socket_path:
            return self._rpc("get_capabilities")
        assert self._local is not None
        return self._local.get_capabilities()

    def get_state(self) -> Dict[str, Any]:
        if self._socket_path:
            return self._rpc("get_state")
        assert self._local is not None
        return self._local.get_state()

    def dispatch_action(self, action: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        if self._socket_path:
            return self._rpc("dispatch_action", {"action": action, "params": params or {}})
        assert self._local is not None
        return self._local.dispatch_action(action, params)

    def close(self) -> None:
        if self._local is not None:
            self._local.close()

    def __enter__(self) -> "HelionClient":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()
