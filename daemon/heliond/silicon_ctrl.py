"""Intel Core Ultra 9 275HX silicon controls, RAPL limits, GPU PM, and persistent profile manager."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

from .driver_bridge import DEFAULT_CPU_CURVE, DEFAULT_GPU_CURVE
from .sysfs_utils import HardwareAccessError, read_int, read_text, write_text

# Safe hardware clamping limits for Core Ultra 9 275HX (Arrow Lake-HX)
PL1_MIN_W = 15.0
PL1_MAX_W = 125.0
PL1_EXPERT_MAX_W = 175.0
PL2_MIN_W = 25.0
PL2_MAX_W = 190.0
PL2_EXPERT_MAX_W = 220.0
PL4_MIN_W = 100.0
PL4_MAX_W = 300.0
PL4_EXPERT_MAX_W = 320.0
TAU_MIN_S = 1.0
TAU_MAX_S = 128.0
PERF_PCT_MIN = 10
PERF_PCT_MAX = 100

# 5 Signature PHN16-73 Hardware Presets
BUILTIN_PROFILES: Dict[str, Dict[str, Any]] = {
    "Stealth Silence": {
        "builtin": True,
        "description": "Whisper-quiet acoustics, 35W sustained CPU cap, dimmed Cryo-Cyan RGB.",
        "thermal_profile": "quiet",
        "fan_mode": "curve",
        "fan_curves": {
            "cpu": [[40, 15], [55, 22], [70, 38], [82, 60], [92, 90]],
            "gpu": [[40, 15], [55, 22], [68, 40], [78, 62], [88, 90]],
            "hysteresis_c": 4,
        },
        "cpu_policy": {
            "governor": "powersave",
            "epp": "power",
            "p_max_mhz": 3600,
            "e_max_mhz": 3000,
            "turbo_boost": False,
        },
        "rapl": {"pl1_w": 35.0, "pl2_w": 65.0, "tau_s": 28.0},
        "gpu_pm": "auto",
        "rgb": {
            "mode": "static",
            "brightness": 25,
            "speed": 2,
            "direction": "right",
            "zones": ["#007799", "#0088AA", "#0088AA", "#007799"],
            "reactive_source": "none",
        },
    },
    "Balanced Daily": {
        "builtin": True,
        "description": "Optimal everyday responsiveness with Intel HWP balance_performance and thermal RGB.",
        "thermal_profile": "balanced",
        "fan_mode": "auto",
        "fan_curves": {
            "cpu": [list(p) for p in DEFAULT_CPU_CURVE],
            "gpu": [list(p) for p in DEFAULT_GPU_CURVE],
            "hysteresis_c": 3,
        },
        "cpu_policy": {
            "governor": "powersave",
            "epp": "balance_performance",
            "p_max_mhz": 5400,
            "e_max_mhz": 4700,
            "turbo_boost": True,
        },
        "rapl": {"pl1_w": 65.0, "pl2_w": 135.0, "tau_s": 28.0},
        "gpu_pm": "auto",
        "rgb": {
            "mode": "thermal",
            "brightness": 75,
            "speed": 4,
            "direction": "right",
            "zones": ["#00E5FF", "#00E5FF", "#FFB000", "#FFB000"],
            "reactive_source": "cpu_temp",
        },
    },
    "Creator Studio": {
        "builtin": True,
        "description": "Sustained multi-core throughput (95W PL1) for rendering, compiles, and AI workloads.",
        "thermal_profile": "performance",
        "fan_mode": "curve",
        "fan_curves": {
            "cpu": [[40, 28], [55, 45], [70, 68], [80, 86], [90, 100]],
            "gpu": [[40, 28], [55, 45], [68, 68], [78, 86], [86, 100]],
            "hysteresis_c": 3,
        },
        "cpu_policy": {
            "governor": "powersave",
            "epp": "balance_performance",
            "p_max_mhz": 5400,
            "e_max_mhz": 4700,
            "turbo_boost": True,
        },
        "rapl": {"pl1_w": 95.0, "pl2_w": 155.0, "tau_s": 56.0},
        "gpu_pm": "on",
        "rgb": {
            "mode": "static",
            "brightness": 80,
            "speed": 5,
            "direction": "right",
            "zones": ["#FF5A1F", "#FFB000", "#FFB000", "#FF5A1F"],
            "reactive_source": "none",
        },
    },
    "Apex Overclock": {
        "builtin": True,
        "description": "Unleashed 115W PL1 / 175W PL2, performance governor & EPP, aggressive thermal curve.",
        "thermal_profile": "performance",
        "fan_mode": "curve",
        "fan_curves": {
            "cpu": [[38, 35], [52, 55], [65, 78], [75, 92], [85, 100]],
            "gpu": [[38, 35], [52, 58], [65, 80], [75, 95], [82, 100]],
            "hysteresis_c": 2,
        },
        "cpu_policy": {
            "governor": "performance",
            "epp": "performance",
            "p_max_mhz": 5400,
            "e_max_mhz": 4700,
            "turbo_boost": True,
        },
        "rapl": {"pl1_w": 115.0, "pl2_w": 175.0, "tau_s": 56.0},
        "gpu_pm": "on",
        "rgb": {
            "mode": "wave",
            "brightness": 100,
            "speed": 7,
            "direction": "right",
            "zones": ["#FF2A2A", "#FF5A1F", "#FFB000", "#FF2A2A"],
            "reactive_source": "none",
        },
    },
    "Full Turbo Override": {
        "builtin": True,
        "description": "Maximum thermal envelope: 100% turbo fans, 125W PL1 / 190W PL2, peak clocks.",
        "thermal_profile": "turbo",
        "fan_mode": "turbo",
        "fan_curves": {
            "cpu": [[35, 60], [50, 75], [65, 90], [75, 100], [85, 100]],
            "gpu": [[35, 60], [50, 75], [65, 90], [75, 100], [85, 100]],
            "hysteresis_c": 2,
        },
        "cpu_policy": {
            "governor": "performance",
            "epp": "performance",
            "p_max_mhz": 5400,
            "e_max_mhz": 4700,
            "turbo_boost": True,
        },
        "rapl": {"pl1_w": 125.0, "pl2_w": 190.0, "tau_s": 56.0},
        "gpu_pm": "on",
        "rgb": {
            "mode": "neon",
            "brightness": 100,
            "speed": 8,
            "direction": "right",
            "zones": ["#FF2A2A", "#FF5A1F", "#00E5FF", "#FF2A2A"],
            "reactive_source": "none",
        },
    },
}


class SiliconController:
    """Direct sysfs controller for Intel Core Ultra 9 275HX, RAPL powercap, and GPU PCIe PM."""

    def __init__(self, p_cores: List[int], e_cores: List[int]) -> None:
        self._p_cores = list(p_cores)
        self._e_cores = list(e_cores)
        self._all_cores = sorted(set(p_cores) | set(e_cores))
        self._nvidia_smi = shutil.which("nvidia-smi")

    def get_available_governors(self) -> List[str]:
        raw = read_text("/sys/devices/system/cpu/cpu0/cpufreq/scaling_available_governors", "")
        return raw.split() if raw else ["powersave", "performance"]

    def get_available_epps(self) -> List[str]:
        raw = read_text("/sys/devices/system/cpu/cpu0/cpufreq/energy_performance_available_preferences", "")
        return raw.split() if raw else ["default", "performance", "balance_performance", "balance_power", "power"]

    def _find_dgpu_pci_dir(self) -> Optional[Path]:
        drm_root = Path("/sys/class/drm")
        if drm_root.is_dir():
            for card in sorted(drm_root.glob("card[0-9]*")):
                if "-" in card.name:
                    continue
                dev = card / "device"
                uev = read_text(dev / "uevent", "") or ""
                if "PCI_ID=10DE:" in uev.upper():
                    return dev.resolve()
        default_pci = Path("/sys/bus/pci/devices/0000:02:00.0")
        return default_pci if default_pci.exists() else None

    def set_turbo_boost(self, enabled: bool) -> Dict[str, Any]:
        intel_path = Path("/sys/devices/system/cpu/intel_pstate/no_turbo")
        if intel_path.exists():
            write_text(intel_path, "0" if enabled else "1")
            return {"turbo_boost": bool(enabled), "interface": "intel_pstate"}
        amd_path = Path("/sys/devices/system/cpu/cpufreq/boost")
        if amd_path.exists():
            write_text(amd_path, "1" if enabled else "0")
            return {"turbo_boost": bool(enabled), "interface": "cpufreq_boost"}
        raise HardwareAccessError("Neither intel_pstate/no_turbo nor cpufreq/boost is available on this kernel", code="not_available")

    def set_cpu_policy(
        self,
        *,
        governor: Optional[str] = None,
        epp: Optional[str] = None,
        p_max_mhz: Optional[int] = None,
        e_max_mhz: Optional[int] = None,
    ) -> Dict[str, Any]:
        applied: Dict[str, Any] = {}
        avail_govs = self.get_available_governors()
        avail_epps = self.get_available_epps()

        if governor is not None:
            gov = governor.strip()
            if gov not in avail_govs:
                raise HardwareAccessError(
                    f"Invalid CPU governor '{gov}'. Available: {', '.join(avail_govs)}",
                    code="invalid_param",
                )
            for cid in self._all_cores:
                p = Path(f"/sys/devices/system/cpu/cpu{cid}/cpufreq/scaling_governor")
                if p.exists():
                    write_text(p, gov)
            applied["governor"] = gov

        if epp is not None:
            epp_val = epp.strip()
            if epp_val not in avail_epps:
                raise HardwareAccessError(
                    f"Invalid Intel HWP EPP '{epp_val}'. Available: {', '.join(avail_epps)}",
                    code="invalid_param",
                )
            for cid in self._all_cores:
                p = Path(f"/sys/devices/system/cpu/cpu{cid}/cpufreq/energy_performance_preference")
                if p.exists():
                    write_text(p, epp_val)
            applied["epp"] = epp_val

        if p_max_mhz is not None:
            req_khz = int(p_max_mhz) * 1000
            clamped_vals: List[int] = []
            for cid in self._p_cores:
                base = Path(f"/sys/devices/system/cpu/cpu{cid}/cpufreq")
                if not base.is_dir():
                    continue
                hw_min = read_int(base / "cpuinfo_min_freq", 800_000) or 800_000
                hw_max = read_int(base / "cpuinfo_max_freq", 5_400_000) or 5_400_000
                target = max(hw_min, min(hw_max, req_khz))
                write_text(base / "scaling_max_freq", str(target))
                clamped_vals.append(target)
            if clamped_vals:
                applied["p_max_mhz"] = round(max(clamped_vals) / 1000.0)

        if e_max_mhz is not None:
            req_khz = int(e_max_mhz) * 1000
            clamped_vals = []
            for cid in self._e_cores:
                base = Path(f"/sys/devices/system/cpu/cpu{cid}/cpufreq")
                if not base.is_dir():
                    continue
                hw_min = read_int(base / "cpuinfo_min_freq", 800_000) or 800_000
                hw_max = read_int(base / "cpuinfo_max_freq", 4_700_000) or 4_700_000
                target = max(hw_min, min(hw_max, req_khz))
                write_text(base / "scaling_max_freq", str(target))
                clamped_vals.append(target)
            if clamped_vals:
                applied["e_max_mhz"] = round(max(clamped_vals) / 1000.0)

        return applied

    def set_core_online(self, core_id: int, online: bool) -> Dict[str, Any]:
        cid = int(core_id)
        if cid == 0 and not online:
            raise HardwareAccessError(
                "Refusing to offline CPU 0 (boot processor cannot be parked).",
                code="safety_blocked",
            )
        if cid not in self._all_cores:
            raise HardwareAccessError(f"CPU core {cid} does not exist on this system.", code="invalid_param")
        if cid == 0:
            return {"core_id": 0, "online": True}
        path = Path(f"/sys/devices/system/cpu/cpu{cid}/online")
        write_text(path, "1" if online else "0")
        return {"core_id": cid, "online": bool(online)}

    def set_core_clock(
        self,
        core_id: int,
        *,
        min_mhz: Optional[int] = None,
        max_mhz: Optional[int] = None,
        msr: Any = None,
    ) -> Dict[str, Any]:
        """Set per-core scaling_min/max_freq AND support above-stock OC targets (up to 6200 P / 5400 E) via MSR 0x1AD/0x650."""
        cid = int(core_id)
        if cid not in self._all_cores:
            raise HardwareAccessError(f"CPU core {cid} does not exist on this system.", code="invalid_param")
        base = Path(f"/sys/devices/system/cpu/cpu{cid}/cpufreq")
        if not base.is_dir():
            raise HardwareAccessError(f"cpufreq interface unavailable for CPU {cid} (core may be offline).", code="not_available")

        is_pcore = cid in self._p_cores
        oc_ceiling_mhz = 6200 if is_pcore else 5400

        hw_min = read_int(base / "cpuinfo_min_freq", 800_000) or 800_000
        hw_max = read_int(base / "cpuinfo_max_freq", 5_400_000 if is_pcore else 4_700_000) or (5_400_000 if is_pcore else 4_700_000)
        cur_min = read_int(base / "scaling_min_freq", hw_min) or hw_min
        cur_max = read_int(base / "scaling_max_freq", hw_max) or hw_max

        hw_min_mhz = round(hw_min / 1000.0)
        hw_max_mhz = round(hw_max / 1000.0)

        req_max_mhz = (
            max(hw_min_mhz, min(oc_ceiling_mhz, int(round(float(max_mhz)))))
            if max_mhz is not None
            else round(cur_max / 1000.0)
        )
        above_stock = req_max_mhz > hw_max_mhz

        t_min = max(hw_min, min(hw_max, int(round(float(min_mhz) * 1000)))) if min_mhz is not None else cur_min
        t_max_cpufreq = max(hw_min, min(hw_max, int(req_max_mhz * 1000)))
        if t_min > t_max_cpufreq:
            if min_mhz is not None and max_mhz is None:
                t_max_cpufreq = t_min
                req_max_mhz = round(t_max_cpufreq / 1000.0)
            elif max_mhz is not None and min_mhz is None:
                t_min = t_max_cpufreq
            else:
                t_min, t_max_cpufreq = t_max_cpufreq, t_min

        # Apply cpufreq scaling_min_freq & scaling_max_freq (always clamped to [hw_min, hw_max])
        cpufreq_note: Optional[str] = None
        try:
            if t_max_cpufreq >= cur_max:
                if t_max_cpufreq != cur_max or not above_stock:
                    write_text(base / "scaling_max_freq", str(t_max_cpufreq))
                if min_mhz is not None or t_min != cur_min:
                    write_text(base / "scaling_min_freq", str(t_min))
            else:
                if min_mhz is not None or t_min != cur_min:
                    write_text(base / "scaling_min_freq", str(t_min))
                write_text(base / "scaling_max_freq", str(t_max_cpufreq))
        except HardwareAccessError as exc:
            if not above_stock:
                raise
            cpufreq_note = exc.message

        applied_cpufreq_mhz = round(t_max_cpufreq / 1000.0)
        target_ratio = int(round(req_max_mhz / 100.0))
        msr_applied = False
        msr_note: Optional[str] = cpufreq_note

        if above_stock:
            if msr is not None:
                try:
                    if is_pcore:
                        msr.set_cpu_ratios(p_core_max_ratio=target_ratio, confirm=True)
                    else:
                        msr.set_cpu_ratios(e_core_max_ratio=target_ratio, confirm=True)
                    msr_applied = True
                    msr_note = f"MSR turbo ratio {target_ratio}x ({req_max_mhz} MHz) applied via {'0x1AD' if is_pcore else '0x650'}."
                except HardwareAccessError as exc:
                    msr_applied = False
                    msr_note = (
                        f"Target {req_max_mhz} MHz ({target_ratio}x) saved; cpufreq set to stock max {hw_max_mhz} MHz. "
                        f"Exceeding factory clock requires UEFI Secure Boot OFF + unlocked BIOS OC Lock ({exc.message})"
                    )
            else:
                msr_note = (
                    f"Target {req_max_mhz} MHz ({target_ratio}x) saved; exceeding stock {hw_max_mhz} MHz requires unlocked MSR."
                )

        return {
            "core_id": cid,
            "min_mhz": round(t_min / 1000.0),
            "max_mhz": applied_cpufreq_mhz,
            "applied_cpufreq_mhz": applied_cpufreq_mhz,
            "target_max_mhz": req_max_mhz,
            "target_ratio": target_ratio,
            "hw_min_mhz": hw_min_mhz,
            "hw_max_mhz": hw_max_mhz,
            "msr_applied": msr_applied,
            "msr_note": msr_note,
        }

    def reset_core_clocks(self) -> Dict[str, Any]:
        """Restore all online CPU cores' scaling_min/max_freq to factory cpuinfo_min/max_freq."""
        reset_count = 0
        for cid in self._all_cores:
            base = Path(f"/sys/devices/system/cpu/cpu{cid}/cpufreq")
            if not base.is_dir():
                continue
            hw_min = read_int(base / "cpuinfo_min_freq", 800_000) or 800_000
            hw_max = read_int(base / "cpuinfo_max_freq", 5_400_000) or 5_400_000
            write_text(base / "scaling_max_freq", str(hw_max))
            write_text(base / "scaling_min_freq", str(hw_min))
            reset_count += 1
        return {"reset": True, "cores_reset": reset_count}

    def set_rapl(
        self,
        *,
        pl1_w: Optional[float] = None,
        pl2_w: Optional[float] = None,
        pl4_w: Optional[float] = None,
        tau_s: Optional[float] = None,
        expert: bool = False,
    ) -> Dict[str, Any]:
        """Write clamped Intel RAPL PL1/PL2/PL4/Tau limits to MSR and MMIO powercap domains."""
        applied: Dict[str, Any] = {}
        pl1_hi = PL1_EXPERT_MAX_W if expert else PL1_MAX_W
        pl2_hi = PL2_EXPERT_MAX_W if expert else PL2_MAX_W
        pl4_hi = PL4_EXPERT_MAX_W if expert else PL4_MAX_W

        c_pl1: Optional[float] = None
        c_pl2: Optional[float] = None
        c_pl4: Optional[float] = None
        c_tau: Optional[float] = None

        if pl1_w is not None:
            c_pl1 = round(max(PL1_MIN_W, min(pl1_hi, float(pl1_w))), 1)
        if pl2_w is not None:
            c_pl2 = round(max(PL2_MIN_W, min(pl2_hi, float(pl2_w))), 1)
        if c_pl1 is not None and c_pl2 is not None and c_pl2 < c_pl1:
            c_pl2 = max(PL2_MIN_W, c_pl1)
        if pl4_w is not None:
            c_pl4 = round(max(PL4_MIN_W, min(pl4_hi, float(pl4_w))), 1)
        if tau_s is not None:
            c_tau = round(max(TAU_MIN_S, min(TAU_MAX_S, float(tau_s))), 2)

        domains = [
            Path("/sys/class/powercap/intel-rapl:0"),
            Path("/sys/class/powercap/intel-rapl-mmio:0"),
        ]
        existing = [d for d in domains if d.is_dir()]
        if not existing:
            raise HardwareAccessError("No Intel RAPL powercap domains found", code="not_available")

        written_domains: List[str] = []
        last_err: Optional[HardwareAccessError] = None
        for dom in existing:
            wrote_any = False
            try:
                if c_pl1 is not None:
                    write_text(dom / "constraint_0_power_limit_uw", str(int(c_pl1 * 1_000_000)))
                    applied["pl1_w"] = c_pl1
                    wrote_any = True
                if c_pl2 is not None and (dom / "constraint_1_power_limit_uw").exists():
                    write_text(dom / "constraint_1_power_limit_uw", str(int(c_pl2 * 1_000_000)))
                    applied["pl2_w"] = c_pl2
                    wrote_any = True
                if c_pl4 is not None and (dom / "constraint_2_power_limit_uw").exists():
                    write_text(dom / "constraint_2_power_limit_uw", str(int(c_pl4 * 1_000_000)))
                    applied["pl4_w"] = c_pl4
                    wrote_any = True
                if c_tau is not None and (dom / "constraint_0_time_window_us").exists():
                    write_text(dom / "constraint_0_time_window_us", str(int(c_tau * 1_000_000)))
                    applied["tau_s"] = c_tau
                    wrote_any = True
                if wrote_any:
                    written_domains.append(dom.name)
            except HardwareAccessError as exc:
                last_err = exc

        if not written_domains and last_err is not None:
            raise last_err
        applied["domains"] = written_domains
        return applied

    def set_pstate_controls(
        self,
        *,
        hwp_dynamic_boost: Optional[bool] = None,
        min_perf_pct: Optional[int] = None,
        max_perf_pct: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Write intel_pstate HWP Dynamic Boost and min/max performance percentage bounds."""
        base = Path("/sys/devices/system/cpu/intel_pstate")
        if not base.is_dir():
            raise HardwareAccessError("intel_pstate sysfs directory not available", code="not_available")

        applied: Dict[str, Any] = {}
        if hwp_dynamic_boost is not None:
            p = base / "hwp_dynamic_boost"
            if not p.exists():
                raise HardwareAccessError("intel_pstate/hwp_dynamic_boost not supported by kernel", code="not_available")
            write_text(p, "1" if hwp_dynamic_boost else "0")
            applied["hwp_dynamic_boost"] = bool(hwp_dynamic_boost)

        c_min = max(PERF_PCT_MIN, min(PERF_PCT_MAX, int(min_perf_pct))) if min_perf_pct is not None else None
        c_max = max(PERF_PCT_MIN, min(PERF_PCT_MAX, int(max_perf_pct))) if max_perf_pct is not None else None
        if c_min is not None and c_max is not None and c_min > c_max:
            c_min, c_max = c_max, c_min

        # Raise max before min if raising, lower min before max if lowering
        cur_max = read_int(base / "max_perf_pct", 100) or 100
        if c_max is not None and c_max >= cur_max:
            write_text(base / "max_perf_pct", str(c_max))
            applied["max_perf_pct"] = c_max
            c_max = None
        if c_min is not None:
            write_text(base / "min_perf_pct", str(c_min))
            applied["min_perf_pct"] = c_min
        if c_max is not None:
            write_text(base / "max_perf_pct", str(c_max))
            applied["max_perf_pct"] = c_max

        return applied

    def set_cluster_freq_bounds(
        self,
        *,
        p_min_mhz: Optional[int] = None,
        p_max_mhz: Optional[int] = None,
        e_min_mhz: Optional[int] = None,
        e_max_mhz: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Set scaling_min_freq and scaling_max_freq for P-Core and E-Core clusters."""
        applied: Dict[str, Any] = {}

        def _apply_cluster(cores: List[int], min_mhz: Optional[int], max_mhz: Optional[int], prefix: str) -> None:
            if min_mhz is None and max_mhz is None:
                return
            applied_mins: List[int] = []
            applied_maxs: List[int] = []
            for cid in cores:
                base = Path(f"/sys/devices/system/cpu/cpu{cid}/cpufreq")
                if not base.is_dir():
                    continue
                hw_min = read_int(base / "cpuinfo_min_freq", 800_000) or 800_000
                hw_max = read_int(base / "cpuinfo_max_freq", 5_400_000) or 5_400_000
                cur_max = read_int(base / "scaling_max_freq", hw_max) or hw_max
                t_min = max(hw_min, min(hw_max, int(min_mhz) * 1000)) if min_mhz is not None else None
                t_max = max(hw_min, min(hw_max, int(max_mhz) * 1000)) if max_mhz is not None else None
                if t_min is not None and t_max is not None and t_min > t_max:
                    t_min, t_max = t_max, t_min
                # Ensure max is raised before min if needed so kernel doesn't reject EINVAL
                if t_max is not None and t_max >= cur_max:
                    write_text(base / "scaling_max_freq", str(t_max))
                    applied_maxs.append(t_max)
                    t_max = None
                if t_min is not None:
                    write_text(base / "scaling_min_freq", str(t_min))
                    applied_mins.append(t_min)
                if t_max is not None:
                    write_text(base / "scaling_max_freq", str(t_max))
                    applied_maxs.append(t_max)
            if applied_mins:
                applied[f"{prefix}_min_mhz"] = round(min(applied_mins) / 1000.0)
            if applied_maxs:
                applied[f"{prefix}_max_mhz"] = round(max(applied_maxs) / 1000.0)

        _apply_cluster(self._p_cores, p_min_mhz, p_max_mhz, "p")
        _apply_cluster(self._e_cores, e_min_mhz, e_max_mhz, "e")
        return applied

    def set_cpu_oc(
        self,
        *,
        pl1_w: Optional[float] = None,
        pl2_w: Optional[float] = None,
        pl4_w: Optional[float] = None,
        tau_s: Optional[float] = None,
        hwp_dynamic_boost: Optional[bool] = None,
        min_perf_pct: Optional[int] = None,
        max_perf_pct: Optional[int] = None,
        p_min_mhz: Optional[int] = None,
        p_max_mhz: Optional[int] = None,
        e_min_mhz: Optional[int] = None,
        e_max_mhz: Optional[int] = None,
        turbo_boost: Optional[bool] = None,
        expert: bool = False,
    ) -> Dict[str, Any]:
        """Unified 275HX Overclocking Studio writer (RAPL PL1/PL2/PL4/Tau + P-State + Cluster clocks)."""
        applied: Dict[str, Any] = {}
        if any(v is not None for v in (pl1_w, pl2_w, pl4_w, tau_s)):
            applied["rapl"] = self.set_rapl(pl1_w=pl1_w, pl2_w=pl2_w, pl4_w=pl4_w, tau_s=tau_s, expert=expert)
        if turbo_boost is not None:
            applied.update(self.set_turbo_boost(bool(turbo_boost)))
        if any(v is not None for v in (hwp_dynamic_boost, min_perf_pct, max_perf_pct)):
            applied.update(
                self.set_pstate_controls(
                    hwp_dynamic_boost=hwp_dynamic_boost,
                    min_perf_pct=min_perf_pct,
                    max_perf_pct=max_perf_pct,
                )
            )
        if any(v is not None for v in (p_min_mhz, p_max_mhz, e_min_mhz, e_max_mhz)):
            applied.update(
                self.set_cluster_freq_bounds(
                    p_min_mhz=p_min_mhz,
                    p_max_mhz=p_max_mhz,
                    e_min_mhz=e_min_mhz,
                    e_max_mhz=e_max_mhz,
                )
            )
        return applied

    def read_cpu_oc_telemetry(self, msr: Any = None, igpu: Any = None) -> Dict[str, Any]:
        """Read full CPU OC state: MSR/MMIO RAPL + PL4, intel_pstate/AMD boost, P/E bounds, Uncore/Ring, iGPU, and MSR."""
        msr_dom = Path("/sys/class/powercap/intel-rapl:0")
        mmio_dom = Path("/sys/class/powercap/intel-rapl-mmio:0")

        def _uw_to_w(path: Path) -> Optional[float]:
            v = read_int(path)
            return round(v / 1_000_000.0, 1) if (v is not None and v > 0) else None

        pl1_w = _uw_to_w(msr_dom / "constraint_0_power_limit_uw")
        pl2_w = _uw_to_w(msr_dom / "constraint_1_power_limit_uw")
        tau_us = read_int(msr_dom / "constraint_0_time_window_us")
        tau_s = round(tau_us / 1_000_000.0, 2) if (tau_us is not None and tau_us > 0) else None

        mmio_pl1_w = _uw_to_w(mmio_dom / "constraint_0_power_limit_uw")
        mmio_pl2_w = _uw_to_w(mmio_dom / "constraint_1_power_limit_uw")
        pl4_w = _uw_to_w(mmio_dom / "constraint_2_power_limit_uw")

        pstate_dir = Path("/sys/devices/system/cpu/intel_pstate")
        hwp_db = read_int(pstate_dir / "hwp_dynamic_boost")
        min_perf = read_int(pstate_dir / "min_perf_pct")
        max_perf = read_int(pstate_dir / "max_perf_pct")
        no_turbo = read_int(pstate_dir / "no_turbo")
        if no_turbo is not None:
            turbo_on = (no_turbo == 0)
        else:
            amd_boost = read_int("/sys/devices/system/cpu/cpufreq/boost")
            turbo_on = True if amd_boost is None else (amd_boost == 1)

        def _cluster_range(cores: List[int], def_min: int, def_max: int) -> tuple[int, int]:
            mins: List[int] = []
            maxs: List[int] = []
            for cid in cores:
                b = Path(f"/sys/devices/system/cpu/cpu{cid}/cpufreq")
                mn = read_int(b / "scaling_min_freq")
                mx = read_int(b / "scaling_max_freq")
                if mn:
                    mins.append(mn)
                if mx:
                    maxs.append(mx)
            return (
                round(min(mins) / 1000.0) if mins else def_min,
                round(max(maxs) / 1000.0) if maxs else def_max,
            )

        p_min_mhz, p_max_mhz = _cluster_range(self._p_cores, 800, 5400)
        e_min_mhz, e_max_mhz = _cluster_range(self._e_cores, 800, 4700)

        msr_status = msr.get_msr_status() if msr is not None else {
            "lockdown_mode": "unknown",
            "msr_device_present": False,
            "msr_writable": False,
            "oc_locked": None,
            "can_write": False,
            "reason": "MSR module not initialized",
        }
        voltages = msr.read_voltage_offsets() if msr is not None else {
            "p_core": None,
            "igpu": None,
            "ring_cache": None,
            "system_agent": None,
            "e_core": None,
        }
        turbo_ratios = msr.read_turbo_ratios() if msr is not None else []
        ratio_summary = (
            msr.read_ratio_summary()
            if (msr is not None and hasattr(msr, "read_ratio_summary"))
            else {
                "p_core_max_ratio": 54,
                "p_core_all_ratio": 50,
                "e_core_max_ratio": 47,
                "e_core_all_ratio": 45,
            }
        )
        uncore_oc = (
            msr.read_uncore_oc()
            if (msr is not None and hasattr(msr, "read_uncore_oc"))
            else {
                "ring_min_ratio": 8,
                "ring_max_ratio": 42,
                "ring_mv": None,
                "sa_mv": None,
                "igpu_mv": None,
                "can_write": False,
                "reason": "MSR module not initialized",
            }
        )
        igpu_oc = igpu.get_status() if igpu is not None else {"available": False, "vendor": "none"}

        return {
            "pl1_w": pl1_w if pl1_w is not None else mmio_pl1_w,
            "pl2_w": pl2_w if pl2_w is not None else mmio_pl2_w,
            "pl4_w": pl4_w,
            "tau_s": tau_s,
            "mmio_pl1_w": mmio_pl1_w,
            "mmio_pl2_w": mmio_pl2_w,
            "hwp_dynamic_boost": bool(hwp_db) if hwp_db is not None else False,
            "min_perf_pct": min_perf if min_perf is not None else 15,
            "max_perf_pct": max_perf if max_perf is not None else 100,
            "p_min_mhz": p_min_mhz,
            "p_max_mhz": p_max_mhz,
            "e_min_mhz": e_min_mhz,
            "e_max_mhz": e_max_mhz,
            "turbo_boost": turbo_on,
            "ryzenadj_available": bool(shutil.which("ryzenadj")),
            "p_core_max_ratio": ratio_summary["p_core_max_ratio"],
            "p_core_all_ratio": ratio_summary["p_core_all_ratio"],
            "e_core_max_ratio": ratio_summary["e_core_max_ratio"],
            "e_core_all_ratio": ratio_summary["e_core_all_ratio"],
            "msr_status": msr_status,
            "voltage_offsets_mv": voltages,
            "turbo_ratios": turbo_ratios,
            "uncore_oc": uncore_oc,
            "igpu_oc": igpu_oc,
            "bounds": {
                "basic_pl1_w": [PL1_MIN_W, PL1_MAX_W],
                "basic_pl2_w": [PL2_MIN_W, PL2_MAX_W],
                "basic_pl4_w": [PL4_MIN_W, PL4_MAX_W],
                "expert_pl1_w": [PL1_MIN_W, PL1_EXPERT_MAX_W],
                "expert_pl2_w": [PL2_MIN_W, PL2_EXPERT_MAX_W],
                "expert_pl4_w": [PL4_MIN_W, PL4_EXPERT_MAX_W],
                "tau_s": [TAU_MIN_S, TAU_MAX_S],
            },
        }

    def set_gpu_pm(self, control: str, power_limit_w: Optional[float] = None) -> Dict[str, Any]:
        ctrl = control.strip().lower()
        if ctrl not in ("auto", "on"):
            raise HardwareAccessError("GPU runtime PM control must be 'auto' or 'on'", code="invalid_param")
        pci_dir = self._find_dgpu_pci_dir()
        if pci_dir is None:
            raise HardwareAccessError("Discrete NVIDIA GPU PCI device not found", code="not_available")
        write_text(pci_dir / "power/control", ctrl)
        result: Dict[str, Any] = {"control": ctrl, "pci": pci_dir.name}

        if power_limit_w is not None:
            uev = read_text(pci_dir / "uevent", "") or ""
            if "DRIVER=nvidia" in uev and self._nvidia_smi:
                clamped = int(round(max(45.0, min(175.0, float(power_limit_w)))))
                proc = subprocess.run(
                    [self._nvidia_smi, "-pl", str(clamped)],
                    capture_output=True,
                    text=True,
                    timeout=3.0,
                    check=False,
                )
                if proc.returncode != 0:
                    raise HardwareAccessError(
                        f"nvidia-smi -pl {clamped} failed: {(proc.stderr or proc.stdout).strip()}",
                        code="nvidia_smi_error",
                        hint="Requires root privileges and NVIDIA proprietary driver.",
                    )
                result["power_limit_w"] = clamped
        return result


class ProfileManager:
    """Persistent state & user profile manager (~/.config/helion/state.json & profiles.json)."""

    def __init__(self, config_dir: Optional[Path] = None) -> None:
        self._lock = threading.RLock()
        if config_dir is not None:
            self._dir = Path(config_dir)
        elif os.environ.get("HELION_CONFIG_DIR"):
            self._dir = Path(os.environ["HELION_CONFIG_DIR"])
        else:
            xdg = os.environ.get("XDG_CONFIG_HOME")
            base = Path(xdg) if xdg else (Path.home() / ".config")
            self._dir = base / "helion"

        self._state_path = self._dir / "state.json"
        self._profiles_path = self._dir / "profiles.json"
        self._oc_profiles_path = self._dir / "oc_profiles.json"
        self._state: Dict[str, Any] = {}
        self._user_profiles: Dict[str, Dict[str, Any]] = {}
        self._oc_data: Dict[str, Any] = {"startup_profile": None, "profiles": {}}
        self._load()

    def _ensure_dir(self) -> bool:
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
            return True
        except OSError:
            return False

    def _load(self) -> None:
        with self._lock:
            if self._state_path.is_file():
                try:
                    data = json.loads(self._state_path.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        self._state = data
                except (OSError, json.JSONDecodeError):
                    self._state = {}
            if self._profiles_path.is_file():
                try:
                    data = json.loads(self._profiles_path.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        self._user_profiles = data
                except (OSError, json.JSONDecodeError):
                    self._user_profiles = {}
            if self._oc_profiles_path.is_file():
                try:
                    data = json.loads(self._oc_profiles_path.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        profs = data.get("profiles")
                        startup = data.get("startup_profile")
                        self._oc_data = {
                            "startup_profile": str(startup) if isinstance(startup, str) and startup else None,
                            "profiles": profs if isinstance(profs, dict) else {},
                        }
                except (OSError, json.JSONDecodeError):
                    self._oc_data = {"startup_profile": None, "profiles": {}}

    def _save_json(self, path: Path, payload: Dict[str, Any]) -> None:
        if not self._ensure_dir():
            return
        try:
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
            tmp.replace(path)
        except OSError:
            pass

    def get_state(self) -> Dict[str, Any]:
        with self._lock:
            return json.loads(json.dumps(self._state))

    def update_state(self, patch: Dict[str, Any]) -> None:
        with self._lock:
            self._state.update(patch)
            self._save_json(self._state_path, self._state)

    def list_profiles(self) -> Dict[str, Dict[str, Any]]:
        with self._lock:
            merged: Dict[str, Dict[str, Any]] = {}
            for name, prof in BUILTIN_PROFILES.items():
                merged[name] = json.loads(json.dumps(prof))
            for name, prof in self._user_profiles.items():
                entry = json.loads(json.dumps(prof))
                entry["builtin"] = False
                merged[name] = entry
            return merged

    def get_profile(self, name: str) -> Optional[Dict[str, Any]]:
        profiles = self.list_profiles()
        if name in profiles:
            return profiles[name]
        # Case-insensitive convenience match
        lowered = name.strip().lower()
        for k, v in profiles.items():
            if k.lower() == lowered:
                return v
        return None

    def resolve_profile_name(self, name: str) -> Optional[str]:
        profiles = self.list_profiles()
        if name in profiles:
            return name
        lowered = name.strip().lower()
        for k in profiles:
            if k.lower() == lowered:
                return k
        return None

    def save_profile(self, name: str, snapshot_cfg: Dict[str, Any]) -> Dict[str, Any]:
        clean = name.strip()
        if not clean:
            raise HardwareAccessError("Profile name cannot be empty", code="invalid_param")
        if clean in BUILTIN_PROFILES:
            raise HardwareAccessError(
                f"Cannot overwrite built-in signature preset '{clean}'. Choose a custom name.",
                code="builtin_protected",
            )
        with self._lock:
            entry = json.loads(json.dumps(snapshot_cfg))
            entry["builtin"] = False
            self._user_profiles[clean] = entry
            self._save_json(self._profiles_path, self._user_profiles)
            return {"name": clean, "profile": entry}

    def delete_profile(self, name: str) -> Dict[str, Any]:
        clean = name.strip()
        if clean in BUILTIN_PROFILES:
            raise HardwareAccessError(f"Cannot delete built-in preset '{clean}'.", code="builtin_protected")
        with self._lock:
            if clean not in self._user_profiles:
                raise HardwareAccessError(f"Custom profile '{clean}' not found.", code="not_found")
            del self._user_profiles[clean]
            self._save_json(self._profiles_path, self._user_profiles)
            return {"deleted": clean}

    # --- Saved Overclock Profiles (with optional Run on Startup) ---
    def list_oc_profiles(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "startup_profile": self._oc_data.get("startup_profile"),
                "profiles": json.loads(json.dumps(self._oc_data.get("profiles", {}))),
            }

    def get_oc_profile(self, name: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            profs = self._oc_data.get("profiles", {})
            if name in profs:
                return json.loads(json.dumps(profs[name]))
            low = name.strip().lower()
            for k, v in profs.items():
                if k.lower() == low:
                    return json.loads(json.dumps(v))
            return None

    def save_oc_profile(
        self,
        name: str,
        cfg: Dict[str, Any],
        *,
        run_on_startup: bool = False,
    ) -> Dict[str, Any]:
        clean = str(name).strip()
        if not clean:
            raise HardwareAccessError("OC profile name cannot be empty.", code="invalid_param")
        if len(clean) > 64:
            raise HardwareAccessError("OC profile name must be 64 characters or fewer.", code="invalid_param")
        with self._lock:
            profs = self._oc_data.setdefault("profiles", {})
            entry = json.loads(json.dumps(cfg))
            entry["name"] = clean
            profs[clean] = entry
            if run_on_startup:
                self._oc_data["startup_profile"] = clean
            elif self._oc_data.get("startup_profile") == clean:
                self._oc_data["startup_profile"] = None
            self._save_json(self._oc_profiles_path, self._oc_data)
            return {
                "name": clean,
                "profile": entry,
                "startup_profile": self._oc_data.get("startup_profile"),
                "profiles": json.loads(json.dumps(profs)),
            }

    def delete_oc_profile(self, name: str) -> Dict[str, Any]:
        clean = str(name).strip()
        with self._lock:
            profs = self._oc_data.get("profiles", {})
            if clean not in profs:
                raise HardwareAccessError(f"Saved OC profile '{clean}' not found.", code="not_found")
            del profs[clean]
            if self._oc_data.get("startup_profile") == clean:
                self._oc_data["startup_profile"] = None
            self._save_json(self._oc_profiles_path, self._oc_data)
            return {
                "deleted": clean,
                "startup_profile": self._oc_data.get("startup_profile"),
                "profiles": json.loads(json.dumps(profs)),
            }

    def set_startup_oc_profile(self, name: Optional[str]) -> Dict[str, Any]:
        with self._lock:
            if not name or not str(name).strip():
                self._oc_data["startup_profile"] = None
            else:
                clean = str(name).strip()
                if clean not in self._oc_data.get("profiles", {}):
                    raise HardwareAccessError(f"Saved OC profile '{clean}' not found.", code="not_found")
                self._oc_data["startup_profile"] = clean
            self._save_json(self._oc_profiles_path, self._oc_data)
            return {"startup_profile": self._oc_data.get("startup_profile")}
