"""Zero-dependency ctypes bindings to libnvidia-ml.so.1 (NVML) with D3cold RTD3-safe worker isolation.

Why worker isolation matters on NVIDIA Linux drivers (including 620.x Blackwell RTX 5070 Ti):
Calling nvmlInit_v2() + nvmlShutdown() in-process leaves an NVIDIA RM runtime reference attached
to the calling process until process exit, blocking fine-grained RTD3 D3cold (0.0W) sleep.
Running NVML inside a lightweight on-demand child worker (python3 -m heliond.nvml_oc --worker)
gives ~0.5ms pipe IPC while the GPU is active, and cleanly terminates the worker during idle
backoff / after wake_gpu so the RTX 5070 Ti drops to D3cold (0.0W) in ~10s while HELION stays open!
"""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .sysfs_utils import HardwareAccessError, parse_uevent, read_text

# NVML C constants
NVML_SUCCESS = 0
NVML_ERROR_NO_PERMISSION = 4
NVML_ERROR_INSUFFICIENT_SIZE = 7
NVML_TEMPERATURE_GPU = 0
NVML_TEMPERATURE_THRESHOLD_SHUTDOWN = 0
NVML_TEMPERATURE_THRESHOLD_SLOWDOWN = 1
NVML_TEMPERATURE_THRESHOLD_GPU_MAX = 3
NVML_TEMPERATURE_THRESHOLD_ACOUSTIC_CURR = 7
NVML_CLOCK_GRAPHICS = 0
NVML_CLOCK_MEM = 2
NVML_FEATURE_DISABLED = 0
NVML_FEATURE_ENABLED = 1

# 14 Blackwell RTX 5070 Ti Mobile reference [mV, MHz] V/F curve bins
FACTORY_VF_POINTS: List[List[int]] = [
    [700, 1185],
    [725, 1335],
    [750, 1485],
    [775, 1635],
    [800, 1785],
    [825, 1935],
    [850, 2085],
    [875, 2220],
    [900, 2340],
    [925, 2445],
    [950, 2535],
    [975, 2610],
    [1000, 2670],
    [1050, 2730],
]

# Basic vs Expert safe offset bounds (MHz)
BASIC_CORE_OFFSET_RANGE = (-300, 350)
BASIC_MEM_OFFSET_RANGE = (-500, 2000)
EXPERT_CORE_OFFSET_RANGE = (-500, 500)
EXPERT_MEM_OFFSET_RANGE = (-1000, 3000)

# Smart RTD3 idle backoff thresholds (25s comfortably outlasts NVIDIA 620.x ~10s RTD3 autosuspend)
RTD3_IDLE_POLL_THRESHOLD = 2
RTD3_IDLE_POWER_THRESHOLD_W = 25.0
RTD3_COOLDOWN_SECONDS = 25.0

# Desktop Wayland/X11 compositors & shell helpers that hold tiny idle EGL/GLVND contexts (<96 MB)
# without preventing RTD3 D3cold once NVML worker releases its handle.
IDLE_COMPOSITOR_COMMS = {
    "gnome-shell",
    "kwin_wayland",
    "kwin_x11",
    "xorg",
    "xwayland",
    "mutter",
    "mutter-x11-fram",
    "sway",
    "hyprland",
    "plasmashell",
    "weston",
    "nautilus",
    "xdg-desktop-por",
}
IDLE_COMPOSITOR_MAX_VRAM_MB = 96.0

# nvmlClocksThrottleReasons bitmask -> human labels
THROTTLE_REASON_BITS: List[Tuple[int, str]] = [
    (0x0000000000000001, "idle"),
    (0x0000000000000002, "app_clocks"),
    (0x0000000000000004, "sw_power_cap"),
    (0x0000000000000008, "hw_slowdown"),
    (0x0000000000000010, "sync_boost"),
    (0x0000000000000020, "sw_thermal"),
    (0x0000000000000040, "hw_thermal"),
    (0x0000000000000080, "hw_power_brake"),
    (0x0000000000000100, "display_clock"),
]

_NVML_LIB_CANDIDATES = (
    "/usr/lib64/libnvidia-ml.so.1",
    "/lib64/libnvidia-ml.so.1",
    "/usr/lib/libnvidia-ml.so.1",
    "/usr/lib/x86_64-linux-gnu/libnvidia-ml.so.1",
)


class _NvmlMemory(ctypes.Structure):
    _fields_ = [
        ("total", ctypes.c_ulonglong),
        ("free", ctypes.c_ulonglong),
        ("used", ctypes.c_ulonglong),
    ]


class _NvmlUtilization(ctypes.Structure):
    _fields_ = [
        ("gpu", ctypes.c_uint),
        ("memory", ctypes.c_uint),
    ]


class _NvmlProcessInfo(ctypes.Structure):
    _fields_ = [
        ("pid", ctypes.c_uint),
        ("usedGpuMemory", ctypes.c_ulonglong),
        ("gpuInstanceId", ctypes.c_uint),
        ("computeInstanceId", ctypes.c_uint),
    ]


def decode_throttle_reasons(bitmask: int) -> List[str]:
    """Decode NVML clocks throttle/event bitmask into active human labels."""
    return [label for bit, label in THROTTLE_REASON_BITS if (bitmask & bit)]


def _bounds_dict() -> Dict[str, List[int]]:
    return {
        "basic_core_offset_mhz": list(BASIC_CORE_OFFSET_RANGE),
        "basic_mem_offset_mhz": list(BASIC_MEM_OFFSET_RANGE),
        "expert_core_offset_mhz": list(EXPERT_CORE_OFFSET_RANGE),
        "expert_mem_offset_mhz": list(EXPERT_MEM_OFFSET_RANGE),
    }


def detect_nvidia_pci_driver() -> Tuple[str, str]:
    """Inspect PCI/DRM sysfs for the discrete NVIDIA GPU without waking a suspended card.

    Returns (driver_name, runtime_status).
    """
    canonical_pci = Path("/sys/bus/pci/devices/0000:02:00.0")
    if canonical_pci.exists():
        uev = parse_uevent(canonical_pci / "uevent")
        if uev.get("PCI_ID", "").upper().startswith("10DE:"):
            drv = uev.get("DRIVER", "unknown")
            rt = read_text(canonical_pci / "power/runtime_status", "unknown") or "unknown"
            return drv, rt

    drm_root = Path("/sys/class/drm")
    if drm_root.is_dir():
        for card in sorted(drm_root.glob("card[0-9]*")):
            if "-" in card.name:
                continue
            dev_dir = card / "device"
            if not dev_dir.exists():
                continue
            uev = parse_uevent(dev_dir / "uevent")
            if uev.get("PCI_ID", "").upper().startswith("10DE:"):
                drv = uev.get("DRIVER", "unknown")
                rt = read_text(dev_dir / "power/runtime_status", "unknown") or "unknown"
                return drv, rt

    return "none", "unknown"


def _nvml_library_exists() -> bool:
    for p in _NVML_LIB_CANDIDATES:
        if os.path.exists(p):
            return True
    try:
        from ctypes.util import find_library

        return find_library("nvidia-ml") is not None
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Direct ctypes NVML engine (runs inside the isolated child worker process!)
# ---------------------------------------------------------------------------
class _DirectNvmlWorker:
    """Direct ctypes NVML wrapper intended to run inside the isolated worker subprocess."""

    def __init__(self, device_index: int = 0) -> None:
        self._device_index = device_index
        self._lib: Optional[ctypes.CDLL] = None
        self._handle: ctypes.c_void_p = ctypes.c_void_p()
        self._initialized = False
        self._nvidia_smi = shutil.which("nvidia-smi")

    def init(self) -> Tuple[bool, Optional[str]]:
        if self._initialized and self._lib is not None:
            return True, None
        lib = None
        for cand in ("libnvidia-ml.so.1", *_NVML_LIB_CANDIDATES):
            try:
                lib = ctypes.CDLL(cand)
                break
            except OSError:
                continue
        if lib is None:
            return False, "libnvidia-ml.so.1 not installed on this system"

        self._lib = lib
        self._configure_prototypes(lib)
        rc = lib.nvmlInit_v2()
        if rc != NVML_SUCCESS:
            return False, f"nvmlInit_v2 failed: {self._err_str(rc)}"

        cnt = ctypes.c_uint(0)
        rc = lib.nvmlDeviceGetCount_v2(ctypes.byref(cnt))
        if rc != NVML_SUCCESS or cnt.value <= self._device_index:
            lib.nvmlShutdown()
            return False, "No active NVIDIA GPU detected by NVML"

        handle = ctypes.c_void_p()
        rc = lib.nvmlDeviceGetHandleByIndex_v2(self._device_index, ctypes.byref(handle))
        if rc != NVML_SUCCESS:
            lib.nvmlShutdown()
            return False, f"nvmlDeviceGetHandleByIndex_v2 failed: {self._err_str(rc)}"

        self._handle = handle
        self._initialized = True
        return True, None

    def _configure_prototypes(self, lib: ctypes.CDLL) -> None:
        c_vp = ctypes.c_void_p
        c_u = ctypes.c_uint
        c_i = ctypes.c_int
        c_ull = ctypes.c_ulonglong
        c_cp = ctypes.c_char_p

        def bind(name: str, argtypes: List[Any], restype: Any = c_i) -> None:
            fn = getattr(lib, name, None)
            if fn is not None:
                fn.argtypes = argtypes
                fn.restype = restype

        bind("nvmlInit_v2", [])
        bind("nvmlShutdown", [])
        bind("nvmlErrorString", [c_i], c_cp)
        bind("nvmlSystemGetDriverVersion", [c_cp, c_u])
        bind("nvmlDeviceGetCount_v2", [ctypes.POINTER(c_u)])
        bind("nvmlDeviceGetHandleByIndex_v2", [c_u, ctypes.POINTER(c_vp)])
        bind("nvmlDeviceGetName", [c_vp, c_cp, c_u])
        bind("nvmlDeviceGetVbiosVersion", [c_vp, c_cp, c_u])
        bind("nvmlDeviceGetTemperature", [c_vp, c_u, ctypes.POINTER(c_u)])
        bind("nvmlDeviceGetTemperatureThreshold", [c_vp, c_u, ctypes.POINTER(c_u)])
        bind("nvmlDeviceSetTemperatureThreshold", [c_vp, c_u, ctypes.POINTER(c_i)])
        bind("nvmlDeviceGetPowerUsage", [c_vp, ctypes.POINTER(c_u)])
        bind("nvmlDeviceGetPowerManagementLimit", [c_vp, ctypes.POINTER(c_u)])
        bind("nvmlDeviceGetEnforcedPowerLimit", [c_vp, ctypes.POINTER(c_u)])
        bind("nvmlDeviceGetPowerManagementDefaultLimit", [c_vp, ctypes.POINTER(c_u)])
        bind("nvmlDeviceGetPowerManagementLimitConstraints", [c_vp, ctypes.POINTER(c_u), ctypes.POINTER(c_u)])
        bind("nvmlDeviceSetPowerManagementLimit", [c_vp, c_u])
        bind("nvmlDeviceGetClockInfo", [c_vp, c_u, ctypes.POINTER(c_u)])
        bind("nvmlDeviceGetMaxClockInfo", [c_vp, c_u, ctypes.POINTER(c_u)])
        bind("nvmlDeviceGetGpcClkVfOffset", [c_vp, ctypes.POINTER(c_i)])
        bind("nvmlDeviceSetGpcClkVfOffset", [c_vp, c_i])
        bind("nvmlDeviceGetMemClkVfOffset", [c_vp, ctypes.POINTER(c_i)])
        bind("nvmlDeviceSetMemClkVfOffset", [c_vp, c_i])
        bind("nvmlDeviceSetGpuLockedClocks", [c_vp, c_u, c_u])
        bind("nvmlDeviceResetGpuLockedClocks", [c_vp])
        bind("nvmlDeviceSetMemoryLockedClocks", [c_vp, c_u, c_u])
        bind("nvmlDeviceResetMemoryLockedClocks", [c_vp])
        bind("nvmlDeviceGetPerformanceState", [c_vp, ctypes.POINTER(c_u)])
        bind("nvmlDeviceGetCurrPcieLinkGeneration", [c_vp, ctypes.POINTER(c_u)])
        bind("nvmlDeviceGetCurrPcieLinkWidth", [c_vp, ctypes.POINTER(c_u)])
        bind("nvmlDeviceGetMemoryInfo", [c_vp, ctypes.POINTER(_NvmlMemory)])
        bind("nvmlDeviceGetUtilizationRates", [c_vp, ctypes.POINTER(_NvmlUtilization)])
        bind("nvmlDeviceGetPersistenceMode", [c_vp, ctypes.POINTER(c_u)])
        bind("nvmlDeviceSetPersistenceMode", [c_vp, c_u])
        bind("nvmlDeviceGetCurrentClocksThrottleReasons", [c_vp, ctypes.POINTER(c_ull)])
        bind("nvmlDeviceGetCurrentClocksEventReasons", [c_vp, ctypes.POINTER(c_ull)])
        bind("nvmlDeviceGetComputeRunningProcesses_v3", [c_vp, ctypes.POINTER(c_u), ctypes.POINTER(_NvmlProcessInfo)])
        bind("nvmlDeviceGetGraphicsRunningProcesses_v3", [c_vp, ctypes.POINTER(c_u), ctypes.POINTER(_NvmlProcessInfo)])

    def _err_str(self, rc: int) -> str:
        if self._lib is not None and hasattr(self._lib, "nvmlErrorString"):
            raw = self._lib.nvmlErrorString(rc)
            if raw:
                return raw.decode("utf-8", errors="replace")
        return f"NVML error code {rc}"

    def _inspect_running_processes(self) -> Tuple[int, int, List[Dict[str, Any]]]:
        """Inspect NVML running processes, excluding tiny idle desktop compositor contexts."""
        assert self._lib is not None
        my_pid = os.getpid()
        active_workloads = 0
        total_count = 0
        details: List[Dict[str, Any]] = []
        seen: set[tuple[str, int]] = set()

        for kind, fn_name in (
            ("compute", "nvmlDeviceGetComputeRunningProcesses_v3"),
            ("graphics", "nvmlDeviceGetGraphicsRunningProcesses_v3"),
        ):
            fn = getattr(self._lib, fn_name, None)
            if fn is None:
                continue
            buf_size = 32
            rc = NVML_ERROR_INSUFFICIENT_SIZE
            cnt = ctypes.c_uint(buf_size)
            arr = (_NvmlProcessInfo * buf_size)()
            for _attempt in range(3):
                cnt = ctypes.c_uint(buf_size)
                arr = (_NvmlProcessInfo * buf_size)()
                rc = fn(self._handle, ctypes.byref(cnt), arr)
                if rc == NVML_ERROR_INSUFFICIENT_SIZE:
                    buf_size = max(buf_size * 2, int(cnt.value) + 8)
                    continue
                break
            if rc != NVML_SUCCESS:
                continue
            for i in range(min(int(cnt.value), buf_size)):
                pid = int(arr[i].pid)
                if pid <= 0 or pid == my_pid:
                    continue
                key = (kind, pid)
                if key in seen:
                    continue
                seen.add(key)
                comm_raw = read_text(f"/proc/{pid}/comm", "") or f"pid-{pid}"
                comm = comm_raw.strip().lower()
                raw_mem = int(arr[i].usedGpuMemory)
                # NVIDIA reports UINT64_MAX when per-process VRAM accounting is unavailable
                vram_mb = 0.0 if raw_mem > (1 << 50) else round(raw_mem / (1024.0 * 1024.0), 1)
                is_idle_compositor = (
                    kind == "graphics"
                    and comm in IDLE_COMPOSITOR_COMMS
                    and vram_mb <= IDLE_COMPOSITOR_MAX_VRAM_MB
                )
                is_workload = (kind == "compute") or (not is_idle_compositor)
                total_count += 1
                if is_workload:
                    active_workloads += 1
                details.append(
                    {
                        "pid": pid,
                        "name": comm_raw.strip(),
                        "type": kind,
                        "vram_mb": vram_mb,
                        "workload": is_workload,
                    }
                )
        return active_workloads, total_count, details

    def query(self) -> Dict[str, Any]:
        ok, err = self.init()
        if not ok or self._lib is None:
            return {"ok": False, "code": "nvml_unavailable", "error": err}
        lib = self._lib
        dev = self._handle

        def get_str(fn_name: str, with_dev: bool = True, size: int = 96) -> Optional[str]:
            fn = getattr(lib, fn_name, None)
            if fn is None:
                return None
            buf = ctypes.create_string_buffer(size)
            rc = fn(dev, buf, size) if with_dev else fn(buf, size)
            return buf.value.decode("utf-8", errors="replace").strip() if rc == NVML_SUCCESS else None

        def get_uint(fn_name: str, *extra: Any) -> Optional[int]:
            fn = getattr(lib, fn_name, None)
            if fn is None:
                return None
            val = ctypes.c_uint(0)
            rc = fn(dev, *extra, ctypes.byref(val))
            return int(val.value) if rc == NVML_SUCCESS else None

        def get_int(fn_name: str) -> Optional[int]:
            fn = getattr(lib, fn_name, None)
            if fn is None:
                return None
            val = ctypes.c_int(0)
            rc = fn(dev, ctypes.byref(val))
            return int(val.value) if rc == NVML_SUCCESS else None

        name = get_str("nvmlDeviceGetName", True, 96) or "NVIDIA GeForce RTX 5070 Ti Mobile"
        vbios = get_str("nvmlDeviceGetVbiosVersion", True, 48)
        driver_ver = get_str("nvmlSystemGetDriverVersion", False, 64)

        temp_c = get_uint("nvmlDeviceGetTemperature", NVML_TEMPERATURE_GPU)
        temp_gps_c = get_uint("nvmlDeviceGetTemperatureThreshold", NVML_TEMPERATURE_THRESHOLD_ACOUSTIC_CURR)
        temp_gpu_max_c = get_uint("nvmlDeviceGetTemperatureThreshold", NVML_TEMPERATURE_THRESHOLD_GPU_MAX)
        temp_slowdown_c = get_uint("nvmlDeviceGetTemperatureThreshold", NVML_TEMPERATURE_THRESHOLD_SLOWDOWN)
        temp_shutdown_c = get_uint("nvmlDeviceGetTemperatureThreshold", NVML_TEMPERATURE_THRESHOLD_SHUTDOWN)

        power_mw = get_uint("nvmlDeviceGetPowerUsage")
        pl_mw = (
            get_uint("nvmlDeviceGetPowerManagementLimit")
            or get_uint("nvmlDeviceGetEnforcedPowerLimit")
            or get_uint("nvmlDeviceGetPowerManagementDefaultLimit")
        )
        pl_def_mw = get_uint("nvmlDeviceGetPowerManagementDefaultLimit")

        pl_min_w: Optional[float] = None
        pl_max_w: Optional[float] = None
        if hasattr(lib, "nvmlDeviceGetPowerManagementLimitConstraints"):
            cmin, cmax = ctypes.c_uint(0), ctypes.c_uint(0)
            if lib.nvmlDeviceGetPowerManagementLimitConstraints(dev, ctypes.byref(cmin), ctypes.byref(cmax)) == NVML_SUCCESS:
                pl_min_w = round(cmin.value / 1000.0, 1)
                pl_max_w = round(cmax.value / 1000.0, 1)

        gpu_clk = get_uint("nvmlDeviceGetClockInfo", NVML_CLOCK_GRAPHICS)
        mem_clk = get_uint("nvmlDeviceGetClockInfo", NVML_CLOCK_MEM)
        gpu_clk_max = get_uint("nvmlDeviceGetMaxClockInfo", NVML_CLOCK_GRAPHICS)
        mem_clk_max = get_uint("nvmlDeviceGetMaxClockInfo", NVML_CLOCK_MEM)

        gpu_off = get_int("nvmlDeviceGetGpcClkVfOffset")
        mem_off = get_int("nvmlDeviceGetMemClkVfOffset")

        pstate_num = get_uint("nvmlDeviceGetPerformanceState")
        pstate = f"P{pstate_num}" if pstate_num is not None else None
        pcie_gen = get_uint("nvmlDeviceGetCurrPcieLinkGeneration")
        pcie_width = get_uint("nvmlDeviceGetCurrPcieLinkWidth")

        vram_used_mb: Optional[float] = None
        vram_total_mb: Optional[float] = None
        mem_info = _NvmlMemory()
        if lib.nvmlDeviceGetMemoryInfo(dev, ctypes.byref(mem_info)) == NVML_SUCCESS:
            vram_used_mb = round(mem_info.used / (1024.0 * 1024.0), 1)
            vram_total_mb = round(mem_info.total / (1024.0 * 1024.0), 1)

        usage_pct: Optional[float] = None
        util = _NvmlUtilization()
        if lib.nvmlDeviceGetUtilizationRates(dev, ctypes.byref(util)) == NVML_SUCCESS:
            usage_pct = float(util.gpu)

        pm_val = get_uint("nvmlDeviceGetPersistenceMode")
        persistence = bool(pm_val == NVML_FEATURE_ENABLED) if pm_val is not None else False

        throttle_mask = 0
        mask_val = ctypes.c_ulonglong(0)
        for fn_name in ("nvmlDeviceGetCurrentClocksEventReasons", "nvmlDeviceGetCurrentClocksThrottleReasons"):
            fn = getattr(lib, fn_name, None)
            if fn is not None and fn(dev, ctypes.byref(mask_val)) == NVML_SUCCESS:
                throttle_mask = int(mask_val.value)
                break

        active_workloads, total_nvml_procs, nvml_procs = self._inspect_running_processes()

        return {
            "ok": True,
            "data": {
                "name": name,
                "vbios": vbios,
                "driver_version": driver_ver,
                "temp_c": float(temp_c) if temp_c is not None else None,
                "power_w": round(power_mw / 1000.0, 1) if power_mw is not None else None,
                "power_limit_w": round(pl_mw / 1000.0, 1) if pl_mw is not None else None,
                "power_min_w": pl_min_w,
                "power_default_w": round(pl_def_mw / 1000.0, 1) if pl_def_mw is not None else None,
                "power_max_w": pl_max_w,
                "gpu_clock_mhz": gpu_clk,
                "mem_clock_mhz": mem_clk,
                "gpu_clock_max_mhz": gpu_clk_max,
                "mem_clock_max_mhz": mem_clk_max,
                "gpu_offset_mhz": gpu_off if gpu_off is not None else 0,
                "mem_offset_mhz": mem_off if mem_off is not None else 0,
                "pstate": pstate,
                "pcie_gen": pcie_gen,
                "pcie_width": pcie_width,
                "vram_used_mb": vram_used_mb,
                "vram_total_mb": vram_total_mb,
                "usage_percent": usage_pct,
                "persistence_mode": persistence,
                "throttle_reasons": decode_throttle_reasons(throttle_mask),
                "throttle_bitmask": hex(throttle_mask),
                "active_processes": active_workloads,
                "total_nvml_processes": total_nvml_procs,
                "nvml_processes": nvml_procs,
                "temp_thresholds": {
                    "gps_c": temp_gps_c,
                    "gpu_max_c": temp_gpu_max_c,
                    "slowdown_c": temp_slowdown_c,
                    "shutdown_c": temp_shutdown_c,
                },
            },
        }

    def set_temp_threshold(self, temp_c: int) -> Dict[str, Any]:
        ok, err = self.init()
        if not ok or self._lib is None:
            return {"ok": False, "code": "nvml_unavailable", "error": err}
        fn = getattr(self._lib, "nvmlDeviceSetTemperatureThreshold", None)
        if fn is None:
            return {"ok": False, "code": "not_supported", "error": "nvmlDeviceSetTemperatureThreshold not available"}
        val = ctypes.c_int(int(temp_c))
        for thresh in (NVML_TEMPERATURE_THRESHOLD_ACOUSTIC_CURR, NVML_TEMPERATURE_THRESHOLD_GPU_MAX):
            rc = fn(self._handle, thresh, ctypes.byref(val))
            if rc == NVML_SUCCESS:
                return {"ok": True, "threshold_type": thresh, "temp_c": int(temp_c)}
        return self._err_resp("SetTemperatureThreshold", rc)

    def _fallback_smi(self, args: List[str]) -> bool:
        if not self._nvidia_smi:
            return False
        try:
            proc = subprocess.run([self._nvidia_smi, *args], capture_output=True, text=True, timeout=3.0, check=False)
            return proc.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def _err_resp(self, op: str, rc: int) -> Dict[str, Any]:
        msg = self._err_str(rc)
        if rc == NVML_ERROR_NO_PERMISSION:
            return {
                "ok": False,
                "code": "permission_denied",
                "error": f"NVML permission denied for {op}: {msg}",
                "hint": "Run via privileged heliond systemd service (root) for NVML overclocking.",
            }
        return {"ok": False, "code": "nvml_error", "error": f"NVML {op} failed: {msg}"}

    def set_oc(self, params: Dict[str, Any]) -> Dict[str, Any]:
        ok, err = self.init()
        if not ok or self._lib is None:
            return {"ok": False, "code": "nvml_unavailable", "error": err}
        lib = self._lib
        dev = self._handle
        applied: Dict[str, Any] = {}

        expert = bool(params.get("expert", False))
        core_lo, core_hi = EXPERT_CORE_OFFSET_RANGE if expert else BASIC_CORE_OFFSET_RANGE
        mem_lo, mem_hi = EXPERT_MEM_OFFSET_RANGE if expert else BASIC_MEM_OFFSET_RANGE

        if params.get("persistence_mode") is not None:
            pm = bool(params["persistence_mode"])
            rc = lib.nvmlDeviceSetPersistenceMode(dev, NVML_FEATURE_ENABLED if pm else NVML_FEATURE_DISABLED)
            if rc != NVML_SUCCESS and not self._fallback_smi(["-pm", "1" if pm else "0"]):
                return self._err_resp("SetPersistenceMode", rc)
            applied["persistence_mode"] = pm

        if params.get("power_limit_w") is not None:
            cmin, cmax = ctypes.c_uint(0), ctypes.c_uint(0)
            if lib.nvmlDeviceGetPowerManagementLimitConstraints(dev, ctypes.byref(cmin), ctypes.byref(cmax)) == NVML_SUCCESS:
                min_w, max_w = cmin.value / 1000.0, cmax.value / 1000.0
            else:
                min_w, max_w = 5.0, 140.0
            clamped_w = round(max(min_w, min(max_w, float(params["power_limit_w"]))), 1)
            rc = lib.nvmlDeviceSetPowerManagementLimit(dev, int(round(clamped_w * 1000)))
            if rc != NVML_SUCCESS and not self._fallback_smi(["-pl", str(int(round(clamped_w)))]):
                return self._err_resp("SetPowerManagementLimit", rc)
            applied["power_limit_w"] = clamped_w

        if params.get("core_offset_mhz") is not None:
            cc = max(core_lo, min(core_hi, int(round(float(params["core_offset_mhz"])))))
            rc = lib.nvmlDeviceSetGpcClkVfOffset(dev, cc)
            if rc != NVML_SUCCESS:
                return self._err_resp("SetGpcClkVfOffset", rc)
            applied["core_offset_mhz"] = cc

        if params.get("mem_offset_mhz") is not None:
            cm = max(mem_lo, min(mem_hi, int(round(float(params["mem_offset_mhz"])))))
            rc = lib.nvmlDeviceSetMemClkVfOffset(dev, cm)
            if rc != NVML_SUCCESS:
                return self._err_resp("SetMemClkVfOffset", rc)
            applied["mem_offset_mhz"] = cm

        if params.get("locked_gpu_min_mhz") is not None or params.get("locked_gpu_max_mhz") is not None:
            gmin = int(params.get("locked_gpu_min_mhz") or 0)
            gmax = int(params.get("locked_gpu_max_mhz") or 0)
            if gmin <= 0 and gmax <= 0:
                rc = lib.nvmlDeviceResetGpuLockedClocks(dev)
                if rc != NVML_SUCCESS and not self._fallback_smi(["-rgc"]):
                    return self._err_resp("ResetGpuLockedClocks", rc)
                applied["locked_gpu_clocks"] = None
            else:
                if gmin <= 0:
                    gmin = 210
                if gmax <= 0:
                    gmax = gmin
                if gmin > gmax:
                    gmin, gmax = gmax, gmin
                rc = lib.nvmlDeviceSetGpuLockedClocks(dev, gmin, gmax)
                if rc != NVML_SUCCESS and not self._fallback_smi(["-lgc", f"{gmin},{gmax}"]):
                    return self._err_resp("SetGpuLockedClocks", rc)
                applied["locked_gpu_clocks"] = [gmin, gmax]

        if params.get("locked_mem_min_mhz") is not None or params.get("locked_mem_max_mhz") is not None:
            mmin = int(params.get("locked_mem_min_mhz") or 0)
            mmax = int(params.get("locked_mem_max_mhz") or 0)
            if mmin <= 0 and mmax <= 0:
                rc = lib.nvmlDeviceResetMemoryLockedClocks(dev)
                if rc != NVML_SUCCESS and not self._fallback_smi(["-rmc"]):
                    return self._err_resp("ResetMemoryLockedClocks", rc)
                applied["locked_mem_clocks"] = None
            else:
                if mmin <= 0:
                    mmin = 405
                if mmax <= 0:
                    mmax = mmin
                if mmin > mmax:
                    mmin, mmax = mmax, mmin
                rc = lib.nvmlDeviceSetMemoryLockedClocks(dev, mmin, mmax)
                if rc != NVML_SUCCESS and not self._fallback_smi(["-lmc", f"{mmin},{mmax}"]):
                    return self._err_resp("SetMemoryLockedClocks", rc)
                applied["locked_mem_clocks"] = [mmin, mmax]

        q = self.query()
        return {"ok": True, "applied": applied, "data": q.get("data")}

    def reset_oc(self) -> Dict[str, Any]:
        ok, err = self.init()
        if not ok or self._lib is None:
            return {"ok": False, "code": "nvml_unavailable", "error": err}
        lib = self._lib
        dev = self._handle
        warnings: List[str] = []

        for label, call in (
            ("core_offset", lambda: lib.nvmlDeviceSetGpcClkVfOffset(dev, 0)),
            ("mem_offset", lambda: lib.nvmlDeviceSetMemClkVfOffset(dev, 0)),
            ("unlock_gpu_clocks", lambda: lib.nvmlDeviceResetGpuLockedClocks(dev)),
            ("unlock_mem_clocks", lambda: lib.nvmlDeviceResetMemoryLockedClocks(dev)),
        ):
            rc = call()
            if rc != NVML_SUCCESS:
                warnings.append(f"{label}: {self._err_str(rc)}")

        def_mw = ctypes.c_uint(0)
        if lib.nvmlDeviceGetPowerManagementDefaultLimit(dev, ctypes.byref(def_mw)) == NVML_SUCCESS and def_mw.value > 0:
            rc = lib.nvmlDeviceSetPowerManagementLimit(dev, def_mw.value)
            if rc != NVML_SUCCESS:
                warnings.append(f"default_power_limit: {self._err_str(rc)}")

        q = self.query()
        return {"ok": True, "reset": True, "warnings": warnings, "data": q.get("data")}

    def shutdown(self) -> None:
        if self._initialized and self._lib is not None:
            try:
                self._lib.nvmlShutdown()
            except Exception:
                pass
            self._initialized = False
            self._handle = ctypes.c_void_p()


def _run_worker_loop() -> int:
    """Line-delimited JSON RPC loop executed inside the isolated NVML child process."""
    worker = _DirectNvmlWorker()
    try:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
                cmd = req.get("cmd")
                if cmd == "quit":
                    sys.stdout.write(json.dumps({"ok": True}) + "\n")
                    sys.stdout.flush()
                    break
                elif cmd == "query":
                    resp = worker.query()
                elif cmd == "set_oc":
                    resp = worker.set_oc(req.get("params") or {})
                elif cmd == "reset_oc":
                    resp = worker.reset_oc()
                elif cmd == "set_temp_threshold":
                    resp = worker.set_temp_threshold(int(req.get("temp_c", 85)))
                else:
                    resp = {"ok": False, "code": "unknown_cmd", "error": f"Unknown worker cmd {cmd}"}
            except Exception as exc:
                resp = {"ok": False, "code": "worker_error", "error": str(exc)}
            sys.stdout.write(json.dumps(resp, separators=(",", ":")) + "\n")
            sys.stdout.flush()
    finally:
        worker.shutdown()
    return 0


# ---------------------------------------------------------------------------
# Public Controller (NEVER loads libnvidia-ml.so.1 in-process -> 100% D3cold safe!)
# ---------------------------------------------------------------------------
class NvmlOverclockController:
    """Thread-safe RTD3-aware NVML controller using an on-demand isolated child worker."""

    def __init__(self, device_index: int = 0) -> None:
        self._lock = threading.RLock()
        self._device_index = device_index
        self._library_present: bool = _nvml_library_exists()
        self._worker: Optional[subprocess.Popen[str]] = None

        # Tracked lock state
        self._locked_gpu_min_mhz: Optional[int] = None
        self._locked_gpu_max_mhz: Optional[int] = None
        self._locked_mem_min_mhz: Optional[int] = None
        self._locked_mem_max_mhz: Optional[int] = None

        # Smart RTD3 D3cold state & cached metadata
        self._sleep_guard_enabled: bool = True
        self._scan_active: bool = False
        self._idle_polls: int = 0
        self._rtd3_cooldown_until: float = 0.0
        self._last_awake_snapshot: Optional[Dict[str, Any]] = None
        self._cached_static: Dict[str, Any] = {
            "name": "NVIDIA GeForce RTX 5070 Ti Mobile",
            "vbios": None,
            "driver_version": None,
            "power_limit_w": 85.0,
            "power_min_w": 5.0,
            "power_default_w": 85.0,
            "power_max_w": 140.0,
            "gpu_clock_max_mhz": None,
            "mem_clock_max_mhz": None,
            "gpu_offset_mhz": 0,
            "mem_offset_mhz": 0,
            "pcie_gen": None,
            "pcie_width": None,
            "vram_total_mb": None,
            "persistence_mode": False,
            "temp_thresholds": {
                "gps_c": 87,
                "gpu_max_c": 89,
                "slowdown_c": 99,
                "shutdown_c": 102,
            },
        }
        self._vf_curve: Dict[str, Any] = {
            "factory_points": [list(p) for p in FACTORY_VF_POINTS],
            "points": [list(p) for p in FACTORY_VF_POINTS],
            "offset_mhz": 0,
            "flatten_enabled": False,
            "flatten_mv": None,
            "flatten_mhz": None,
        }

    def set_sleep_guard(self, enabled: bool) -> None:
        """Enable/disable smart RTD3 D3cold sleep guard."""
        with self._lock:
            self._sleep_guard_enabled = bool(enabled)
            if not self._sleep_guard_enabled:
                self._rtd3_cooldown_until = 0.0
                self._idle_polls = 0

    def get_vf_curve(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "factory_points": [list(p) for p in self._vf_curve["factory_points"]],
                "points": [list(p) for p in self._vf_curve["points"]],
                "offset_mhz": int(self._vf_curve["offset_mhz"]),
                "flatten_enabled": bool(self._vf_curve["flatten_enabled"]),
                "flatten_mv": self._vf_curve["flatten_mv"],
                "flatten_mhz": self._vf_curve["flatten_mhz"],
            }

    def restore_vf_curve_state(self, saved: Optional[Dict[str, Any]]) -> None:
        """Restore persisted V/F curve state into memory without waking the GPU."""
        if not isinstance(saved, dict):
            return
        with self._lock:
            pts = saved.get("points")
            if isinstance(pts, list) and len(pts) >= 2:
                cleaned = self._validate_vf_points(pts)
                self._vf_curve["points"] = cleaned
            if saved.get("offset_mhz") is not None:
                self._vf_curve["offset_mhz"] = int(saved["offset_mhz"])
            if saved.get("flatten_enabled") is not None:
                self._vf_curve["flatten_enabled"] = bool(saved["flatten_enabled"])
            if "flatten_mv" in saved:
                self._vf_curve["flatten_mv"] = int(saved["flatten_mv"]) if saved["flatten_mv"] is not None else None
            if "flatten_mhz" in saved:
                self._vf_curve["flatten_mhz"] = int(saved["flatten_mhz"]) if saved["flatten_mhz"] is not None else None

    @staticmethod
    def _validate_vf_points(points: List[Any]) -> List[List[int]]:
        cleaned: List[List[int]] = []
        for pt in points:
            if not isinstance(pt, (list, tuple)) or len(pt) != 2:
                raise HardwareAccessError("Each V/F curve point must be [mv, mhz]", code="invalid_param")
            mv = max(650, min(1150, int(round(float(pt[0])))))
            mhz = max(210, min(3500, int(round(float(pt[1])))))
            cleaned.append([mv, mhz])
        cleaned.sort(key=lambda pair: pair[0])
        if len(cleaned) < 2:
            raise HardwareAccessError("V/F curve requires at least 2 [mv, mhz] points", code="invalid_param")
        return cleaned

    def get_temp_thresholds(self) -> Dict[str, int]:
        with self._lock:
            t = self._cached_static.get("temp_thresholds") or {}
            return {
                "gps_c": int(t.get("gps_c") or 87),
                "gpu_max_c": int(t.get("gpu_max_c") or 89),
                "slowdown_c": int(t.get("slowdown_c") or 99),
                "shutdown_c": int(t.get("shutdown_c") or 102),
            }

    def set_temp_threshold(self, temp_c: int) -> Tuple[bool, Optional[str]]:
        """Best-effort NVML hardware temperature threshold setter (never wakes suspended GPU)."""
        with self._lock:
            drv, rt = detect_nvidia_pci_driver()
            if drv != "nvidia" or rt != "active":
                return False, f"GPU not active ({drv}/{rt})"
            resp = self._worker_call({"cmd": "set_temp_threshold", "temp_c": int(temp_c)})
            if not self._scan_active and self._sleep_guard_enabled:
                self.close()
                self._rtd3_cooldown_until = time.monotonic() + RTD3_COOLDOWN_SECONDS
            if resp.get("ok"):
                return True, None
            return False, resp.get("error") or "NVML SetTemperatureThreshold unsupported"

    @property
    def _initialized(self) -> bool:
        """True while an NVML child worker process is currently alive."""
        return self._worker is not None and self._worker.poll() is None

    def set_scan_active(self, active: bool) -> None:
        """Disable RTD3 idle backoff during GPU Auto-OC scan; terminate worker immediately on finish."""
        with self._lock:
            self._scan_active = bool(active)
            if active:
                self._idle_polls = 0
                self._rtd3_cooldown_until = 0.0
            else:
                self.close()
                self._idle_polls = 0
                self._rtd3_cooldown_until = time.monotonic() + RTD3_COOLDOWN_SECONDS

    def _spawn_worker(self) -> subprocess.Popen[str]:
        if self._worker is not None and self._worker.poll() is None:
            return self._worker
        daemon_dir = str(Path(__file__).resolve().parent.parent)
        env = dict(os.environ)
        existing_pp = env.get("PYTHONPATH", "")
        if daemon_dir not in existing_pp.split(os.pathsep):
            env["PYTHONPATH"] = f"{daemon_dir}{os.pathsep}{existing_pp}" if existing_pp else daemon_dir
        self._worker = subprocess.Popen(
            [sys.executable, "-m", "heliond.nvml_oc", "--worker"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            env=env,
            bufsize=1,
        )
        return self._worker

    def _worker_call(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        proc = self._spawn_worker()
        assert proc.stdin is not None and proc.stdout is not None
        try:
            proc.stdin.write(json.dumps(payload, separators=(",", ":")) + "\n")
            proc.stdin.flush()
            line = proc.stdout.readline()
            if not line:
                self.close()
                return {"ok": False, "code": "worker_exited", "error": "NVML worker exited unexpectedly"}
            return json.loads(line)
        except Exception as exc:
            self.close()
            return {"ok": False, "code": "worker_ipc_error", "error": str(exc)}

    def _empty_telemetry(self, driver: str, reason: str, rt_status: str = "unknown") -> Dict[str, Any]:
        return {
            "available": False,
            "sleeping": False,
            "runtime_status": rt_status,
            "driver": driver,
            "library_present": self._library_present,
            "reason": reason,
            "name": self._cached_static["name"],
            "vbios": None,
            "driver_version": None,
            "temp_c": None,
            "power_w": None,
            "power_limit_w": None,
            "power_min_w": None,
            "power_default_w": None,
            "power_max_w": None,
            "gpu_clock_mhz": None,
            "mem_clock_mhz": None,
            "gpu_clock_max_mhz": None,
            "mem_clock_max_mhz": None,
            "gpu_offset_mhz": 0,
            "mem_offset_mhz": 0,
            "locked_gpu_min_mhz": None,
            "locked_gpu_max_mhz": None,
            "locked_mem_min_mhz": None,
            "locked_mem_max_mhz": None,
            "pstate": None,
            "pcie_gen": None,
            "pcie_width": None,
            "vram_used_mb": None,
            "vram_total_mb": None,
            "usage_percent": None,
            "persistence_mode": False,
            "throttle_reasons": [],
            "throttle_bitmask": "0x0",
            "vf_curve": self.get_vf_curve(),
            "bounds": _bounds_dict(),
        }

    def _sleeping_telemetry(self) -> Dict[str, Any]:
        c = self._cached_static
        return {
            "available": True,
            "sleeping": True,
            "runtime_status": "suspended",
            "driver": "nvidia",
            "library_present": self._library_present,
            "reason": None,
            "name": c["name"],
            "vbios": c["vbios"],
            "driver_version": c["driver_version"],
            "temp_c": None,
            "power_w": 0.0,
            "power_limit_w": c["power_limit_w"],
            "power_min_w": c["power_min_w"],
            "power_default_w": c["power_default_w"],
            "power_max_w": c["power_max_w"],
            "gpu_clock_mhz": 0,
            "mem_clock_mhz": 0,
            "gpu_clock_max_mhz": c["gpu_clock_max_mhz"],
            "mem_clock_max_mhz": c["mem_clock_max_mhz"],
            "gpu_offset_mhz": c["gpu_offset_mhz"],
            "mem_offset_mhz": c["mem_offset_mhz"],
            "locked_gpu_min_mhz": self._locked_gpu_min_mhz,
            "locked_gpu_max_mhz": self._locked_gpu_max_mhz,
            "locked_mem_min_mhz": self._locked_mem_min_mhz,
            "locked_mem_max_mhz": self._locked_mem_max_mhz,
            "pstate": "D3COLD",
            "pcie_gen": c["pcie_gen"],
            "pcie_width": c["pcie_width"],
            "vram_used_mb": 0.0,
            "vram_total_mb": c["vram_total_mb"],
            "usage_percent": 0.0,
            "persistence_mode": c["persistence_mode"],
            "throttle_reasons": ["idle"],
            "throttle_bitmask": "0x1",
            "vf_curve": self.get_vf_curve(),
            "bounds": _bounds_dict(),
        }

    def _format_awake_snapshot(self, raw: Dict[str, Any], drv: str) -> Dict[str, Any]:
        self._cached_static.update(
            {
                "name": raw.get("name") or self._cached_static["name"],
                "vbios": raw.get("vbios") or self._cached_static["vbios"],
                "driver_version": raw.get("driver_version") or self._cached_static["driver_version"],
                "power_limit_w": raw.get("power_limit_w") if raw.get("power_limit_w") is not None else self._cached_static["power_limit_w"],
                "power_min_w": raw.get("power_min_w") if raw.get("power_min_w") is not None else self._cached_static["power_min_w"],
                "power_default_w": raw.get("power_default_w") if raw.get("power_default_w") is not None else self._cached_static["power_default_w"],
                "power_max_w": raw.get("power_max_w") if raw.get("power_max_w") is not None else self._cached_static["power_max_w"],
                "gpu_clock_max_mhz": raw.get("gpu_clock_max_mhz") or self._cached_static["gpu_clock_max_mhz"],
                "mem_clock_max_mhz": raw.get("mem_clock_max_mhz") or self._cached_static["mem_clock_max_mhz"],
                "gpu_offset_mhz": raw.get("gpu_offset_mhz", self._cached_static["gpu_offset_mhz"]),
                "mem_offset_mhz": raw.get("mem_offset_mhz", self._cached_static["mem_offset_mhz"]),
                "pcie_gen": raw.get("pcie_gen") or self._cached_static["pcie_gen"],
                "pcie_width": raw.get("pcie_width") or self._cached_static["pcie_width"],
                "vram_total_mb": raw.get("vram_total_mb") or self._cached_static["vram_total_mb"],
                "persistence_mode": bool(raw.get("persistence_mode", False)),
            }
        )
        tt = raw.get("temp_thresholds")
        if isinstance(tt, dict):
            cur_tt = self._cached_static.setdefault("temp_thresholds", {})
            for k in ("gps_c", "gpu_max_c", "slowdown_c", "shutdown_c"):
                if tt.get(k) is not None:
                    cur_tt[k] = int(tt[k])
        snap = {
            "available": True,
            "sleeping": False,
            "runtime_status": "active",
            "driver": drv,
            "library_present": True,
            "reason": None,
            **raw,
            "locked_gpu_min_mhz": self._locked_gpu_min_mhz,
            "locked_gpu_max_mhz": self._locked_gpu_max_mhz,
            "locked_mem_min_mhz": self._locked_mem_min_mhz,
            "locked_mem_max_mhz": self._locked_mem_max_mhz,
            "vf_curve": self.get_vf_curve(),
            "bounds": _bounds_dict(),
        }
        self._last_awake_snapshot = dict(snap)
        return snap

    def _apply_idle_policy(self, snap: Dict[str, Any], *, force_wake: bool) -> None:
        """Terminate the isolated NVML worker when idle so NVIDIA RTD3 transitions to D3cold (0.0W)."""
        if not self._sleep_guard_enabled:
            self._idle_polls = 0
            return
        active_procs = int(snap.get("active_processes", 0) or 0)
        usage_pct = snap.get("usage_percent")
        power_w = snap.get("power_w")

        no_procs = (not self._scan_active) and (active_procs == 0)
        is_idle = (
            no_procs
            and (usage_pct is None or float(usage_pct) <= 2.0)
            and (power_w is None or float(power_w) < RTD3_IDLE_POWER_THRESHOLD_W)
        )
        if force_wake and no_procs:
            self.close()
            self._rtd3_cooldown_until = time.monotonic() + RTD3_COOLDOWN_SECONDS
            self._idle_polls = 0
        elif is_idle:
            self._idle_polls += 1
            if self._idle_polls >= RTD3_IDLE_POLL_THRESHOLD:
                self.close()
                self._rtd3_cooldown_until = time.monotonic() + RTD3_COOLDOWN_SECONDS
                self._idle_polls = 0
        else:
            self._idle_polls = 0

    def get_telemetry(self, *, force_wake: bool = False) -> Dict[str, Any]:
        """Read NVML GPU telemetry while strictly protecting PCIe D3cold RTD3 sleep."""
        with self._lock:
            drv, rt_status = detect_nvidia_pci_driver()
            if drv != "nvidia":
                if self._initialized:
                    self.close()
                reason = (
                    "NVIDIA proprietary/open driver not active (currently nouveau); reboot into 7.3.11 with MOK enrolled"
                    if drv == "nouveau"
                    else f"NVIDIA proprietary/open driver not active (currently {drv})"
                )
                return self._empty_telemetry(drv, reason, rt_status)

            if not self._library_present:
                return self._empty_telemetry(drv, "libnvidia-ml.so.1 not installed on this system", rt_status)

            # 1. PCIe is already in D3cold suspended sleep -> NEVER spawn NVML worker!
            # And if a stale worker is still alive, force-kill it so nvmlShutdown() never wakes D3cold!
            if rt_status == "suspended" and not force_wake:
                if self._initialized:
                    self.close(force_kill=True)
                    self._rtd3_cooldown_until = time.monotonic() + 15.0
                else:
                    self._rtd3_cooldown_until = 0.0
                self._idle_polls = 0
                return self._sleeping_telemetry()

            # 2. Smart RTD3 Idle Backoff: keep NVML worker dead while PCIe spins down (~10s) to D3cold!
            now = time.monotonic()
            if not force_wake and not self._scan_active and now < self._rtd3_cooldown_until:
                if self._initialized:
                    self.close()
                if self._last_awake_snapshot is not None:
                    snap = dict(self._last_awake_snapshot)
                    snap["runtime_status"] = rt_status
                    snap["sleeping"] = False
                    snap["rtd3_backoff"] = True
                    snap["pstate"] = "SLEEPING"
                    return snap
                return self._sleeping_telemetry()

            resp = self._worker_call({"cmd": "query"})
            if not resp.get("ok"):
                return self._empty_telemetry(drv, resp.get("error") or "NVML query failed", rt_status)

            snap = self._format_awake_snapshot(resp["data"], drv)
            self._apply_idle_policy(snap, force_wake=force_wake)
            return snap

    def wake_gpu(self) -> Dict[str, Any]:
        """Explicitly wake and probe the NVIDIA GPU via isolated NVML worker, then release for RTD3 sleep."""
        with self._lock:
            self._rtd3_cooldown_until = 0.0
            self._idle_polls = 0
            snap = self.get_telemetry(force_wake=True)
            if not snap.get("available"):
                raise HardwareAccessError(
                    snap.get("reason") or "Cannot wake NVIDIA GPU (driver inactive)",
                    code="nvml_unavailable",
                )
            return {"woken": True, "gpu": snap}

    def set_gpu_oc(
        self,
        *,
        core_offset_mhz: Optional[int] = None,
        mem_offset_mhz: Optional[int] = None,
        power_limit_w: Optional[float] = None,
        locked_gpu_min_mhz: Optional[int] = None,
        locked_gpu_max_mhz: Optional[int] = None,
        locked_mem_min_mhz: Optional[int] = None,
        locked_mem_max_mhz: Optional[int] = None,
        persistence_mode: Optional[bool] = None,
        expert: bool = False,
    ) -> Dict[str, Any]:
        with self._lock:
            drv, _rt = detect_nvidia_pci_driver()
            if drv != "nvidia":
                raise HardwareAccessError(
                    f"NVIDIA proprietary/open driver not active (currently {drv})",
                    code="nvml_unavailable",
                    hint="Ensure NVIDIA driver is active to unlock Wayland NVML OC.",
                )
            self._rtd3_cooldown_until = 0.0
            params = {
                "core_offset_mhz": core_offset_mhz,
                "mem_offset_mhz": mem_offset_mhz,
                "power_limit_w": power_limit_w,
                "locked_gpu_min_mhz": locked_gpu_min_mhz,
                "locked_gpu_max_mhz": locked_gpu_max_mhz,
                "locked_mem_min_mhz": locked_mem_min_mhz,
                "locked_mem_max_mhz": locked_mem_max_mhz,
                "persistence_mode": persistence_mode,
                "expert": bool(expert),
            }
            resp = self._worker_call({"cmd": "set_oc", "params": params})
            if not resp.get("ok"):
                if not self._scan_active:
                    self.close()
                    self._rtd3_cooldown_until = time.monotonic() + RTD3_COOLDOWN_SECONDS
                raise HardwareAccessError(
                    resp.get("error") or "NVML overclock write failed",
                    code=resp.get("code") or "nvml_error",
                    hint=resp.get("hint"),
                )

            applied = resp.get("applied") or {}
            if "locked_gpu_clocks" in applied:
                lc = applied["locked_gpu_clocks"]
                self._locked_gpu_min_mhz, self._locked_gpu_max_mhz = (lc[0], lc[1]) if lc else (None, None)
            if "locked_mem_clocks" in applied:
                lc = applied["locked_mem_clocks"]
                self._locked_mem_min_mhz, self._locked_mem_max_mhz = (lc[0], lc[1]) if lc else (None, None)

            snap = self._format_awake_snapshot(resp["data"], drv) if resp.get("data") else self._sleeping_telemetry()
            if not self._scan_active:
                self._apply_idle_policy(snap, force_wake=True)
            return {"applied": applied, "gpu": snap}

    def reset_gpu_oc(self) -> Dict[str, Any]:
        with self._lock:
            drv, _rt = detect_nvidia_pci_driver()
            if drv != "nvidia":
                raise HardwareAccessError(
                    f"NVIDIA proprietary/open driver not active (currently {drv})",
                    code="nvml_unavailable",
                    hint="NVIDIA driver is not active; GPU is already at firmware defaults.",
                )
            self._rtd3_cooldown_until = 0.0
            resp = self._worker_call({"cmd": "reset_oc"})
            if not resp.get("ok"):
                if not self._scan_active:
                    self.close()
                    self._rtd3_cooldown_until = time.monotonic() + RTD3_COOLDOWN_SECONDS
                raise HardwareAccessError(
                    resp.get("error") or "NVML reset failed",
                    code=resp.get("code") or "nvml_error",
                )
            self._locked_gpu_min_mhz = None
            self._locked_gpu_max_mhz = None
            self._locked_mem_min_mhz = None
            self._locked_mem_max_mhz = None
            self._cached_static["gpu_offset_mhz"] = 0
            self._cached_static["mem_offset_mhz"] = 0
            self._vf_curve = {
                "factory_points": [list(p) for p in FACTORY_VF_POINTS],
                "points": [list(p) for p in FACTORY_VF_POINTS],
                "offset_mhz": 0,
                "flatten_enabled": False,
                "flatten_mv": None,
                "flatten_mhz": None,
            }
            snap = self._format_awake_snapshot(resp["data"], drv) if resp.get("data") else self._sleeping_telemetry()
            if not self._scan_active:
                self._apply_idle_policy(snap, force_wake=True)
            return {"reset": True, "warnings": resp.get("warnings") or [], "gpu": snap}

    def set_vf_curve(
        self,
        *,
        points: Optional[List[Any]] = None,
        offset_mhz: Optional[int] = None,
        flatten_enabled: bool = False,
        flatten_mv: Optional[int] = None,
        flatten_mhz: Optional[int] = None,
        expert: bool = False,
    ) -> Dict[str, Any]:
        """Apply MSI Afterburner-style GPU V/F curve via NVML global V/F shift + optional ceiling lock."""
        with self._lock:
            core_lo, core_hi = EXPERT_CORE_OFFSET_RANGE if expert else BASIC_CORE_OFFSET_RANGE
            cleaned_points = (
                self._validate_vf_points(points)
                if points is not None
                else [list(p) for p in self._vf_curve["points"]]
            )
            clamped_offset = (
                max(core_lo, min(core_hi, int(round(float(offset_mhz)))))
                if offset_mhz is not None
                else int(self._vf_curve["offset_mhz"])
            )
            f_enabled = bool(flatten_enabled)
            f_mv = max(650, min(1150, int(round(float(flatten_mv))))) if (f_enabled and flatten_mv is not None) else None
            f_mhz = max(400, min(3500, int(round(float(flatten_mhz))))) if (f_enabled and flatten_mhz is not None) else None
            if f_enabled and f_mhz is None and cleaned_points:
                f_mhz = cleaned_points[-1][1]

            # Update curve state before/with hardware call
            new_curve = {
                "factory_points": [list(p) for p in FACTORY_VF_POINTS],
                "points": cleaned_points,
                "offset_mhz": clamped_offset,
                "flatten_enabled": f_enabled,
                "flatten_mv": f_mv,
                "flatten_mhz": f_mhz,
            }

            oc_res = self.set_gpu_oc(
                core_offset_mhz=clamped_offset,
                locked_gpu_min_mhz=210 if (f_enabled and f_mhz is not None) else 0,
                locked_gpu_max_mhz=f_mhz if (f_enabled and f_mhz is not None) else 0,
                expert=expert,
            )
            self._vf_curve = new_curve
            if isinstance(oc_res.get("gpu"), dict):
                oc_res["gpu"]["vf_curve"] = self.get_vf_curve()
            return {"vf_curve": self.get_vf_curve(), "applied": oc_res.get("applied"), "gpu": oc_res.get("gpu")}

    def reset_vf_curve(self) -> Dict[str, Any]:
        """Reset GPU V/F curve to factory reference, zero offset, and unlock GPU clocks."""
        with self._lock:
            self._vf_curve = {
                "factory_points": [list(p) for p in FACTORY_VF_POINTS],
                "points": [list(p) for p in FACTORY_VF_POINTS],
                "offset_mhz": 0,
                "flatten_enabled": False,
                "flatten_mv": None,
                "flatten_mhz": None,
            }
            oc_res = self.set_gpu_oc(core_offset_mhz=0, locked_gpu_min_mhz=0, locked_gpu_max_mhz=0, expert=False)
            if isinstance(oc_res.get("gpu"), dict):
                oc_res["gpu"]["vf_curve"] = self.get_vf_curve()
            return {"reset": True, "vf_curve": self.get_vf_curve(), "gpu": oc_res.get("gpu")}

    def close(self, *, force_kill: bool = False) -> None:
        """Terminate the isolated NVML child worker so NVIDIA RM releases all GPU handles immediately.

        If the GPU is already in PCIe D3cold (`suspended`) or `force_kill=True`, skip sending
        `{"cmd":"quit"}` because calling `lib.nvmlShutdown()` wakes a suspended RTX GPU!
        """
        with self._lock:
            proc = self._worker
            self._worker = None
            if proc is None:
                return
            skip_graceful = bool(force_kill)
            if not skip_graceful:
                try:
                    _, rt_now = detect_nvidia_pci_driver()
                    if rt_now == "suspended":
                        skip_graceful = True
                except Exception:
                    pass
            try:
                if proc.poll() is None:
                    if skip_graceful:
                        proc.kill()
                        proc.wait(timeout=1.0)
                    elif proc.stdin is not None:
                        proc.stdin.write('{"cmd":"quit"}\n')
                        proc.stdin.flush()
                        proc.wait(timeout=1.5)
                    else:
                        proc.kill()
                        proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.terminate()
                    proc.wait(timeout=1.0)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
            finally:
                for stream in (proc.stdin, proc.stdout):
                    if stream is not None:
                        try:
                            stream.close()
                        except Exception:
                            pass


if __name__ == "__main__":
    if "--worker" in sys.argv:
        raise SystemExit(_run_worker_loop())
