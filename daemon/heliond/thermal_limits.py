"""Hardware CPU Intel DTT TCC Offset & GPU Thermal Ceiling Guard Controller."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

from .nvml_oc import NvmlOverclockController, detect_nvidia_pci_driver
from .sysfs_utils import HardwareAccessError, read_int, read_text, write_text

CPU_TJMAX_C = 105
CPU_MAX_TEMP_MIN_C = 65
CPU_MAX_TEMP_MAX_C = 105
GPU_MAX_TEMP_MIN_C = 60
GPU_MAX_TEMP_MAX_C = 87
GPU_GUARD_POWER_FLOOR_W = 45.0
GPU_GUARD_HYSTERESIS_C = 3.0

PRIMARY_TCC_PATH = Path("/sys/devices/pci0000:00/0000:00:04.0/tcc_offset_degree_celsius")


def find_tcc_offset_path() -> Optional[Path]:
    """Locate Intel DTT TCC Offset sysfs node (primary PCI 00:04.0 or cooling_device fallback)."""
    if PRIMARY_TCC_PATH.exists():
        return PRIMARY_TCC_PATH
    # Scan PCI devices for any int3400/dptf tcc_offset_degree_celsius
    pci_root = Path("/sys/bus/pci/devices")
    if pci_root.is_dir():
        for dev in sorted(pci_root.iterdir()):
            cand = dev / "tcc_offset_degree_celsius"
            if cand.exists():
                return cand
    # Fallback to thermal cooling_device where type == "TCC Offset"
    tz_root = Path("/sys/class/thermal")
    if tz_root.is_dir():
        for cdev in sorted(tz_root.glob("cooling_device*")):
            if (read_text(cdev / "type") or "").strip().lower() == "tcc offset":
                cur = cdev / "cur_state"
                if cur.exists():
                    return cur
    return None


class ThermalLimitsController:
    """Manages native Intel DTT CPU TCC Offset (TjMax ceiling) and RTD3-safe GPU Thermal Guard."""

    def __init__(self, nvml: NvmlOverclockController) -> None:
        self._nvml = nvml
        self._lock = threading.RLock()
        self._tcc_path: Optional[Path] = find_tcc_offset_path()

        self._gpu_max_temp_c: int = 85
        self._gpu_temp_guard_enabled: bool = False
        self._gpu_guard_active: bool = False
        self._gpu_saved_tgp_w: Optional[float] = None
        self._gpu_throttled_tgp_w: Optional[float] = None

        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def restore_state(self, saved: Optional[Dict[str, Any]]) -> None:
        """Restore persisted GPU thermal guard settings without waking the GPU."""
        if not isinstance(saved, dict):
            return
        with self._lock:
            if saved.get("gpu_max_temp_c") is not None:
                self._gpu_max_temp_c = max(GPU_MAX_TEMP_MIN_C, min(GPU_MAX_TEMP_MAX_C, int(saved["gpu_max_temp_c"])))
            if saved.get("gpu_temp_guard_enabled") is not None:
                self._gpu_temp_guard_enabled = bool(saved["gpu_temp_guard_enabled"])
            if self._gpu_temp_guard_enabled:
                self._start_guard_loop()

    def _read_cpu_tcc(self) -> tuple[bool, Optional[int], Optional[int], Optional[str]]:
        if self._tcc_path is None or not self._tcc_path.exists():
            self._tcc_path = find_tcc_offset_path()
        if self._tcc_path is None:
            return False, None, None, None
        offset = read_int(self._tcc_path)
        if offset is None:
            return True, None, None, str(self._tcc_path)
        cpu_max = max(CPU_MAX_TEMP_MIN_C, min(CPU_TJMAX_C, CPU_TJMAX_C - offset))
        return True, offset, cpu_max, str(self._tcc_path)

    def get_status(self) -> Dict[str, Any]:
        """Return live `overclock.temp_limits` telemetry payload (never wakes a D3cold GPU)."""
        avail, offset, cpu_max, tcc_path = self._read_cpu_tcc()
        vbios = self._nvml.get_temp_thresholds()
        with self._lock:
            return {
                "cpu_tjmax_c": CPU_TJMAX_C,
                "cpu_max_temp_c": cpu_max if cpu_max is not None else CPU_TJMAX_C,
                "cpu_tcc_offset": offset if offset is not None else 0,
                "cpu_tcc_available": avail,
                "cpu_tcc_path": tcc_path,
                "gpu_max_temp_c": self._gpu_max_temp_c,
                "gpu_temp_guard_enabled": self._gpu_temp_guard_enabled,
                "gpu_vbios_gps_c": vbios["gps_c"],
                "gpu_vbios_max_c": vbios["gpu_max_c"],
                "gpu_vbios_slowdown_c": vbios["slowdown_c"],
                "gpu_vbios_shutdown_c": vbios["shutdown_c"],
                "gpu_guard_active": self._gpu_guard_active,
            }

    def set_temp_limits(
        self,
        *,
        cpu_max_temp_c: Optional[int] = None,
        gpu_max_temp_c: Optional[int] = None,
        gpu_temp_guard_enabled: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Apply hardware Intel DTT CPU TCC Offset and/or GPU Thermal Ceiling Guard."""
        applied: Dict[str, Any] = {}
        notes: list[str] = []

        if cpu_max_temp_c is not None:
            clamped_cpu = max(CPU_MAX_TEMP_MIN_C, min(CPU_MAX_TEMP_MAX_C, int(round(float(cpu_max_temp_c)))))
            offset = max(0, min(40, CPU_TJMAX_C - clamped_cpu))
            path = self._tcc_path or find_tcc_offset_path()
            if path is None:
                raise HardwareAccessError(
                    "Intel DTT TCC Offset sysfs interface not found on this system.",
                    code="not_available",
                )
            write_text(
                path,
                str(offset),
                hint="Run via privileged heliond systemd service (root) to write Intel DTT TCC Offset.",
            )
            self._tcc_path = path
            applied["cpu_max_temp_c"] = CPU_TJMAX_C - offset
            applied["cpu_tcc_offset"] = offset

        with self._lock:
            if gpu_max_temp_c is not None:
                self._gpu_max_temp_c = max(GPU_MAX_TEMP_MIN_C, min(GPU_MAX_TEMP_MAX_C, int(round(float(gpu_max_temp_c)))))
                applied["gpu_max_temp_c"] = self._gpu_max_temp_c

            if gpu_temp_guard_enabled is not None:
                self._gpu_temp_guard_enabled = bool(gpu_temp_guard_enabled)
                applied["gpu_temp_guard_enabled"] = self._gpu_temp_guard_enabled

            guard_on = self._gpu_temp_guard_enabled
            target_gpu = self._gpu_max_temp_c

        if guard_on:
            # Best-effort hardware threshold if GPU is currently active (never wakes D3cold GPU!)
            drv, rt = detect_nvidia_pci_driver()
            if drv == "nvidia" and rt == "active":
                ok_nv, err_nv = self._nvml.set_temp_threshold(target_gpu)
                if ok_nv:
                    applied["gpu_nvml_threshold_c"] = target_gpu
                elif err_nv:
                    notes.append(f"NVML HW threshold note ({err_nv}); using dynamic TGP ceiling loop.")
            self._start_guard_loop()
        else:
            self._stop_guard_loop()
            self._restore_saved_tgp()

        return {
            "applied": applied,
            "notes": notes,
            "temp_limits": self.get_status(),
        }

    def _start_guard_loop(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._guard_loop, name="helion-gpu-tempguard", daemon=True)
            self._thread.start()

    def _stop_guard_loop(self) -> None:
        self._stop_event.set()

    def _restore_saved_tgp(self) -> None:
        with self._lock:
            saved_tgp = self._gpu_saved_tgp_w
            was_active = self._gpu_guard_active
            self._gpu_guard_active = False
            self._gpu_saved_tgp_w = None
            self._gpu_throttled_tgp_w = None
        if was_active and saved_tgp is not None:
            drv, rt = detect_nvidia_pci_driver()
            if drv == "nvidia" and rt == "active":
                try:
                    self._nvml.set_gpu_oc(power_limit_w=saved_tgp)
                except HardwareAccessError:
                    pass

    def _guard_step(self) -> None:
        """Single RTD3-safe GPU thermal ceiling step (strictly skips suspended/D3cold GPU!)."""
        drv, rt = detect_nvidia_pci_driver()
        if drv != "nvidia" or rt != "active":
            with self._lock:
                self._gpu_guard_active = False
            return

        tel = self._nvml.get_telemetry(force_wake=False)
        if not tel.get("available") or tel.get("sleeping"):
            with self._lock:
                self._gpu_guard_active = False
            return

        temp_c = tel.get("temp_c")
        cur_pl = tel.get("power_limit_w")
        if temp_c is None or cur_pl is None:
            return

        with self._lock:
            target = float(self._gpu_max_temp_c)
            saved = self._gpu_saved_tgp_w
            throttled = self._gpu_throttled_tgp_w

        if temp_c > target:
            base_pl = saved if saved is not None else float(cur_pl)
            cur_eff = throttled if throttled is not None else float(cur_pl)
            step_w = 10.0 if (temp_c - target) >= 3.0 else 5.0
            new_pl = max(GPU_GUARD_POWER_FLOOR_W, round(cur_eff - step_w, 1))
            if new_pl < cur_eff or not self._gpu_guard_active:
                try:
                    self._nvml.set_gpu_oc(power_limit_w=new_pl)
                    with self._lock:
                        self._gpu_saved_tgp_w = base_pl
                        self._gpu_throttled_tgp_w = new_pl
                        self._gpu_guard_active = True
                except HardwareAccessError:
                    pass
        elif self._gpu_guard_active and saved is not None and temp_c <= (target - GPU_GUARD_HYSTERESIS_C):
            cur_eff = throttled if throttled is not None else float(cur_pl)
            new_pl = min(saved, round(cur_eff + 10.0, 1))
            try:
                self._nvml.set_gpu_oc(power_limit_w=new_pl)
                with self._lock:
                    if new_pl >= saved - 0.5:
                        self._gpu_guard_active = False
                        self._gpu_saved_tgp_w = None
                        self._gpu_throttled_tgp_w = None
                    else:
                        self._gpu_throttled_tgp_w = new_pl
            except HardwareAccessError:
                pass

    def _guard_loop(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                enabled = self._gpu_temp_guard_enabled
            if not enabled:
                break
            try:
                self._guard_step()
            except Exception:
                pass
            self._stop_event.wait(2.0)

    def close(self) -> None:
        self._stop_guard_loop()
