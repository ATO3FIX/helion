"""Kernel driver sysfs bridge (helion_ec / linuwu_sense / acer_wmi) and custom fan curve engine."""

from __future__ import annotations

import math
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .sysfs_utils import (
    HardwareAccessError,
    is_writable,
    read_int,
    read_loaded_modules,
    read_text,
    write_text,
)

HELION_EC_PATH = Path("/sys/devices/platform/helion-ec")
LINUWU_MODULE_PATH = Path("/sys/module/linuwu_sense/drivers/platform:acer-wmi/acer-wmi/predator_sense")
ACER_WMI_PREDATOR_PATH = Path("/sys/devices/platform/acer-wmi/predator_sense")
ACER_WMI_BASE_PATH = Path("/sys/devices/platform/acer-wmi")
ACPI_PLATFORM_PROFILE = Path("/sys/firmware/acpi/platform_profile")
ACPI_PLATFORM_PROFILE_CHOICES = Path("/sys/firmware/acpi/platform_profile_choices")

VALID_THERMAL_PROFILES = ("quiet", "balanced", "performance", "turbo", "custom")
VALID_FAN_MODES = ("auto", "turbo", "manual", "curve")

DEFAULT_CPU_CURVE: List[List[int]] = [[40, 20], [55, 35], [70, 58], [82, 80], [92, 100]]
DEFAULT_GPU_CURVE: List[List[int]] = [[40, 20], [55, 38], [68, 60], [78, 82], [87, 100]]

# Hard thermal emergency override threshold (°C)
EMERGENCY_TEMP_C = 95.0


def _acpi_profile_for(helion_profile: str) -> str:
    return {
        "quiet": "quiet",
        "balanced": "balanced",
        "performance": "balanced-performance",
        "turbo": "performance",
        "custom": "balanced-performance",
    }.get(helion_profile, "balanced")


class FanCurveEngine:
    """Background PID/hysteresis custom fan curve controller with thermal safety override."""

    def __init__(
        self,
        apply_pwm_cb: Callable[[int, int], Tuple[bool, Optional[str]]],
        read_temps_cb: Callable[[], Tuple[Optional[float], Optional[float]]],
        poll_interval_s: float = 1.5,
    ) -> None:
        self._apply_pwm = apply_pwm_cb
        self._read_temps = read_temps_cb
        self._poll_interval = max(0.5, poll_interval_s)
        self._lock = threading.RLock()
        self._active = False
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self._curves: Dict[str, List[List[int]]] = {
            "cpu": [list(p) for p in DEFAULT_CPU_CURVE],
            "gpu": [list(p) for p in DEFAULT_GPU_CURVE],
        }
        self._hysteresis_c: float = 3.0
        self._last_pwm: Dict[str, int] = {"cpu": 30, "gpu": 30}
        self._peak_temp: Dict[str, float] = {"cpu": 0.0, "gpu": 0.0}
        self._emergency_active: bool = False
        self._last_error: Optional[str] = None

    @staticmethod
    def validate_points(points: List[List[int | float]]) -> List[List[int]]:
        """Validate, sort, and clamp fan curve [[temp_c, pwm_pct], ...] points."""
        if not isinstance(points, list) or len(points) < 2:
            raise HardwareAccessError(
                "Fan curve requires at least 2 [temp_c, pwm_pct] control points",
                code="invalid_curve",
            )
        cleaned: List[Tuple[int, int]] = []
        for pt in points:
            if not isinstance(pt, (list, tuple)) or len(pt) != 2:
                raise HardwareAccessError(
                    "Each fan curve point must be a [temp_c, pwm_pct] pair",
                    code="invalid_curve",
                )
            temp_c = max(20, min(100, int(round(float(pt[0])))))
            pwm_pct = max(0, min(100, int(round(float(pt[1])))))
            cleaned.append((temp_c, pwm_pct))
        cleaned.sort(key=lambda pair: pair[0])
        # Deduplicate same temperature keeping max PWM for safety
        dedup: Dict[int, int] = {}
        for t, p in cleaned:
            dedup[t] = max(dedup.get(t, 0), p)
        result = [[t, dedup[t]] for t in sorted(dedup.keys())]
        if len(result) < 2:
            raise HardwareAccessError(
                "Fan curve must contain at least 2 distinct temperature points",
                code="invalid_curve",
            )
        return result

    @staticmethod
    def interpolate(curve: List[List[int]], temp_c: float) -> int:
        """Piecewise linear interpolation across sorted [temp_c, pwm_pct] points."""
        if not curve:
            return 50
        if temp_c <= curve[0][0]:
            return int(curve[0][1])
        if temp_c >= curve[-1][0]:
            return int(curve[-1][1])
        for idx in range(len(curve) - 1):
            t0, p0 = curve[idx]
            t1, p1 = curve[idx + 1]
            if t0 <= temp_c <= t1:
                if t1 == t0:
                    return int(max(p0, p1))
                ratio = (temp_c - t0) / float(t1 - t0)
                return int(round(p0 + ratio * (p1 - p0)))
        return int(curve[-1][1])

    def set_curve(self, target: str, points: List[List[int | float]], hysteresis_c: Optional[float] = None) -> Dict[str, Any]:
        if target not in ("cpu", "gpu"):
            raise HardwareAccessError(f"Invalid fan curve target '{target}': expected 'cpu' or 'gpu'", code="invalid_param")
        validated = self.validate_points(points)
        with self._lock:
            self._curves[target] = validated
            if hysteresis_c is not None:
                self._hysteresis_c = max(0.0, min(15.0, float(hysteresis_c)))
            return {
                "target": target,
                "points": [list(p) for p in validated],
                "hysteresis_c": self._hysteresis_c,
            }

    def get_curves(self) -> Dict[str, List[List[int]]]:
        with self._lock:
            return {
                "cpu": [list(p) for p in self._curves["cpu"]],
                "gpu": [list(p) for p in self._curves["gpu"]],
            }

    @property
    def hysteresis_c(self) -> float:
        with self._lock:
            return self._hysteresis_c

    @property
    def is_active(self) -> bool:
        with self._lock:
            return self._active

    @property
    def emergency_active(self) -> bool:
        with self._lock:
            return self._emergency_active

    def get_computed_pwm(self) -> Tuple[int, int]:
        with self._lock:
            return self._last_pwm["cpu"], self._last_pwm["gpu"]

    def _compute_target(self, target: str, temp_c: Optional[float]) -> int:
        if temp_c is None:
            return self._last_pwm[target]
        if temp_c >= EMERGENCY_TEMP_C:
            self._peak_temp[target] = temp_c
            self._last_pwm[target] = 100
            return 100

        curve = self._curves[target]
        raw_pwm = self.interpolate(curve, temp_c)
        cur_pwm = self._last_pwm[target]

        if raw_pwm >= cur_pwm:
            # Always ramp up immediately to protect silicon
            self._peak_temp[target] = max(self._peak_temp[target], temp_c)
            self._last_pwm[target] = raw_pwm
        else:
            # Only ramp down once temperature drops below hysteresis threshold
            if temp_c <= (self._peak_temp[target] - self._hysteresis_c):
                # Smooth step down (max 8% per tick) to prevent audible oscillation
                new_pwm = max(raw_pwm, cur_pwm - 8)
                self._last_pwm[target] = new_pwm
                self._peak_temp[target] = temp_c
        return self._last_pwm[target]

    def step_once(self) -> Tuple[int, int]:
        cpu_temp, gpu_temp = self._read_temps()
        with self._lock:
            emergency = (cpu_temp is not None and cpu_temp >= EMERGENCY_TEMP_C) or (
                gpu_temp is not None and gpu_temp >= EMERGENCY_TEMP_C
            )
            self._emergency_active = emergency
            if emergency:
                cpu_pwm, gpu_pwm = 100, 100
                self._last_pwm["cpu"] = 100
                self._last_pwm["gpu"] = 100
            else:
                cpu_pwm = self._compute_target("cpu", cpu_temp)
                # If dGPU is suspended (None), softly couple GPU fan to a mild floor or CPU temp - 10
                eff_gpu_temp = gpu_temp if gpu_temp is not None else (max(30.0, cpu_temp - 12.0) if cpu_temp else None)
                gpu_pwm = self._compute_target("gpu", eff_gpu_temp)

        ok, err = self._apply_pwm(cpu_pwm, gpu_pwm)
        with self._lock:
            self._last_error = None if ok else err
        return cpu_pwm, gpu_pwm

    def start(self) -> None:
        with self._lock:
            self._active = True
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._run_loop, name="helion-fancurve", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._active = False
            self._stop_event.set()

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                active = self._active
            if not active:
                break
            try:
                self.step_once()
            except Exception as exc:
                with self._lock:
                    self._last_error = str(exc)
            self._stop_event.wait(self._poll_interval)


class DriverBridge:
    """Auto-detecting bridge for helion_ec -> linuwu_sense -> acer_wmi -> none."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.backend: str = "none"
        self.sysfs_root: Optional[Path] = None
        self.driver_version: str = "none"
        self.hwmon_path: Optional[Path] = None
        self.refresh_backend()

    def refresh_backend(self) -> str:
        """Detect the highest-priority active kernel driver backend."""
        with self._lock:
            mods = read_loaded_modules()

            if HELION_EC_PATH.is_dir():
                self.backend = "helion_ec"
                self.sysfs_root = HELION_EC_PATH
                self.driver_version = read_text(HELION_EC_PATH / "driver_version", "1.0.0") or "1.0.0"
            elif LINUWU_MODULE_PATH.is_dir() or ("linuwu_sense" in mods and ACER_WMI_PREDATOR_PATH.is_dir()):
                self.backend = "linuwu_sense"
                self.sysfs_root = LINUWU_MODULE_PATH if LINUWU_MODULE_PATH.is_dir() else ACER_WMI_PREDATOR_PATH
                self.driver_version = read_text("/sys/module/linuwu_sense/version", "linuwu_sense") or "linuwu_sense"
            elif ACER_WMI_PREDATOR_PATH.is_dir():
                self.backend = "acer_wmi"
                self.sysfs_root = ACER_WMI_PREDATOR_PATH
                self.driver_version = "acer-wmi-predator"
            elif ACER_WMI_BASE_PATH.is_dir() or "acer_wmi" in mods:
                self.backend = "acer_wmi"
                self.sysfs_root = ACER_WMI_BASE_PATH if ACER_WMI_BASE_PATH.is_dir() else None
                self.driver_version = "stock-acer-wmi"
            else:
                self.backend = "none"
                self.sysfs_root = None
                self.driver_version = "none"

            self.hwmon_path = self._find_ec_hwmon()
            return self.backend

    def _find_ec_hwmon(self) -> Optional[Path]:
        hwmon_root = Path("/sys/class/hwmon")
        if not hwmon_root.is_dir():
            return None
        preferred = ("helion_ec", "linuwu_sense", "acer", "acer_wmi", "predator_sense")
        found: Dict[str, Path] = {}
        for hdir in sorted(hwmon_root.iterdir()):
            name = (read_text(hdir / "name") or "").lower()
            if name in preferred:
                found[name] = hdir
        for p in preferred:
            if p in found:
                return found[p]
        return None

    def _node(self, *names: str) -> Optional[Path]:
        """Resolve the first existing sysfs node under sysfs_root."""
        if self.sysfs_root is None:
            return None
        for n in names:
            p = self.sysfs_root / n
            if p.exists():
                return p
        return None

    def _require_node(self, *names: str, feature_label: str) -> Path:
        self.refresh_backend()
        node = self._node(*names)
        if node is None:
            if self.backend in ("none", "acer_wmi"):
                raise HardwareAccessError(
                    f"{feature_label} requires the helion_ec kernel driver (current backend: '{self.backend}').",
                    code="driver_missing",
                    hint="Build and load driver/helion_ec.ko via packaging/install-fedora.sh (with MOK signing if Secure Boot is enabled).",
                )
            raise HardwareAccessError(
                f"{feature_label} sysfs node ({names[0]}) is not exposed by backend '{self.backend}'.",
                code="not_supported",
                hint="Update or reload helion_ec kernel module.",
            )
        return node

    def get_capabilities(self) -> Dict[str, Any]:
        """Inspect which driver features are present and writable right now."""
        self.refresh_backend()
        fan_node = self._node("fan_mode", "fan_speed")
        profile_node = self._node("thermal_profile") or (ACPI_PLATFORM_PROFILE if ACPI_PLATFORM_PROFILE.exists() else None)
        rgb_node = self._node("four_zone_rgb", "per_zone_rgb")
        bat_node = self._node("battery_limiter")
        wmi_raw_node = self._node("wmi_raw_query")

        return {
            "backend": self.backend,
            "version": self.driver_version,
            "sysfs_root": str(self.sysfs_root) if self.sysfs_root else None,
            "hwmon_path": str(self.hwmon_path) if self.hwmon_path else None,
            "fan_control": bool(fan_node is not None and is_writable(fan_node)),
            "fan_node_present": fan_node is not None,
            "thermal_profile": bool(profile_node is not None and is_writable(profile_node)),
            "thermal_profile_present": profile_node is not None,
            "rgb_wmi": bool(rgb_node is not None and is_writable(rgb_node)),
            "rgb_wmi_present": rgb_node is not None,
            "battery_limiter": bool(bat_node is not None and is_writable(bat_node)),
            "battery_limiter_present": bat_node is not None,
            "wmi_raw_query": bool(wmi_raw_node is not None and is_writable(wmi_raw_node)),
            "thermal_profile_choices": self.get_thermal_profile_choices(),
        }

    def get_thermal_profile_choices(self) -> List[str]:
        node = self._node("thermal_profile_choices")
        if node is not None:
            raw = read_text(node, "")
            if raw:
                return raw.split()
        if ACPI_PLATFORM_PROFILE_CHOICES.exists():
            raw = read_text(ACPI_PLATFORM_PROFILE_CHOICES, "")
            if raw:
                return raw.split()
        return list(VALID_THERMAL_PROFILES)

    def read_thermal_profile(self, fallback: str = "balanced") -> str:
        node = self._node("thermal_profile")
        if node is not None:
            val = read_text(node)
            if val:
                return val
        if ACPI_PLATFORM_PROFILE.exists():
            val = read_text(ACPI_PLATFORM_PROFILE)
            if val:
                return val
        return fallback

    def set_thermal_profile(self, profile: str) -> Dict[str, Any]:
        profile = profile.strip().lower()
        if profile not in VALID_THERMAL_PROFILES:
            raise HardwareAccessError(
                f"Invalid thermal profile '{profile}'. Valid: {', '.join(VALID_THERMAL_PROFILES)}",
                code="invalid_param",
            )
        node = self._node("thermal_profile")
        if node is not None:
            write_text(node, profile)
            return {"profile": profile, "backend": self.backend}
        if ACPI_PLATFORM_PROFILE.exists():
            acpi_val = _acpi_profile_for(profile)
            write_text(ACPI_PLATFORM_PROFILE, acpi_val)
            return {"profile": profile, "acpi_profile": acpi_val, "backend": "acpi_platform_profile"}
        # Trigger standard missing-driver error
        self._require_node("thermal_profile", feature_label="Thermal profile control")
        return {"profile": profile}

    def set_fan_mode(self, mode: str, cpu_pwm: Optional[int] = None, gpu_pwm: Optional[int] = None) -> Dict[str, Any]:
        mode = mode.strip().lower()
        if mode not in ("auto", "turbo", "manual"):
            raise HardwareAccessError(
                f"Invalid driver fan_mode '{mode}'. Expected auto|turbo|manual.",
                code="invalid_param",
            )
        node = self._require_node("fan_mode", feature_label="Fan control")
        write_text(node, mode)
        result: Dict[str, Any] = {"mode": mode, "backend": self.backend}
        if mode == "manual":
            if cpu_pwm is not None:
                c_val = max(0, min(100, int(cpu_pwm)))
                write_text(self._require_node("cpu_fan_pwm", feature_label="CPU fan PWM"), str(c_val))
                result["cpu_pwm"] = c_val
            if gpu_pwm is not None:
                g_val = max(0, min(100, int(gpu_pwm)))
                write_text(self._require_node("gpu_fan_pwm", feature_label="GPU fan PWM"), str(g_val))
                result["gpu_pwm"] = g_val
        return result

    def set_fan_pwm(self, cpu_pwm: int, gpu_pwm: int) -> None:
        c_val = max(0, min(100, int(cpu_pwm)))
        g_val = max(0, min(100, int(gpu_pwm)))
        c_node = self._require_node("cpu_fan_pwm", feature_label="CPU fan PWM")
        g_node = self._require_node("gpu_fan_pwm", feature_label="GPU fan PWM")
        # Ensure manual mode is active if supported
        fm_node = self._node("fan_mode")
        if fm_node is not None and read_text(fm_node) != "manual":
            write_text(fm_node, "manual")
        write_text(c_node, str(c_val))
        write_text(g_node, str(g_val))

    def read_fan_telemetry(self, desired_mode: str = "auto") -> Dict[str, Any]:
        """Read live CPU/GPU fan RPM & PWM from helion_ec / linuwu_sense hwmon & sysfs."""
        self.refresh_backend()
        cpu_rpm = 0
        gpu_rpm = 0
        cpu_pwm_pct = 0
        gpu_pwm_pct = 0
        telemetry_available = False

        if self.hwmon_path is not None and self.hwmon_path.is_dir():
            f1 = read_int(self.hwmon_path / "fan1_input")
            f2 = read_int(self.hwmon_path / "fan2_input")
            if f1 is not None or f2 is not None:
                telemetry_available = True
                cpu_rpm = f1 or 0
                gpu_rpm = f2 or 0
            p1 = read_int(self.hwmon_path / "pwm1")
            p2 = read_int(self.hwmon_path / "pwm2")
            if p1 is not None:
                cpu_pwm_pct = int(round((p1 / 255.0) * 100.0))
            if p2 is not None:
                gpu_pwm_pct = int(round((p2 / 255.0) * 100.0))

        # Prefer direct helion-ec sysfs percent if exposed
        c_node = self._node("cpu_fan_pwm")
        g_node = self._node("gpu_fan_pwm")
        if c_node is not None:
            v = read_int(c_node)
            if v is not None:
                cpu_pwm_pct = v
                telemetry_available = True
        if g_node is not None:
            v = read_int(g_node)
            if v is not None:
                gpu_pwm_pct = v
                telemetry_available = True

        mode = desired_mode
        if desired_mode != "curve":
            fm_node = self._node("fan_mode")
            if fm_node is not None:
                val = read_text(fm_node)
                if val in ("auto", "turbo", "manual"):
                    mode = val

        return {
            "mode": mode,
            "cpu_rpm": cpu_rpm,
            "gpu_rpm": gpu_rpm,
            "cpu_pwm_pct": cpu_pwm_pct,
            "gpu_pwm_pct": gpu_pwm_pct,
            "telemetry_available": telemetry_available,
        }

    def read_ec_temps(self) -> Dict[str, Optional[float]]:
        """Read EC-reported CPU/GPU/System temperatures from hwmon if available."""
        temps: Dict[str, Optional[float]] = {"cpu_c": None, "gpu_c": None, "system_c": None}
        if self.hwmon_path is None:
            return temps
        for key, fname in (("cpu_c", "temp1_input"), ("gpu_c", "temp2_input"), ("system_c", "temp3_input")):
            v = read_int(self.hwmon_path / fname)
            if v is not None and v > 0:
                temps[key] = round(v / 1000.0, 1)
        return temps

    def read_toggle(self, key: str, default: bool = False) -> bool:
        node = self._node(key)
        if node is None:
            return default
        val = read_int(node)
        return default if val is None else bool(val)

    def set_toggle(self, key: str, value: bool) -> Dict[str, Any]:
        allowed = ("battery_limiter", "battery_calibration", "usb_charging", "lcd_override", "boot_sound")
        if key not in allowed:
            raise HardwareAccessError(f"Unsupported EC toggle '{key}'", code="invalid_param")
        node = self._require_node(key, feature_label=f"Toggle '{key}'")
        write_text(node, "1" if value else "0")
        return {"key": key, "value": bool(value), "backend": self.backend}

    def write_four_zone_rgb(
        self,
        mode_id: int,
        speed: int,
        brightness: int,
        direction: int,
        r: int,
        g: int,
        b: int,
    ) -> None:
        node = self._require_node("four_zone_rgb", feature_label="WMI 4-zone RGB")
        payload = f"{int(mode_id)},{int(speed)},{int(brightness)},{int(direction)},{int(r)},{int(g)},{int(b)}"
        write_text(node, payload)

    def write_per_zone_rgb(self, zones_rgb: List[Tuple[int, int, int]], brightness: int) -> None:
        if len(zones_rgb) != 4:
            raise HardwareAccessError("per_zone_rgb requires exactly 4 RGB tuples", code="invalid_param")
        node = self._require_node("per_zone_rgb", feature_label="WMI per-zone RGB")
        flat: List[str] = []
        for r, g, b in zones_rgb:
            flat.extend([str(max(0, min(255, int(r)))), str(max(0, min(255, int(g)))), str(max(0, min(255, int(b))))])
        flat.append(str(max(0, min(100, int(brightness)))))
        write_text(node, ",".join(flat))

    def wmi_raw_query(self, method_id: str, arg: str) -> str:
        node = self._require_node("wmi_raw_query", feature_label="Raw WMI query")
        write_text(
            node,
            f"{method_id} {arg}",
            hint="Requires root + helion_ec loaded with enable_raw_wmi=1.",
        )
        res = read_text(node, "")
        return res or ""
