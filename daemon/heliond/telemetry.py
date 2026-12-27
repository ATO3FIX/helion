"""Live hardware telemetry reader for Acer Predator Helios Neo 16 AI (PHN16-73)."""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import psutil

from .sysfs_utils import (
    detect_secure_boot,
    is_privileged,
    is_writable,
    parse_cpulist,
    parse_uevent,
    read_int,
    read_loaded_modules,
    read_os_pretty_name,
    read_text,
    read_text_checked,
)

# Known PCI vendor/device human-friendly labels for PHN16-73
KNOWN_GPU_NAMES: Dict[str, str] = {
    "8086:7D67": "Intel Arrow Lake-S Graphics",
    "10DE:2F58": "NVIDIA GeForce RTX 5070 Ti Mobile",
}


class TelemetryReader:
    """Thread-safe real-time hardware telemetry collector."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._rapl_prev: Dict[str, Tuple[int, float]] = {}
        self._rapl_last_watts: Dict[str, Optional[float]] = {}
        self._static_system: Optional[Dict[str, Any]] = None
        self._cpu_model: Optional[str] = None
        self._cpu_vendor: Optional[str] = None
        self._p_cores: set[int] = set()
        self._e_cores: set[int] = set()
        self._nvidia_smi_path: Optional[str] = shutil.which("nvidia-smi")
        self._secure_boot_cache: Optional[str] = None

        self._discover_cpu_topology()
        # Prime psutil per-cpu percentage counters so subsequent reads return live deltas
        try:
            psutil.cpu_percent(interval=None, percpu=True)
        except Exception:
            pass

    def _discover_cpu_topology(self) -> None:
        """Discover P-Cores vs E-Cores on Intel hybrid CPUs (Core Ultra 9 275HX)."""
        p_spec = read_text("/sys/devices/cpu_core/cpus")
        e_spec = read_text("/sys/devices/cpu_atom/cpus")
        self._p_cores = set(parse_cpulist(p_spec))
        self._e_cores = set(parse_cpulist(e_spec))

        if not self._p_cores and not self._e_cores:
            # Fallback: classify by cpuinfo_max_freq if hybrid sysfs isn't present
            freqs: Dict[int, int] = {}
            cpu_root = Path("/sys/devices/system/cpu")
            for entry in sorted(cpu_root.glob("cpu[0-9]*")):
                m = re.fullmatch(r"cpu(\d+)", entry.name)
                if not m:
                    continue
                cid = int(m.group(1))
                fmax = read_int(entry / "cpufreq/cpuinfo_max_freq")
                if fmax is not None:
                    freqs[cid] = fmax
            if freqs:
                unique = sorted(set(freqs.values()))
                if len(unique) >= 2:
                    threshold = (unique[0] + unique[-1]) / 2.0
                    for cid, fmax in freqs.items():
                        if fmax >= threshold:
                            self._p_cores.add(cid)
                        else:
                            self._e_cores.add(cid)
                else:
                    self._p_cores.update(freqs.keys())

    @property
    def p_cores(self) -> List[int]:
        return sorted(self._p_cores)

    @property
    def e_cores(self) -> List[int]:
        return sorted(self._e_cores)

    def get_system_info(self) -> Dict[str, Any]:
        """Read DMI, OS, kernel, and live uptime."""
        if self._static_system is None:
            self._static_system = {
                "product_name": read_text("/sys/class/dmi/id/product_name", "Unknown") or "Unknown",
                "board_name": read_text("/sys/class/dmi/id/board_name", "Unknown") or "Unknown",
                "bios_version": read_text("/sys/class/dmi/id/bios_version", "Unknown") or "Unknown",
                "kernel": platform.release(),
                "os_name": read_os_pretty_name(),
            }
        uptime_sec = 0
        raw_up = read_text("/proc/uptime")
        if raw_up:
            try:
                uptime_sec = int(float(raw_up.split()[0]))
            except (ValueError, IndexError):
                uptime_sec = int(max(0.0, time.time() - psutil.boot_time()))
        info = dict(self._static_system)
        info["uptime_sec"] = uptime_sec
        return info

    def _get_cpu_model(self) -> str:
        if self._cpu_model is not None:
            return self._cpu_model
        raw = read_text("/proc/cpuinfo", "")
        if raw:
            for line in raw.splitlines():
                if line.lower().startswith("model name"):
                    _, val = line.split(":", 1)
                    self._cpu_model = val.strip()
                    return self._cpu_model
        self._cpu_model = platform.processor() or "Unknown CPU"
        return self._cpu_model

    def _get_cpu_vendor(self) -> str:
        if self._cpu_vendor is not None:
            return self._cpu_vendor
        raw = read_text("/proc/cpuinfo", "")
        if raw:
            for line in raw.splitlines():
                if line.lower().startswith("vendor_id"):
                    val = line.split(":", 1)[1].strip().lower()
                    if "intel" in val:
                        self._cpu_vendor = "intel"
                    elif "amd" in val:
                        self._cpu_vendor = "amd"
                    else:
                        self._cpu_vendor = "other"
                    return self._cpu_vendor
        self._cpu_vendor = "other"
        return self._cpu_vendor

    def _read_coretemp_map(self) -> Tuple[Optional[float], Dict[int, float]]:
        """Read Intel coretemp OR AMD k10temp/zenpower hwmon -> (package_temp_c, {topology_core_id: temp_c})."""
        pkg_temp: Optional[float] = None
        core_temps: Dict[int, float] = {}
        hwmon_root = Path("/sys/class/hwmon")
        if not hwmon_root.is_dir():
            return pkg_temp, core_temps

        for hdir in sorted(hwmon_root.iterdir()):
            hname = (read_text(hdir / "name") or "").lower()
            if hname == "coretemp":
                for lbl_path in hdir.glob("temp*_label"):
                    label = read_text(lbl_path, "") or ""
                    inp_path = Path(str(lbl_path).replace("_label", "_input"))
                    val_mc = read_int(inp_path)
                    if val_mc is None:
                        continue
                    temp_c = round(val_mc / 1000.0, 1)
                    if label.startswith("Package id"):
                        if pkg_temp is None or temp_c > pkg_temp:
                            pkg_temp = temp_c
                    elif label.startswith("Core "):
                        try:
                            cid = int(label.split()[1])
                            core_temps[cid] = temp_c
                        except (ValueError, IndexError):
                            pass
            elif hname in ("k10temp", "zenpower"):
                # AMD Ryzen Tctl / Tdie / Tccd1 / Tccd2
                for inp_path in sorted(hdir.glob("temp*_input")):
                    val_mc = read_int(inp_path)
                    if val_mc is None:
                        continue
                    temp_c = round(val_mc / 1000.0, 1)
                    lbl_path = Path(str(inp_path).replace("_input", "_label"))
                    label = (read_text(lbl_path, "") or "").lower()
                    if label in ("tdie", "tctl") or (pkg_temp is None and label == ""):
                        if label == "tdie" or pkg_temp is None:
                            pkg_temp = temp_c
        return pkg_temp, core_temps

    def _read_rapl(self) -> Dict[str, Optional[float]]:
        """Compute instantaneous Intel RAPL power (W) and read PL1/PL2/Tau limits."""
        now = time.monotonic()
        result: Dict[str, Optional[float]] = {
            "package_w": None,
            "core_w": None,
            "uncore_w": None,
            "psys_w": None,
            "pl1_w": None,
            "pl2_w": None,
            "tau_s": None,
        }
        powercap = Path("/sys/class/powercap")
        if not powercap.is_dir():
            return result

        # Prefer primary MSR intel-rapl domains; read MMIO fallback for PL1/PL2 if needed
        domain_map = {
            "package-0": "package_w",
            "core": "core_w",
            "uncore": "uncore_w",
            "psys": "psys_w",
        }

        for entry in sorted(powercap.glob("intel-rapl:*")):
            if not entry.is_dir():
                continue
            name = read_text(entry / "name")
            if not name or name not in domain_map:
                continue
            key = domain_map[name]

            # Read energy counter (gracefully handle EACCES when unprivileged)
            energy_str, err = read_text_checked(entry / "energy_uj")
            if err is None and energy_str is not None:
                try:
                    energy_uj = int(energy_str)
                    max_range = read_int(entry / "max_energy_range_uj") or 0
                    prev = self._rapl_prev.get(entry.name)
                    if prev is not None:
                        prev_e, prev_t = prev
                        dt = now - prev_t
                        if dt >= 0.05:
                            delta_uj = energy_uj - prev_e
                            if delta_uj < 0 and max_range > 0:
                                delta_uj += max_range
                            if delta_uj >= 0:
                                watts = round((delta_uj / 1_000_000.0) / dt, 2)
                                self._rapl_last_watts[key] = watts
                            self._rapl_prev[entry.name] = (energy_uj, now)
                    else:
                        self._rapl_prev[entry.name] = (energy_uj, now)
                    result[key] = self._rapl_last_watts.get(key)
                except ValueError:
                    pass

            # Read package-0 PL1, PL2, Tau
            if name == "package-0" and entry.name == "intel-rapl:0":
                pl1_uw = read_int(entry / "constraint_0_power_limit_uw")
                pl2_uw = read_int(entry / "constraint_1_power_limit_uw")
                tau_us = read_int(entry / "constraint_0_time_window_us")
                if pl1_uw is not None and pl1_uw > 0:
                    result["pl1_w"] = round(pl1_uw / 1_000_000.0, 1)
                if pl2_uw is not None and pl2_uw > 0:
                    result["pl2_w"] = round(pl2_uw / 1_000_000.0, 1)
                if tau_us is not None and tau_us > 0:
                    result["tau_s"] = round(tau_us / 1_000_000.0, 2)

        # Fallback PL1/PL2 from intel-rapl-mmio:0 if MSR constraints were unavailable
        if result["pl1_w"] is None:
            mmio = powercap / "intel-rapl-mmio:0"
            if mmio.is_dir():
                pl1_uw = read_int(mmio / "constraint_0_power_limit_uw")
                pl2_uw = read_int(mmio / "constraint_1_power_limit_uw")
                tau_us = read_int(mmio / "constraint_0_time_window_us")
                if pl1_uw:
                    result["pl1_w"] = round(pl1_uw / 1_000_000.0, 1)
                if pl2_uw and result["pl2_w"] is None:
                    result["pl2_w"] = round(pl2_uw / 1_000_000.0, 1)
                if tau_us and result["tau_s"] is None:
                    result["tau_s"] = round(tau_us / 1_000_000.0, 2)

        return result

    def get_cpu_telemetry(self, *, core_targets: Optional[Dict[int, int]] = None) -> Dict[str, Any]:
        """Collect per-core frequencies, loads, temperatures, policy, and RAPL telemetry."""
        cpu_root = Path("/sys/devices/system/cpu")
        pkg_temp, coretemp_by_core_id = self._read_coretemp_map()

        # Fallback package temp from thermal_zone x86_pkg_temp
        if pkg_temp is None:
            for tz in Path("/sys/class/thermal").glob("thermal_zone*"):
                if read_text(tz / "type") == "x86_pkg_temp":
                    t = read_int(tz / "temp")
                    if t is not None:
                        pkg_temp = round(t / 1000.0, 1)
                    break

        # Enumerate all logical CPUs present (including offline ones!)
        cpu_ids: List[int] = []
        for entry in cpu_root.iterdir():
            m = re.fullmatch(r"cpu(\d+)", entry.name)
            if m:
                cpu_ids.append(int(m.group(1)))
        cpu_ids.sort()

        # Per-CPU usage from psutil (maps to currently online CPUs in order)
        try:
            online_usages = psutil.cpu_percent(interval=None, percpu=True)
        except Exception:
            online_usages = []

        online_idx = 0
        cores: List[Dict[str, Any]] = []
        online_freqs: List[float] = []
        overall_max_mhz = 0.0
        overall_min_mhz = float("inf")

        for cid in cpu_ids:
            cdir = cpu_root / f"cpu{cid}"
            if cid == 0:
                online = True
            else:
                online_val = read_int(cdir / "online")
                online = True if online_val is None else (online_val == 1)

            kind = "P" if cid in self._p_cores else ("E" if cid in self._e_cores else "P")
            usage = 0.0
            if online:
                if online_idx < len(online_usages):
                    usage = round(float(online_usages[online_idx]), 1)
                online_idx += 1

            freq_khz = read_int(cdir / "cpufreq/scaling_cur_freq") if online else None
            max_khz = read_int(cdir / "cpufreq/scaling_max_freq") or read_int(cdir / "cpufreq/cpuinfo_max_freq")
            min_khz = read_int(cdir / "cpufreq/scaling_min_freq") or read_int(cdir / "cpufreq/cpuinfo_min_freq")
            hw_max_khz = read_int(cdir / "cpufreq/cpuinfo_max_freq")
            hw_min_khz = read_int(cdir / "cpufreq/cpuinfo_min_freq")

            freq_mhz = round(freq_khz / 1000.0, 1) if freq_khz else 0.0
            max_mhz = round((max_khz or 0) / 1000.0, 1)
            min_mhz = round((min_khz or 0) / 1000.0, 1)
            hw_max_mhz = round((hw_max_khz or max_khz or 0) / 1000.0, 1)
            hw_min_mhz = round((hw_min_khz or min_khz or 800000) / 1000.0, 1)
            amd_hp = read_int(cdir / "cpufreq/amd_pstate_highest_perf")
            favored = bool((kind == "P" and hw_max_mhz >= 5400.0) or (amd_hp is not None and amd_hp > 166))

            if online and freq_mhz > 0:
                online_freqs.append(freq_mhz)
            if hw_max_mhz > overall_max_mhz:
                overall_max_mhz = hw_max_mhz
            if min_mhz > 0 and min_mhz < overall_min_mhz:
                overall_min_mhz = min_mhz

            # Map logical CPU -> physical core_id -> coretemp label "Core <core_id>"
            topo_core_id = read_int(cdir / "topology/core_id")
            temp_c: Optional[float] = None
            if topo_core_id is not None and topo_core_id in coretemp_by_core_id:
                temp_c = coretemp_by_core_id[topo_core_id]
            elif cid in coretemp_by_core_id:
                temp_c = coretemp_by_core_id[cid]

            target_max = float(core_targets[cid]) if (core_targets and cid in core_targets) else max_mhz

            cores.append(
                {
                    "id": cid,
                    "kind": kind,
                    "online": online,
                    "freq_mhz": freq_mhz,
                    "max_mhz": max_mhz,
                    "min_mhz": min_mhz,
                    "hw_min_mhz": hw_min_mhz,
                    "hw_max_mhz": hw_max_mhz,
                    "target_max_mhz": target_max,
                    "favored": favored,
                    "usage_percent": usage,
                    "temp_c": temp_c,
                }
            )

        avg_freq = round(sum(online_freqs) / len(online_freqs), 1) if online_freqs else 0.0
        total_usage = (
            round(sum(c["usage_percent"] for c in cores if c["online"]) / max(1, sum(1 for c in cores if c["online"])), 1)
            if cores
            else 0.0
        )

        governor = read_text("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor", "unknown") or "unknown"
        epp = read_text("/sys/devices/system/cpu/cpu0/cpufreq/energy_performance_preference", "unknown") or "unknown"
        no_turbo = read_int("/sys/devices/system/cpu/intel_pstate/no_turbo")
        if no_turbo is not None:
            turbo_enabled = (no_turbo == 0)
        else:
            amd_boost = read_int("/sys/devices/system/cpu/cpufreq/boost")
            turbo_enabled = True if amd_boost is None else (amd_boost == 1)

        return {
            "model": self._get_cpu_model(),
            "vendor": self._get_cpu_vendor(),
            "usage_percent": total_usage,
            "package_temp_c": pkg_temp,
            "avg_freq_mhz": avg_freq,
            "max_freq_mhz": overall_max_mhz if overall_max_mhz > 0 else 5400.0,
            "min_freq_mhz": overall_min_mhz if overall_min_mhz < float("inf") else 800.0,
            "governor": governor,
            "epp": epp,
            "turbo_enabled": turbo_enabled,
            "rapl": self._read_rapl(),
            "cores": cores,
        }

    def _query_nvidia_smi(self) -> Dict[str, Optional[float]]:
        """Query live RTX GPU metrics via nvidia-smi when proprietary nvidia driver is active."""
        metrics: Dict[str, Optional[float]] = {
            "temp_c": None,
            "power_w": None,
            "power_limit_w": None,
            "usage_percent": None,
            "vram_used_mb": None,
            "vram_total_mb": None,
            "clock_mhz": None,
        }
        if not self._nvidia_smi_path:
            return metrics
        try:
            proc = subprocess.run(
                [
                    self._nvidia_smi_path,
                    "--query-gpu=temperature.gpu,power.draw,power.limit,utilization.gpu,memory.used,memory.total,clocks.current.graphics",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            if proc.returncode != 0 or not proc.stdout.strip():
                return metrics
            parts = [p.strip() for p in proc.stdout.strip().splitlines()[0].split(",")]
            keys = [
                "temp_c",
                "power_w",
                "power_limit_w",
                "usage_percent",
                "vram_used_mb",
                "vram_total_mb",
                "clock_mhz",
            ]
            for k, raw in zip(keys, parts):
                if raw and raw.lower() not in ("n/a", "[n/a]", "[not supported]"):
                    try:
                        metrics[k] = round(float(raw), 1)
                    except ValueError:
                        pass
        except (OSError, subprocess.SubprocessError):
            pass
        return metrics

    def get_gpu_telemetry(self, *, skip_nvidia_smi: bool = False) -> Dict[str, Any]:
        """Inspect Intel Arrow Lake-S iGPU and NVIDIA GeForce RTX 5070 Ti Mobile via DRM/PCI sysfs."""
        igpu: Dict[str, Any] = {
            "name": "Intel Arrow Lake-S Graphics",
            "driver": "unknown",
            "pci": "00:02.0",
            "status": "unknown",
        }
        dgpu: Dict[str, Any] = {
            "name": "NVIDIA GeForce RTX 5070 Ti Mobile",
            "driver": "unknown",
            "pci": "02:00.0",
            "runtime_status": "unknown",
            "temp_c": None,
            "power_w": None,
            "power_limit_w": None,
            "usage_percent": None,
            "vram_used_mb": None,
            "vram_total_mb": None,
            "clock_mhz": None,
        }

        drm_root = Path("/sys/class/drm")
        if drm_root.is_dir():
            for card in sorted(drm_root.glob("card[0-9]*")):
                if "-" in card.name:
                    continue
                dev_dir = card / "device"
                if not dev_dir.exists():
                    continue
                uev = parse_uevent(dev_dir / "uevent")
                pci_id = uev.get("PCI_ID", "").upper()
                driver = uev.get("DRIVER", "unknown")
                slot = uev.get("PCI_SLOT_NAME", "")
                short_pci = slot[5:] if slot.startswith("0000:") else slot
                rt_status = read_text(dev_dir / "power/runtime_status", "unknown") or "unknown"

                if pci_id.startswith("8086:"):
                    igpu = {
                        "name": KNOWN_GPU_NAMES.get(pci_id, f"Intel Integrated Graphics ({pci_id})"),
                        "driver": driver,
                        "pci": short_pci or "00:02.0",
                        "status": rt_status,
                    }
                    gt_cur = read_int(card / "gt_cur_freq_mhz") or read_int(card / "gt_act_freq_mhz")
                    if gt_cur is not None:
                        igpu["clock_mhz"] = gt_cur
                elif pci_id.startswith("10DE:"):
                    dgpu["name"] = KNOWN_GPU_NAMES.get(pci_id, f"NVIDIA Discrete GPU ({pci_id})")
                    dgpu["driver"] = driver
                    dgpu["pci"] = short_pci or "02:00.0"
                    dgpu["runtime_status"] = rt_status

                    # Only query live dGPU registers/nvidia-smi if driver is nvidia or dGPU is active
                    # AND skip_nvidia_smi is False (when NVML RTD3 controller handles nvidia telemetry)
                    if driver == "nvidia" and rt_status != "suspended" and not skip_nvidia_smi:
                        nv = self._query_nvidia_smi()
                        dgpu.update(nv)
                    elif driver == "nouveau" and rt_status == "active":
                        hwmon_dir = dev_dir / "hwmon"
                        if hwmon_dir.is_dir():
                            for h in hwmon_dir.iterdir():
                                t_mc = read_int(h / "temp1_input")
                                if t_mc is not None:
                                    dgpu["temp_c"] = round(t_mc / 1000.0, 1)
                                p_uw = read_int(h / "power1_input")
                                if p_uw is not None:
                                    dgpu["power_w"] = round(p_uw / 1_000_000.0, 1)
                                break
                elif pci_id.startswith("1002:"):
                    # AMD Radeon iGPU or dGPU (amdgpu)
                    busy = read_int(dev_dir / "gpu_busy_percent")
                    vram_used = read_int(dev_dir / "mem_info_vram_used")
                    vram_total = read_int(dev_dir / "mem_info_vram_total")
                    amd_temp = None
                    amd_pwr = None
                    amd_cap = None
                    hwmon_dir = dev_dir / "hwmon"
                    if hwmon_dir.is_dir():
                        for h in hwmon_dir.iterdir():
                            t_mc = read_int(h / "temp2_input") or read_int(h / "temp1_input")
                            if t_mc is not None:
                                amd_temp = round(t_mc / 1000.0, 1)
                            p_uw = read_int(h / "power1_average") or read_int(h / "power1_input")
                            if p_uw is not None:
                                amd_pwr = round(p_uw / 1_000_000.0, 1)
                            cap_uw = read_int(h / "power1_cap")
                            if cap_uw is not None:
                                amd_cap = round(cap_uw / 1_000_000.0, 1)
                            break
                    if vram_total and vram_total >= 4 * (1024 ** 3):
                        dgpu.update(
                            {
                                "name": f"AMD Radeon Discrete GPU ({pci_id})",
                                "driver": driver,
                                "pci": short_pci,
                                "runtime_status": rt_status,
                                "temp_c": amd_temp,
                                "power_w": amd_pwr,
                                "power_limit_w": amd_cap,
                                "usage_percent": float(busy) if busy is not None else None,
                                "vram_used_mb": round(vram_used / (1024.0 * 1024.0), 1) if vram_used is not None else None,
                                "vram_total_mb": round(vram_total / (1024.0 * 1024.0), 1),
                            }
                        )
                    elif igpu["driver"] == "unknown":
                        igpu = {
                            "name": f"AMD Radeon Integrated Graphics ({pci_id})",
                            "driver": driver,
                            "pci": short_pci,
                            "status": rt_status,
                        }

        return {"igpu": igpu, "dgpu": dgpu}

    def get_thermals_telemetry(self) -> Dict[str, Any]:
        """Read all thermal zones, dual DDR5 spd5118 DIMMs, dual NVMe SSDs, and Wi-Fi sensor."""
        zones: List[Dict[str, Any]] = []
        wifi_temp_c: Optional[float] = None

        tz_root = Path("/sys/class/thermal")
        if tz_root.is_dir():
            tz_dirs = sorted(
                tz_root.glob("thermal_zone*"),
                key=lambda p: int(re.sub(r"\D", "", p.name) or "0"),
            )
            for tz in tz_dirs:
                ztype = read_text(tz / "type")
                t_mc = read_int(tz / "temp")
                if not ztype or t_mc is None:
                    continue
                temp_c = round(t_mc / 1000.0, 1)
                zones.append({"name": ztype, "temp_c": temp_c})
                if ztype.startswith("iwlwifi"):
                    wifi_temp_c = temp_c

        dimms: List[Dict[str, Any]] = []
        nvme_list: List[Dict[str, Any]] = []
        hwmon_root = Path("/sys/class/hwmon")
        if hwmon_root.is_dir():
            hw_dirs = sorted(
                hwmon_root.glob("hwmon*"),
                key=lambda p: int(re.sub(r"\D", "", p.name) or "0"),
            )
            dimm_labels = ["A", "B", "C", "D"]
            dimm_idx = 0
            nvme_idx = 0
            for hdir in hw_dirs:
                hname = read_text(hdir / "name", "")
                if hname == "spd5118":
                    t_mc = read_int(hdir / "temp1_input")
                    if t_mc is not None:
                        slot = dimm_labels[dimm_idx] if dimm_idx < len(dimm_labels) else str(dimm_idx)
                        dimms.append(
                            {
                                "name": f"DDR5 DIMM {slot}",
                                "temp_c": round(t_mc / 1000.0, 1),
                            }
                        )
                        dimm_idx += 1
                elif hname == "nvme":
                    t_mc = read_int(hdir / "temp1_input")
                    if t_mc is not None:
                        dev_target = ""
                        try:
                            dev_target = os.path.basename(os.path.realpath(hdir / "device"))
                        except OSError:
                            pass
                        label = f"NVMe {nvme_idx}"
                        if dev_target.startswith("nvme"):
                            label = f"NVMe {dev_target.replace('nvme', '')}"
                        nvme_list.append(
                            {
                                "name": label,
                                "temp_c": round(t_mc / 1000.0, 1),
                            }
                        )
                        nvme_idx += 1
                elif hname and hname.startswith("iwlwifi") and wifi_temp_c is None:
                    t_mc = read_int(hdir / "temp1_input")
                    if t_mc is not None:
                        wifi_temp_c = round(t_mc / 1000.0, 1)

        return {
            "zones": zones,
            "dimms": dimms,
            "nvme": nvme_list,
            "wifi_temp_c": wifi_temp_c,
        }

    def get_memory_telemetry(self) -> Dict[str, Any]:
        """Read system RAM and swap telemetry via psutil."""
        vm = psutil.virtual_memory()
        sw = psutil.swap_memory()
        gb = 1024.0 ** 3
        return {
            "total_gb": round(vm.total / gb, 2),
            "used_gb": round(vm.used / gb, 2),
            "percent": round(float(vm.percent), 1),
            "swap_used_gb": round(sw.used / gb, 2),
        }

    def get_power_telemetry(
        self,
        battery_limiter: bool = False,
        usb_charging: bool = False,
        psys_w: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Read AC adapter, BAT1 battery stats (+W/-W signed power), and dual USB-C PD ports."""
        ps_root = Path("/sys/class/power_supply")
        ac_online = False
        bat_pct = 0
        bat_status = "Unknown"
        bat_power_w = 0.0
        signed_power_w = 0.0
        state_label = "Unknown"
        bat_voltage_v = 0.0
        bat_health_pct = 100.0
        bat_cycles = 0
        usbc_ports: List[Dict[str, Any]] = []

        if ps_root.is_dir():
            for pdir in sorted(ps_root.iterdir()):
                uev = parse_uevent(pdir / "uevent")
                ptype = uev.get("POWER_SUPPLY_TYPE", "")
                pname = pdir.name

                if ptype == "Mains" or pname.startswith("AC"):
                    if uev.get("POWER_SUPPLY_ONLINE") == "1":
                        ac_online = True

                elif ptype == "Battery" or pname.startswith("BAT"):
                    bat_status = uev.get("POWER_SUPPLY_STATUS", "Unknown")
                    low_st = bat_status.lower()
                    try:
                        bat_pct = int(uev.get("POWER_SUPPLY_CAPACITY", "0"))
                    except ValueError:
                        bat_pct = 0
                    try:
                        bat_cycles = int(uev.get("POWER_SUPPLY_CYCLE_COUNT", "0"))
                    except ValueError:
                        bat_cycles = 0

                    v_uv = read_int(pdir / "voltage_now")
                    if v_uv is not None:
                        bat_voltage_v = round(v_uv / 1_000_000.0, 2)

                    p_uw = read_int(pdir / "power_now")
                    i_ua = read_int(pdir / "current_now")
                    mag_w = 0.0
                    if p_uw is not None:
                        mag_w = round(abs(p_uw) / 1_000_000.0, 2)
                    elif i_ua is not None and v_uv is not None:
                        mag_w = round((abs(i_ua) * v_uv) / 1_000_000_000_000.0, 2)

                    if low_st == "charging":
                        signed_power_w = mag_w
                        bat_power_w = mag_w
                        state_label = "Charging"
                    elif low_st == "discharging":
                        signed_power_w = -mag_w if mag_w > 0 else 0.0
                        bat_power_w = signed_power_w
                        state_label = "Discharging"
                    elif low_st == "full":
                        signed_power_w = 0.0
                        bat_power_w = 0.0
                        state_label = "Full"
                    else:
                        signed_power_w = 0.0
                        bat_power_w = 0.0
                        state_label = "AC Bypass"

                    full = read_int(pdir / "charge_full") or read_int(pdir / "energy_full")
                    design = read_int(pdir / "charge_full_design") or read_int(pdir / "energy_full_design")
                    if full and design and design > 0:
                        bat_health_pct = round(min(100.0, (full / design) * 100.0), 1)

                elif pname.startswith("ucsi-source-psy-") or ptype == "USB":
                    short_name = pname.replace("ucsi-source-psy-", "")
                    online = uev.get("POWER_SUPPLY_ONLINE") == "1"
                    v_uv = read_int(pdir / "voltage_now") or 0
                    usbc_ports.append(
                        {
                            "name": short_name,
                            "online": online,
                            "voltage_v": round(v_uv / 1_000_000.0, 2),
                        }
                    )

        return {
            "ac_online": ac_online,
            "battery_percent": bat_pct,
            "battery_status": bat_status,
            "state_label": state_label,
            "battery_power_w": bat_power_w,
            "signed_power_w": signed_power_w,
            "psys_w": psys_w,
            "battery_voltage_v": bat_voltage_v,
            "battery_health_pct": bat_health_pct,
            "battery_cycles": bat_cycles,
            "battery_limiter": battery_limiter,
            "usb_charging": usb_charging,
            "usbc_ports": usbc_ports,
        }

    def get_secure_boot(self) -> str:
        if self._secure_boot_cache is None:
            self._secure_boot_cache = detect_secure_boot()
        return self._secure_boot_cache

    def check_driver_features(
        self,
        driver_backend: str,
        driver_features: Dict[str, bool],
        rgb_hid_available: bool,
    ) -> Dict[str, Any]:
        """Build the `driver` block of the Telemetry Snapshot."""
        priv = is_privileged()
        rapl_writable = is_writable("/sys/class/powercap/intel-rapl:0/constraint_0_power_limit_uw") or is_writable(
            "/sys/class/powercap/intel-rapl-mmio:0/constraint_0_power_limit_uw"
        )
        cpu_freq_writable = is_writable("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor")
        mods = read_loaded_modules()
        module_loaded = any(m in mods for m in ("helion_ec", "linuwu_sense", "acer_wmi"))

        features = {
            "fan_control": bool(driver_features.get("fan_control", False)),
            "thermal_profile": bool(driver_features.get("thermal_profile", False)),
            "rgb_wmi": bool(driver_features.get("rgb_wmi", False)),
            "rgb_hid": bool(rgb_hid_available),
            "battery_limiter": bool(driver_features.get("battery_limiter", False)),
            "rapl_control": bool(rapl_writable),
            "cpu_freq_control": bool(cpu_freq_writable),
        }
        return {
            "backend": driver_backend,
            "version": driver_features.get("version", "none"),
            "privileged": priv,
            "module_loaded": module_loaded,
            "secure_boot": self.get_secure_boot(),
            "features": features,
        }

    def collect_snapshot(
        self,
        *,
        driver_block: Dict[str, Any],
        fans_block: Dict[str, Any],
        toggles_block: Dict[str, Any],
        rgb_block: Dict[str, Any],
        overclock_block: Optional[Dict[str, Any]] = None,
        core_targets: Optional[Dict[int, int]] = None,
    ) -> Dict[str, Any]:
        """Assemble the full CONTRACT.md Section 3 Telemetry Snapshot (+ Overclocking Studio block)."""
        with self._lock:
            cpu = self.get_cpu_telemetry(core_targets=core_targets)
            has_nvml_block = bool(overclock_block and isinstance(overclock_block.get("gpu"), dict))
            gpu = self.get_gpu_telemetry(skip_nvidia_smi=has_nvml_block)

            # Prefer zero-overhead RTD3-safe ctypes NVML telemetry for dGPU when provided
            if has_nvml_block and overclock_block is not None:
                nv = overclock_block["gpu"]
                if nv.get("available"):
                    dgpu = gpu["dgpu"]
                    if nv.get("sleeping") or dgpu.get("runtime_status") == "suspended":
                        dgpu["runtime_status"] = "suspended"
                        dgpu["sleeping"] = True
                        dgpu["temp_c"] = None
                        dgpu["power_w"] = 0.0
                        dgpu["usage_percent"] = 0.0
                        dgpu["clock_mhz"] = 0
                        dgpu["vram_used_mb"] = 0.0
                        if nv.get("vram_total_mb") is not None:
                            dgpu["vram_total_mb"] = nv["vram_total_mb"]
                        if nv.get("power_limit_w") is not None:
                            dgpu["power_limit_w"] = nv["power_limit_w"]
                    else:
                        dgpu["sleeping"] = False
                        for dst, src in (
                            ("temp_c", "temp_c"),
                            ("power_w", "power_w"),
                            ("power_limit_w", "power_limit_w"),
                            ("usage_percent", "usage_percent"),
                            ("vram_used_mb", "vram_used_mb"),
                            ("vram_total_mb", "vram_total_mb"),
                            ("clock_mhz", "gpu_clock_mhz"),
                        ):
                            if nv.get(src) is not None:
                                dgpu[dst] = nv[src]

            thermals = self.get_thermals_telemetry()
            memory = self.get_memory_telemetry()
            power = self.get_power_telemetry(
                battery_limiter=bool(toggles_block.get("battery_limiter", False)),
                usb_charging=bool(toggles_block.get("usb_charging", False)),
                psys_w=cpu.get("rapl", {}).get("psys_w"),
            )
            # Keep turbo_boost toggle aligned with real sysfs
            merged_toggles = dict(toggles_block)
            merged_toggles["turbo_boost"] = bool(cpu["turbo_enabled"])

            snap: Dict[str, Any] = {
                "timestamp": round(time.time(), 2),
                "system": self.get_system_info(),
                "driver": driver_block,
                "cpu": cpu,
                "gpu": gpu,
                "fans": fans_block,
                "thermals": thermals,
                "memory": memory,
                "power": power,
                "toggles": merged_toggles,
                "rgb": rgb_block,
            }
            if overclock_block is not None:
                snap["overclock"] = overclock_block
            return snap
