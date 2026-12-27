"""Sleek colorized CLI for HELION (helionctl / python3 -m heliond.cli)."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import __version__
from .controller import HelionClient
from .server import HelionDaemonServer


class Palette:
    """ANSI color helpers that automatically degrade when piped or --no-color."""

    def __init__(self, enabled: bool) -> None:
        self.on = enabled

    def _c(self, code: str, text: str) -> str:
        return f"\033[{code}m{text}\033[0m" if self.on else text

    def bold(self, t: str) -> str:
        return self._c("1", t)

    def dim(self, t: str) -> str:
        return self._c("2", t)

    def cyan(self, t: str) -> str:
        return self._c("96", t)

    def orange(self, t: str) -> str:
        return self._c("38;5;208", t)

    def amber(self, t: str) -> str:
        return self._c("93", t)

    def green(self, t: str) -> str:
        return self._c("92", t)

    def red(self, t: str) -> str:
        return self._c("91", t)

    def magenta(self, t: str) -> str:
        return self._c("95", t)

    def temp(self, c: Optional[float]) -> str:
        if c is None:
            return self.dim("N/A")
        s = f"{c:4.1f}°C"
        if c >= 85.0:
            return self.red(s)
        if c >= 70.0:
            return self.amber(s)
        if c >= 55.0:
            return self.orange(s)
        return self.cyan(s)

    def bar(self, pct: float, width: int = 16) -> str:
        clamped = max(0.0, min(100.0, pct))
        filled = int(round((clamped / 100.0) * width))
        raw = "█" * filled + "░" * (width - filled)
        if clamped >= 85:
            return self.red(raw)
        if clamped >= 65:
            return self.amber(raw)
        return self.cyan(raw)


def _fmt_uptime(sec: int) -> str:
    d, rem = divmod(sec, 86400)
    h, rem = divmod(rem, 3600)
    m, _ = divmod(rem, 60)
    return f"{d}d {h}h {m}m" if d else f"{h}h {m}m"


def _print_json(data: Any) -> None:
    print(json.dumps(data, indent=2))


def cmd_status(client: HelionClient, pal: Palette, as_json: bool) -> int:
    # Brief 80ms warmup for fresh single-shot CLI invocations so CPU% isn't 0.0
    _ = client.get_telemetry()
    if not client.via_daemon:
        time.sleep(0.08)
    snap = client.get_telemetry()
    if as_json:
        _print_json(snap)
        return 0

    sys_i = snap["system"]
    drv = snap["driver"]
    cpu = snap["cpu"]
    gpu = snap["gpu"]
    fans = snap["fans"]
    th = snap["thermals"]
    mem = snap["memory"]
    pwr = snap["power"]
    rgb = snap["rgb"]
    rapl = cpu["rapl"]

    p_cores = [c for c in cpu["cores"] if c["kind"] == "P"]
    e_cores = [c for c in cpu["cores"] if c["kind"] == "E"]

    print(pal.orange(pal.bold(f"HELION v{__version__}")) + pal.dim(f"  //  {sys_i['product_name']} ({sys_i['board_name']}, BIOS {sys_i['bios_version']})"))
    print(pal.dim(f"OS: {sys_i['os_name']} | Kernel: {sys_i['kernel']} | Uptime: {_fmt_uptime(sys_i['uptime_sec'])}"))
    backend_color = pal.green(drv["backend"]) if drv["backend"] == "helion_ec" else pal.amber(drv["backend"])
    priv_str = pal.green("root") if drv["privileged"] else pal.dim("user")
    sb_str = pal.amber(drv["secure_boot"]) if drv["secure_boot"] == "enabled" else pal.dim(drv["secure_boot"])
    via = pal.cyan(f"daemon:{client.socket_path}") if client.via_daemon else pal.dim("direct")
    print(f"Driver: {backend_color} ({drv['version']}) | Privilege: {priv_str} | Secure Boot: {sb_str} | Mode: {via}")
    print()

    # CPU
    print(pal.bold(pal.cyan("CPU SILICON")) + f"  {cpu['model']} ({len(p_cores)}P + {len(e_cores)}E cores)")
    print(
        f"  Load: {pal.bar(cpu['usage_percent'])} {cpu['usage_percent']:5.1f}%  |  Pkg Temp: {pal.temp(cpu['package_temp_c'])}  |  Avg Clock: {cpu['avg_freq_mhz']:6.0f} MHz"
    )
    turbo_s = pal.green("ON") if cpu["turbo_enabled"] else pal.amber("OFF")
    print(f"  Policy: gov={cpu['governor']}  epp={cpu['epp']}  turbo={turbo_s}")
    pkg_w = f"{rapl['package_w']:.1f}W" if rapl["package_w"] is not None else pal.dim("EACCES (root)")
    pl1_s = f"{rapl['pl1_w']:.0f}W" if rapl["pl1_w"] is not None else "N/A"
    pl2_s = f"{rapl['pl2_w']:.0f}W" if rapl["pl2_w"] is not None else "N/A"
    tau_s = f"{rapl['tau_s']:.1f}s" if rapl["tau_s"] is not None else "N/A"
    print(f"  RAPL:   Pkg={pkg_w}  |  PL1={pl1_s}  PL2={pl2_s}  Tau={tau_s}")
    p_avg = sum(c["freq_mhz"] for c in p_cores if c["online"]) / max(1, sum(1 for c in p_cores if c["online"]))
    e_avg = sum(c["freq_mhz"] for c in e_cores if c["online"]) / max(1, sum(1 for c in e_cores if c["online"]))
    p_temps = [c["temp_c"] for c in p_cores if c["temp_c"] is not None]
    e_temps = [c["temp_c"] for c in e_cores if c["temp_c"] is not None]
    p_tmax = max(p_temps) if p_temps else None
    e_tmax = max(e_temps) if e_temps else None
    print(f"  P-Core (0-7):  avg {p_avg:5.0f} MHz, peak {pal.temp(p_tmax)}  |  E-Core (8-23): avg {e_avg:5.0f} MHz, peak {pal.temp(e_tmax)}")
    print()

    # GPU
    ig = gpu["igpu"]
    dg = gpu["dgpu"]
    print(pal.bold(pal.cyan("GRAPHICS")))
    print(f"  iGPU [{ig['pci']}]: {ig['name']} ({ig['driver']}, {ig['status']})")
    d_extra = ""
    if dg["temp_c"] is not None:
        d_extra += f"  temp={pal.temp(dg['temp_c'])}"
    if dg["power_w"] is not None:
        d_extra += f"  pwr={dg['power_w']:.1f}W"
    if dg["vram_used_mb"] is not None and dg["vram_total_mb"] is not None:
        d_extra += f"  vram={dg['vram_used_mb']:.0f}/{dg['vram_total_mb']:.0f}MB"
    st_col = pal.dim(dg["runtime_status"]) if dg["runtime_status"] == "suspended" else pal.green(dg["runtime_status"])
    print(f"  dGPU [{dg['pci']}]: {dg['name']} ({dg['driver']}, {st_col}){d_extra}")
    print()

    # Thermals & Fans
    print(pal.bold(pal.cyan("THERMALS & COOLING")))
    if fans["telemetry_available"]:
        print(
            f"  Fans [{fans['mode']}]: CPU {fans['cpu_rpm']} RPM ({fans['cpu_pwm_pct']}%)  |  GPU {fans['gpu_rpm']} RPM ({fans['gpu_pwm_pct']}%)"
        )
    else:
        print(f"  Fans [{fans['mode']}]: " + pal.dim("telemetry unavailable (load helion_ec kernel driver for RPM/PWM)"))
    dimm_s = "  ".join(f"{d['name']}={pal.temp(d['temp_c'])}" for d in th["dimms"]) or pal.dim("none")
    nvme_s = "  ".join(f"{n['name']}={pal.temp(n['temp_c'])}" for n in th["nvme"]) or pal.dim("none")
    print(f"  Memory: {dimm_s}")
    print(f"  NVMe:   {nvme_s}  |  Wi-Fi: {pal.temp(th['wifi_temp_c'])}")
    chassis = [z for z in th["zones"] if z["name"] in ("TCPU", "TCPU_PCI", "SEN2", "SEN3", "SEN4", "SEN5", "acpitz")]
    if chassis:
        print("  Zones:  " + "  ".join(f"{z['name']}={pal.temp(z['temp_c'])}" for z in chassis))
    print()

    # Memory & Power
    print(pal.bold(pal.cyan("MEMORY & POWER")))
    print(f"  RAM:     {pal.bar(mem['percent'])} {mem['used_gb']:.1f} / {mem['total_gb']:.1f} GiB ({mem['percent']:.1f}%)  |  Swap: {mem['swap_used_gb']:.2f} GiB")
    ac_s = pal.green("AC Online") if pwr["ac_online"] else pal.amber("On Battery")
    print(
        f"  Battery: {pwr['battery_percent']}% ({pwr['battery_status']}) | {ac_s} | {pwr['battery_voltage_v']:.2f}V | {pwr['battery_power_w']:.1f}W | Health {pwr['battery_health_pct']:.1f}% ({pwr['battery_cycles']} cycles)"
    )
    usbc_s = "  ".join(
        f"{u['name']}={'ON ' + str(u['voltage_v']) + 'V' if u['online'] else 'idle'}" for u in pwr["usbc_ports"]
    )
    if usbc_s:
        print(f"  USB-C:   {usbc_s}")
    print()

    # RGB
    print(pal.bold(pal.cyan("RGB LIGHTING")))
    hid_s = ", ".join(
        f"{h['name']}({h['vid']}:{h['pid']} {'RW' if h['accessible'] else 'no-perm'})" for h in rgb["hid_devices"]
    )
    print(
        f"  Mode: {rgb['mode']} | Brightness: {rgb['brightness']}% | Zones: {' '.join(rgb['zones'])} | HID: {hid_s or 'none'}"
    )
    return 0


def cmd_lab(client: HelionClient, pal: Palette, as_json: bool) -> int:
    resp = client.dispatch_action("get_hardware_lab", {})
    if not resp.get("ok"):
        print(pal.red(f"Error: {resp.get('error')}"), file=sys.stderr)
        return 1
    lab = resp["result"]
    if as_json:
        _print_json(lab)
        return 0

    ks = lab["kernel_status"]
    print(pal.orange(pal.bold("HELION UNLIMITED HARDWARE LAB")))
    print(f"Backend: {ks['driver_backend']} | Privileged: {ks['privileged']} | Secure Boot: {ks['secure_boot']}")
    loaded = [m for m, on in ks["modules"].items() if on]
    missing = [m for m, on in ks["modules"].items() if not on]
    print(f"Loaded modules:  {pal.green(', '.join(loaded) or 'none')}")
    print(f"Absent modules:  {pal.dim(', '.join(missing) or 'none')}")
    print()

    print(pal.bold(pal.cyan(f"WMI BUS DEVICES ({len(lab['wmi_devices'])})")))
    for w in lab["wmi_devices"]:
        tag = pal.green("★") if "Acer WMI Gaming" in w["description"] or "Battery Health" in w["description"] else pal.dim("•")
        drv = f" [{w['driver']}]" if w["driver"] else ""
        print(f"  {tag} {w['guid']} ({w['acpi_bus']}){drv} — {w['description']}")
    print()

    print(pal.bold(pal.cyan(f"HIDRAW CONTROLLERS ({len(lab['hidraw_devices'])})")))
    for h in lab["hidraw_devices"]:
        acc = pal.green("RW") if h["accessible"] else pal.amber("no-perm")
        mark = pal.orange(" [Predator RGB]") if h.get("is_predator_rgb") else ""
        print(f"  • {h['path']}  {h['vid']}:{h['pid']}  {h['name']} ({h['driver']}) [{acc}]{mark}")
    print()

    print(pal.bold(pal.cyan(f"RAPL POWERCAP DOMAINS ({len(lab['rapl_domains'])})")))
    for r in lab["rapl_domains"]:
        er = pal.green("readable") if r["energy_readable"] else pal.amber(r["energy_error"] or "unreadable")
        print(f"  • {r['id']:18s} ({r['name']:10s}) energy={er}  PL1={r['pl1_w']}W  PL2={r['pl2_w']}W  Tau={r['tau_s']}s")
    print()

    print(pal.bold(pal.cyan(f"THERMAL ZONES ({len(lab['thermal_zones'])}) & COOLING DEVICES ({len(lab['cooling_devices'])})")))
    print("  " + ", ".join(f"{z['type']}={z['temp_c']}°C" for z in lab["thermal_zones"]))
    print(f"  PCIe devices enumerated: {len(lab['pcie_devices'])}")
    return 0


def cmd_doctor(client: HelionClient, pal: Palette, as_json: bool) -> int:
    snap = client.get_telemetry()
    caps = client.get_capabilities()
    lab_resp = client.dispatch_action("get_hardware_lab", {})
    lab = lab_resp.get("result", {}) if lab_resp.get("ok") else {}

    checks: List[Dict[str, Any]] = []

    def add_check(name: str, status: str, detail: str, fix: Optional[str] = None) -> None:
        checks.append({"check": name, "status": status, "detail": detail, "fix": fix})

    # 1. Hardware identity
    prod = snap["system"]["product_name"]
    board = snap["system"]["board_name"]
    is_phn = "PHN16-73" in prod or board == "Macan_ARX"
    add_check(
        "Target Hardware DMI",
        "ok" if is_phn else "warn",
        f"{prod} / {board} / BIOS {snap['system']['bios_version']}",
    )

    # 2. CPU Hybrid topology & coretemp
    cores = snap["cpu"]["cores"]
    p_cnt = sum(1 for c in cores if c["kind"] == "P")
    e_cnt = sum(1 for c in cores if c["kind"] == "E")
    temps_ok = sum(1 for c in cores if c["temp_c"] is not None)
    add_check(
        "CPU Hybrid Topology & Coretemp",
        "ok" if (len(cores) == 24 and p_cnt == 8 and e_cnt == 16 and temps_ok == 24) else "warn",
        f"{len(cores)} cores ({p_cnt}P + {e_cnt}E), {temps_ok}/{len(cores)} per-core coretemp sensors mapped",
    )

    # 3. DDR5 & NVMe sensors
    dimm_cnt = len(snap["thermals"]["dimms"])
    nvme_cnt = len(snap["thermals"]["nvme"])
    tz_cnt = len(snap["thermals"]["zones"])
    add_check(
        "Chassis Thermals (Zones/DDR5/NVMe)",
        "ok" if (tz_cnt >= 6 and dimm_cnt >= 1 and nvme_cnt >= 1) else "warn",
        f"{tz_cnt} thermal zones, {dimm_cnt} DDR5 spd5118 DIMMs, {nvme_cnt} NVMe SSDs",
    )

    # 4. Power & Battery
    pwr = snap["power"]
    add_check(
        "Power, BAT1 & USB-C PD",
        "ok" if pwr["battery_voltage_v"] > 0 else "warn",
        f"BAT1 {pwr['battery_percent']}% ({pwr['battery_status']}), {len(pwr['usbc_ports'])} USB-C PD ports",
    )

    # 5. Kernel Driver
    backend = snap["driver"]["backend"]
    if backend == "helion_ec":
        add_check("EC Kernel Driver (helion_ec)", "ok", f"Loaded ({snap['driver']['version']})")
    else:
        add_check(
            "EC Kernel Driver (helion_ec)",
            "warn",
            f"Active backend is '{backend}' (fan RPM/PWM, WMI RGB, battery limiter require helion_ec)",
            fix="Run sudo ./packaging/install-fedora.sh to build, sign (MOK), and load helion_ec.",
        )

    # 6. WMI Gaming v4 GUID
    wmi_guids = {w["guid"] for w in lab.get("wmi_devices", [])}
    has_g4 = "7A4DDFE7-5B5D-40B4-8595-4408E0CC7F56" in wmi_guids
    has_bat = "79772EC5-04B1-4BFD-843C-61E7F77B6CC9" in wmi_guids
    add_check(
        "Acer WMI Gaming v4 & Battery GUIDs",
        "ok" if (has_g4 and has_bat) else "warn",
        f"Gaming v4={'present' if has_g4 else 'missing'}, Battery Health={'present' if has_bat else 'missing'} ({len(wmi_guids)} unique WMI GUIDs)",
    )

    # 7. ENE RGB HID controller
    ene_devs = [h for h in snap["rgb"]["hid_devices"] if h["vid"] == "0CF2" and h["pid"] == "5130"]
    if ene_devs and ene_devs[0]["accessible"]:
        add_check("ENE 0CF2:5130 RGB HIDraw", "ok", f"{ene_devs[0]['path']} readable & writable")
    elif ene_devs:
        add_check(
            "ENE 0CF2:5130 RGB HIDraw",
            "warn",
            f"Detected at {ene_devs[0]['path']} but not writable by current user",
            fix="Install packaging/99-helion.rules and reload udev (sudo udevadm control --reload-rules && sudo udevadm trigger).",
        )
    else:
        add_check("ENE 0CF2:5130 RGB HIDraw", "warn", "Controller not detected in /sys/class/hidraw")

    # 8. RAPL & CPU Control Permissions
    rapl_domains = lab.get("rapl_domains", [])
    rapl_w = (snap["cpu"]["rapl"]["package_w"] is not None) or any(
        bool(d.get("energy_readable")) for d in rapl_domains
    )
    rapl_ctrl = snap["driver"]["features"]["rapl_control"]
    add_check(
        "Intel RAPL Telemetry & Power Limits",
        "ok" if (rapl_w and rapl_ctrl) else "warn",
        f"PL1={snap['cpu']['rapl']['pl1_w']}W, PL2={snap['cpu']['rapl']['pl2_w']}W; live energy_uj={'readable' if rapl_w else 'EACCES (root required)'}",
        fix=None if (rapl_w and rapl_ctrl) else "Run privileged heliond systemd service (sudo systemctl enable --now heliond).",
    )

    # 9. GPU & dGPU Driver
    dgpu = snap["gpu"]["dgpu"]
    add_check(
        "Hybrid GPU (Arrow Lake iGPU + RTX 5070 Ti)",
        "ok",
        f"iGPU={snap['gpu']['igpu']['driver']} ({snap['gpu']['igpu']['status']}), dGPU={dgpu['driver']} ({dgpu['runtime_status']})",
        fix="Install akmod-nvidia for live RTX 5070 Ti temp/VRAM/power limit telemetry via nvidia-smi."
        if dgpu["driver"] == "nouveau"
        else None,
    )

    report = {
        "ok": all(c["status"] != "fail" for c in checks),
        "via_daemon": client.via_daemon,
        "checks": checks,
    }
    if as_json:
        _print_json(report)
        return 0

    print(pal.orange(pal.bold(f"HELION DOCTOR v{__version__}")))
    for c in checks:
        icon = pal.green("[ OK ]") if c["status"] == "ok" else (pal.amber("[WARN]") if c["status"] == "warn" else pal.red("[FAIL]"))
        print(f"  {icon} {pal.bold(c['check'])}: {c['detail']}")
        if c["fix"]:
            print(f"         {pal.dim('↳ Fix: ' + c['fix'])}")
    return 0


def cmd_oc_status(client: HelionClient, pal: Palette, as_json: bool) -> int:
    snap = client.get_telemetry()
    oc = snap.get("overclock", {})
    if as_json:
        _print_json(oc)
        return 0

    cpu = oc.get("cpu", {})
    gpu = oc.get("gpu", {})
    tl = oc.get("temp_limits", {})
    msr = cpu.get("msr_status", {})

    print(pal.orange(pal.bold("HELION OVERCLOCKING STUDIO")) + pal.dim(f"  //  Active Preset: {oc.get('active_preset', 'stock')}"))
    print()
    print(pal.bold(pal.cyan("CORE ULTRA 9 275HX // POWER & SILICON")))
    print(
        f"  RAPL MSR:  PL1={cpu.get('pl1_w')}W  PL2={cpu.get('pl2_w')}W  Tau={cpu.get('tau_s')}s"
    )
    print(
        f"  RAPL MMIO: PL1={cpu.get('mmio_pl1_w')}W  PL2={cpu.get('mmio_pl2_w')}W  PL4 Peak={pal.amber(str(cpu.get('pl4_w')) + 'W')}"
    )
    if tl:
        print(
            f"  Temp Caps: CPU Max={tl.get('cpu_max_temp_c')}°C (HW TCC offset -{tl.get('cpu_tcc_offset')}°C)  |  GPU Ceiling={tl.get('gpu_max_temp_c')}°C (guard={'ON' if tl.get('gpu_temp_guard_enabled') else 'OFF'})"
        )
    hwp_s = pal.green("ON") if cpu.get("hwp_dynamic_boost") else pal.dim("OFF")
    turbo_s = pal.green("ON") if cpu.get("turbo_boost") else pal.amber("OFF")
    print(
        f"  P-State:   HWP Dynamic Boost={hwp_s}  Turbo={turbo_s}  Perf={cpu.get('min_perf_pct')}%..{cpu.get('max_perf_pct')}%"
    )
    print(
        f"  Clocks:    P-Cores {cpu.get('p_min_mhz')}..{cpu.get('p_max_mhz')} MHz  |  E-Cores {cpu.get('e_min_mhz')}..{cpu.get('e_max_mhz')} MHz"
    )
    msr_gate = pal.green("UNLOCKED") if msr.get("can_write") else pal.amber("LOCKED")
    print(
        f"  MSR Gate:  {msr_gate} (lockdown={msr.get('lockdown_mode')}, dev={msr.get('msr_device_present')}, oc_lock={msr.get('oc_locked')})"
    )
    if not msr.get("can_write") and msr.get("reason"):
        print(f"             {pal.dim(msr['reason'])}")
    print()

    print(pal.bold(pal.cyan("NVIDIA GEFORCE RTX 5070 Ti MOBILE // NVML")))
    if gpu.get("available"):
        if gpu.get("sleeping"):
            print(
                f"  {gpu.get('name')}  |  {pal.cyan('D3COLD SLEEPING (0.0W)')}  |  VBIOS {gpu.get('power_min_w')}..{gpu.get('power_max_w')}W"
            )
            print(
                f"  Cached:    Core offset {gpu.get('gpu_offset_mhz', 0):+d} MHz  |  VRAM offset {gpu.get('mem_offset_mhz', 0):+d} MHz  |  Tip: run `helionctl oc wake` to probe"
            )
        else:
            print(
                f"  {gpu.get('name')} (vBIOS {gpu.get('vbios')}, Driver {gpu.get('driver_version')}, {gpu.get('pstate')}, PCIe Gen{gpu.get('pcie_gen')}x{gpu.get('pcie_width')})"
            )
            print(
                f"  Clocks:    Core {gpu.get('gpu_clock_mhz')} MHz (offset {gpu.get('gpu_offset_mhz', 0):+d})  |  VRAM {gpu.get('mem_clock_mhz')} MHz (offset {gpu.get('mem_offset_mhz', 0):+d})"
            )
            print(
                f"  Power:     {gpu.get('power_w')}W / {gpu.get('power_limit_w')}W (VBIOS {gpu.get('power_min_w')}..{gpu.get('power_max_w')}W, def {gpu.get('power_default_w')}W)"
            )
            thr = ", ".join(gpu.get("throttle_reasons") or []) or "none"
            print(f"  Thermals:  {pal.temp(gpu.get('temp_c'))}  |  Throttle: {thr} ({gpu.get('throttle_bitmask')})")
    else:
        print(f"  Status:    {pal.amber('UNAVAILABLE')} (driver={gpu.get('driver')}, libnvidia-ml={'present' if gpu.get('library_present') else 'missing'})")
        print(f"             {pal.dim(gpu.get('reason') or '')}")
    return 0


def _print_action_result(resp: Dict[str, Any], pal: Palette, as_json: bool) -> int:
    if as_json:
        _print_json(resp)
        return 0 if resp.get("ok") else 1
    if resp.get("ok"):
        print(pal.green("OK:") + " " + json.dumps(resp.get("result"), separators=(", ", ": ")))
        return 0
    print(pal.red("ERROR:") + f" {resp.get('error')}", file=sys.stderr)
    detail = resp.get("error_detail")
    if isinstance(detail, dict) and detail.get("hint"):
        print(pal.dim(f"Hint: {detail['hint']}"), file=sys.stderr)
    return 1


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Output raw JSON")
    common.add_argument("--no-color", action="store_true", default=argparse.SUPPRESS, help="Disable ANSI color output")
    common.add_argument("--local", action="store_true", default=argparse.SUPPRESS, help="Bypass running heliond socket and inspect hardware directly")
    common.add_argument("--socket", default=argparse.SUPPRESS, help="Explicit heliond Unix domain socket path")

    p = argparse.ArgumentParser(
        prog="helionctl",
        description="HELION Hardware Control CLI for Acer Predator PHN16-73",
        parents=[common],
    )
    p.add_argument("--version", action="version", version=f"helionctl {__version__}")

    sub = p.add_subparsers(dest="cmd")

    sub.add_parser("status", parents=[common], help="Show live PHN16-73 hardware dashboard")
    sub.add_parser("telemetry", parents=[common], help="Output full telemetry snapshot JSON")
    sub.add_parser("capabilities", parents=[common], help="Show hardware & driver capabilities")
    sub.add_parser("state", parents=[common], help="Show persisted control state and profiles")
    sub.add_parser("lab", parents=[common], help="Unlimited Hardware Access: WMI, HIDraw, PCIe, Thermal, RAPL")
    sub.add_parser("drivers", parents=[common], help="Inspect EC, GPU, and system driver status")
    sp_fw = sub.add_parser("firmware", parents=[common], help="Check BIOS manifest & LVFS (fwupdmgr) firmware status")
    sp_fw.add_argument("--refresh", action="store_true", help="Refresh LVFS metadata via fwupdmgr refresh --force")
    sub.add_parser("doctor", parents=[common], help="Run comprehensive PHN16-73 hardware & permission diagnostics")

    sp_exp = sub.add_parser("export", parents=[common], help="Export full JSON diagnostic snapshot")
    sp_exp.add_argument("-o", "--output", help="Write snapshot to file instead of stdout")

    sp_prof = sub.add_parser("profile", parents=[common], help="List, load, save, or delete hardware profiles")
    sp_prof.add_argument("action", nargs="?", default="list", help="list | load | save | delete | <profile_name>")
    sp_prof.add_argument("name", nargs="?", help="Profile name")

    sp_th = sub.add_parser("thermal", parents=[common], help="Set EC thermal profile")
    sp_th.add_argument("profile", choices=["quiet", "balanced", "performance", "turbo", "custom"])

    sp_fan = sub.add_parser("fan", parents=[common], help="Control cooling fans")
    sp_fan.add_argument("mode", choices=["auto", "turbo", "manual", "curve"])
    sp_fan.add_argument("--cpu", type=int, dest="cpu_pwm", help="Manual CPU fan PWM percent (0-100)")
    sp_fan.add_argument("--gpu", type=int, dest="gpu_pwm", help="Manual GPU fan PWM percent (0-100)")

    sp_rgb = sub.add_parser("rgb", parents=[common], help="Configure 4-zone RGB keyboard lighting")
    sp_rgb.add_argument(
        "mode",
        choices=["off", "static", "breathing", "neon", "wave", "shifting", "zoom", "meteor", "twinkle", "thermal", "load"],
    )
    sp_rgb.add_argument("--brightness", type=int, help="0-100")
    sp_rgb.add_argument("--speed", type=int, help="0-9")
    sp_rgb.add_argument("--direction", choices=["left", "right"])
    sp_rgb.add_argument("--zones", help="Comma-separated hex colors, e.g. #FF5A1F,#FFB000,#00E5FF,#FF5A1F")
    sp_rgb.add_argument("--source", choices=["none", "cpu_temp", "gpu_temp", "cpu_load"])

    sp_cpu = sub.add_parser("cpu", parents=[common], help="Configure Core Ultra 9 275HX policy")
    sp_cpu.add_argument("--governor", help="powersave | performance")
    sp_cpu.add_argument("--epp", help="power | balance_power | balance_performance | performance")
    sp_cpu.add_argument("--p-max", type=int, dest="p_max_mhz", help="P-Core max freq MHz")
    sp_cpu.add_argument("--e-max", type=int, dest="e_max_mhz", help="E-Core max freq MHz")
    sp_cpu.add_argument("--turbo", choices=["on", "off"], help="Enable/disable Intel Turbo Boost")

    sp_rapl = sub.add_parser("rapl", parents=[common], help="Set Intel RAPL PL1/PL2/Tau power limits")
    sp_rapl.add_argument("--pl1", type=float, dest="pl1_w", help="PL1 sustained watts (15-125)")
    sp_rapl.add_argument("--pl2", type=float, dest="pl2_w", help="PL2 boost watts (25-190)")
    sp_rapl.add_argument("--tau", type=float, dest="tau_s", help="Tau time window seconds (1-128)")

    sp_oc = sub.add_parser("oc", parents=[common], help="Overclocking Studio (275HX + RTX 5070 Ti NVML)")
    oc_sub = sp_oc.add_subparsers(dest="oc_cmd")
    oc_sub.add_parser("status", parents=[common], help="Show CPU + GPU OC telemetry and lock status")
    sp_oc_pre = oc_sub.add_parser("preset", parents=[common], help="Apply 1-click OC preset")
    sp_oc_pre.add_argument("preset", choices=["stock", "daily_uv_boost", "gaming_oc", "apex_bench"])
    sp_oc_gpu = oc_sub.add_parser("gpu", parents=[common], help="Configure RTX 5070 Ti NVML overclocking")
    sp_oc_gpu.add_argument("--core", type=int, dest="core_offset_mhz", help="Core clock offset MHz")
    sp_oc_gpu.add_argument("--mem", type=int, dest="mem_offset_mhz", help="Memory clock offset MHz")
    sp_oc_gpu.add_argument("--pl", type=float, dest="power_limit_w", help="TGP power limit Watts")
    sp_oc_gpu.add_argument("--lock-gpu-min", type=int, dest="locked_gpu_min_mhz", help="Locked GPU min MHz (0 to unlock)")
    sp_oc_gpu.add_argument("--lock-gpu-max", type=int, dest="locked_gpu_max_mhz", help="Locked GPU max MHz (0 to unlock)")
    sp_oc_gpu.add_argument("--lock-mem-min", type=int, dest="locked_mem_min_mhz", help="Locked VRAM min MHz (0 to unlock)")
    sp_oc_gpu.add_argument("--lock-mem-max", type=int, dest="locked_mem_max_mhz", help="Locked VRAM max MHz (0 to unlock)")
    sp_oc_gpu.add_argument("--persistence", choices=["on", "off"], help="NVML persistence mode")
    sp_oc_gpu.add_argument("--expert", action="store_true", help="Enable expanded Expert offset bounds")
    sp_oc_gpu.add_argument("--reset", action="store_true", help="Reset GPU OC to VBIOS defaults")
    sp_oc_cpu = oc_sub.add_parser("cpu", parents=[common], help="Configure 275HX power/P-state/clock overclocking")
    sp_oc_cpu.add_argument("--pl1", type=float, dest="pl1_w", help="PL1 sustained Watts")
    sp_oc_cpu.add_argument("--pl2", type=float, dest="pl2_w", help="PL2 short burst Watts")
    sp_oc_cpu.add_argument("--pl4", type=float, dest="pl4_w", help="PL4 peak power Watts (100-320)")
    sp_oc_cpu.add_argument("--tau", type=float, dest="tau_s", help="Tau time window seconds (1-128)")
    sp_oc_cpu.add_argument("--hwp-boost", choices=["on", "off"], dest="hwp_dynamic_boost", help="Intel HWP Dynamic Boost")
    sp_oc_cpu.add_argument("--min-perf", type=int, dest="min_perf_pct", help="intel_pstate min_perf_pct (10-100)")
    sp_oc_cpu.add_argument("--max-perf", type=int, dest="max_perf_pct", help="intel_pstate max_perf_pct (10-100)")
    sp_oc_cpu.add_argument("--p-min", type=int, dest="p_min_mhz", help="P-Core min MHz")
    sp_oc_cpu.add_argument("--p-max", type=int, dest="p_max_mhz", help="P-Core max MHz")
    sp_oc_cpu.add_argument("--e-min", type=int, dest="e_min_mhz", help="E-Core min MHz")
    sp_oc_cpu.add_argument("--e-max", type=int, dest="e_max_mhz", help="E-Core max MHz")
    sp_oc_cpu.add_argument("--turbo", choices=["on", "off"], help="Intel Turbo Boost")
    sp_oc_cpu.add_argument("--expert", action="store_true", help="Enable expanded Expert power limits")
    oc_sub.add_parser("reset", parents=[common], help="Reset ALL CPU & GPU overclocks to safe stock defaults")
    oc_sub.add_parser("wake", parents=[common], help="Wake RTX 5070 Ti from D3cold to refresh NVML metadata")
    sp_oc_scan = oc_sub.add_parser("scan", parents=[common], help="Start/poll/abort/apply Automatic Overclock Scanner")
    sp_oc_scan.add_argument("scan_action", nargs="?", default="status", choices=["status", "start", "abort", "apply"])
    sp_oc_scan.add_argument("--target", choices=["gpu", "cpu"], default="gpu")
    sp_oc_scan.add_argument("--mode", default="core", help="GPU: core|vram|both; CPU: power_sweetspot|undervolt|ratio")
    sp_oc_scan.add_argument("--step-sec", type=float, dest="step_seconds", default=4.0)
    sp_oc_scan.add_argument("--max-temp", type=float, dest="max_temp_c", default=85.0)

    sp_tog = sub.add_parser("toggle", parents=[common], help="Toggle EC/system feature")
    sp_tog.add_argument(
        "key",
        choices=["battery_limiter", "battery_calibration", "usb_charging", "lcd_override", "boot_sound", "turbo_boost"],
    )
    sp_tog.add_argument("value", choices=["on", "off", "1", "0", "true", "false"])

    sp_srv = sub.add_parser("serve", parents=[common], help="Run heliond HTTP/JSON + Unix socket daemon")
    sp_srv.add_argument("--host", default="127.0.0.1", help="Bind address (loopback only)")
    sp_srv.add_argument("--port", type=int, default=7854, help="HTTP port (default 7854)")
    sp_srv.add_argument("--no-http", action="store_true", help="Disable HTTP server")
    sp_srv.add_argument("--no-socket", action="store_true", help="Disable Unix socket server")
    sp_srv.add_argument("--require-token", action="store_true", help="Require random X-Helion-Token header on HTTP API")
    sp_srv.add_argument("--token", help="Explicit HTTP auth token")

    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    # Normalize common options that use argparse.SUPPRESS
    args.json = bool(getattr(args, "json", False))
    args.no_color = bool(getattr(args, "no_color", False))
    args.local = bool(getattr(args, "local", False))
    args.socket = getattr(args, "socket", None)
    cmd = args.cmd or "status"
    use_color = (not args.no_color) and (not args.json) and sys.stdout.isatty() and ("NO_COLOR" not in os.environ)
    pal = Palette(use_color)

    if cmd == "serve":
        srv = HelionDaemonServer(
            host=args.host,
            port=args.port,
            enable_http=not args.no_http,
            socket_path=args.socket,
            enable_socket=not args.no_socket,
            require_token=args.require_token or bool(args.token),
            auth_token=args.token,
        )
        srv.serve_forever()
        return 0

    with HelionClient(socket_path=args.socket, force_local=args.local) as client:
        if cmd == "status":
            return cmd_status(client, pal, args.json)
        if cmd == "telemetry":
            _print_json(client.get_telemetry())
            return 0
        if cmd == "capabilities":
            _print_json(client.get_capabilities())
            return 0
        if cmd == "state":
            _print_json(client.get_state())
            return 0
        if cmd == "lab":
            return cmd_lab(client, pal, args.json)
        if cmd == "drivers":
            resp = client.dispatch_action("get_driver_status", {})
            if args.json or not resp.get("ok"):
                return _print_action_result(resp, pal, True if args.json else False)
            ds = resp["result"]
            ec = ds["ec_driver"]
            gd = ds["gpu_driver"]
            print(pal.orange(pal.bold("HELION DRIVER STATUS")))
            print(f"  EC Driver:  helion_ec={'LOADED' if ec['loaded'] else 'absent'} ({ec['version']}) | udev={ec['udev_installed']} | heliond={ec['heliond_active']} | Secure Boot={ec['secure_boot']}")
            print(f"  GPU Driver: {gd['active_driver']} (mod={gd['kernel_module']}, ver={gd['version']}, license={gd['license']}) | CUDA={gd['cuda_installed']} | NVML={gd['nvml_available']} | RTD3={gd['rtd3_status']}")
            for sd in ds["system_drivers"]:
                print(f"  Sys Driver: {sd['name']:22s} [{sd['status']}] {sd['detail']}")
            return 0
        if cmd == "firmware":
            resp = client.dispatch_action("check_firmware_updates", {"refresh_lvfs": bool(args.refresh)})
            if args.json or not resp.get("ok"):
                return _print_action_result(resp, pal, True if args.json else False)
            fw = resp["result"]
            b = fw["bios"]
            lv = fw["lvfs"]
            st_col = pal.green(b["status"]) if b["status"] == "up_to_date" else pal.amber(b["status"])
            print(pal.orange(pal.bold("HELION BIOS & FIRMWARE UPDATE CENTER")))
            print(f"  Model:     {b['product_name']} ({b['model_code']} / {b['board_name']})")
            print(f"  BIOS:      {b['installed_version']} ({b['bios_date']}, {b['bios_vendor']}) | EC {b['ec_version']}")
            print(f"  Manifest:  latest={b['latest_known_version']} ({b['manifest_source']}) | Status: {st_col}")
            print(f"  Acer URL:  {pal.cyan(b['official_acer_url'])}")
            lv_col = pal.green(lv["status"]) if lv["status"] == "up_to_date" else pal.amber(lv["status"])
            print(f"  LVFS:      {lv_col} (devices={lv['device_count']}, updates={lv['update_count']})")
            if lv.get("note"):
                print(f"             {pal.dim(lv['note'])}")
            for d in lv.get("devices", [])[:6]:
                print(f"    • {d['name']} ({d['vendor']}) v{d['version']} {'[updatable]' if d['updatable'] else ''}")
            return 0
        if cmd == "doctor":
            return cmd_doctor(client, pal, args.json)
        if cmd == "export":
            resp = client.dispatch_action("export_snapshot", {})
            if not resp.get("ok"):
                return _print_action_result(resp, pal, args.json)
            if args.output:
                Path(args.output).write_text(json.dumps(resp["result"], indent=2) + "\n", encoding="utf-8")
                print(pal.green(f"Exported diagnostic snapshot to {args.output}"))
            else:
                _print_json(resp["result"])
            return 0
        if cmd == "profile":
            act = args.action
            if act == "list":
                st = client.get_state()
                if args.json:
                    _print_json({"active_profile": st["active_profile"], "profiles": st["profiles"]})
                    return 0
                print(pal.bold(pal.cyan("HELION PROFILES")) + f" (active: {pal.orange(st['active_profile'])})")
                for pname, pdata in st["profiles"].items():
                    tag = pal.dim("[built-in]") if pdata.get("builtin") else pal.cyan("[custom]")
                    marker = pal.green("▶") if pname == st["active_profile"] else " "
                    print(f"  {marker} {pal.bold(pname):22s} {tag}  {pdata.get('description', '')}")
                return 0
            if act == "save":
                if not args.name:
                    print("Usage: helionctl profile save <name>", file=sys.stderr)
                    return 2
                return _print_action_result(client.dispatch_action("save_profile", {"name": args.name}), pal, args.json)
            if act == "delete":
                if not args.name:
                    print("Usage: helionctl profile delete <name>", file=sys.stderr)
                    return 2
                return _print_action_result(client.dispatch_action("delete_profile", {"name": args.name}), pal, args.json)
            target_name = args.name if act == "load" else act
            if not target_name:
                print("Usage: helionctl profile load <name>", file=sys.stderr)
                return 2
            return _print_action_result(client.dispatch_action("load_profile", {"name": target_name}), pal, args.json)

        if cmd == "thermal":
            return _print_action_result(
                client.dispatch_action("set_thermal_profile", {"profile": args.profile}), pal, args.json
            )
        if cmd == "fan":
            params: Dict[str, Any] = {"mode": args.mode}
            if args.cpu_pwm is not None:
                params["cpu_pwm"] = args.cpu_pwm
            if args.gpu_pwm is not None:
                params["gpu_pwm"] = args.gpu_pwm
            return _print_action_result(client.dispatch_action("set_fan_mode", params), pal, args.json)
        if cmd == "rgb":
            params = {"mode": args.mode}
            if args.brightness is not None:
                params["brightness"] = args.brightness
            if args.speed is not None:
                params["speed"] = args.speed
            if args.direction is not None:
                params["direction"] = args.direction
            if args.zones:
                params["zones"] = [z.strip() for z in args.zones.split(",") if z.strip()]
            if args.source is not None:
                params["reactive_source"] = args.source
            return _print_action_result(client.dispatch_action("set_rgb", params), pal, args.json)
        if cmd == "cpu":
            if args.turbo is not None:
                r = client.dispatch_action("set_toggle", {"key": "turbo_boost", "value": args.turbo == "on"})
                if not r.get("ok"):
                    return _print_action_result(r, pal, args.json)
            params = {
                k: v
                for k, v in (
                    ("governor", args.governor),
                    ("epp", args.epp),
                    ("p_max_mhz", args.p_max_mhz),
                    ("e_max_mhz", args.e_max_mhz),
                )
                if v is not None
            }
            if not params:
                return 0
            return _print_action_result(client.dispatch_action("set_cpu_policy", params), pal, args.json)
        if cmd == "rapl":
            params = {
                k: v
                for k, v in (("pl1_w", args.pl1_w), ("pl2_w", args.pl2_w), ("tau_s", args.tau_s))
                if v is not None
            }
            return _print_action_result(client.dispatch_action("set_rapl", params), pal, args.json)
        if cmd == "oc":
            oc_cmd = getattr(args, "oc_cmd", None) or "status"
            if oc_cmd == "status":
                return cmd_oc_status(client, pal, args.json)
            if oc_cmd == "preset":
                return _print_action_result(
                    client.dispatch_action("set_oc_preset", {"preset": args.preset}), pal, args.json
                )
            if oc_cmd == "reset":
                return _print_action_result(client.dispatch_action("reset_all_oc", {}), pal, args.json)
            if oc_cmd == "wake":
                return _print_action_result(client.dispatch_action("wake_gpu", {}), pal, args.json)
            if oc_cmd == "scan":
                sa = args.scan_action
                if sa == "status":
                    return _print_action_result(client.dispatch_action("get_oc_scan_status", {}), pal, args.json)
                if sa == "abort":
                    return _print_action_result(client.dispatch_action("abort_oc_scan", {}), pal, args.json)
                if sa == "apply":
                    return _print_action_result(client.dispatch_action("apply_oc_scan_result", {}), pal, args.json)
                return _print_action_result(
                    client.dispatch_action(
                        "start_oc_scan",
                        {
                            "target": args.target,
                            "mode": args.mode,
                            "step_seconds": args.step_seconds,
                            "max_temp_c": args.max_temp_c,
                        },
                    ),
                    pal,
                    args.json,
                )
            if oc_cmd == "gpu":
                if args.reset:
                    return _print_action_result(client.dispatch_action("reset_gpu_oc", {}), pal, args.json)
                params = {
                    k: v
                    for k, v in (
                        ("core_offset_mhz", args.core_offset_mhz),
                        ("mem_offset_mhz", args.mem_offset_mhz),
                        ("power_limit_w", args.power_limit_w),
                        ("locked_gpu_min_mhz", args.locked_gpu_min_mhz),
                        ("locked_gpu_max_mhz", args.locked_gpu_max_mhz),
                        ("locked_mem_min_mhz", args.locked_mem_min_mhz),
                        ("locked_mem_max_mhz", args.locked_mem_max_mhz),
                        ("persistence_mode", None if args.persistence is None else (args.persistence == "on")),
                        ("expert", bool(args.expert)),
                    )
                    if v is not None
                }
                return _print_action_result(client.dispatch_action("set_gpu_oc", params), pal, args.json)
            if oc_cmd == "cpu":
                params = {
                    k: v
                    for k, v in (
                        ("pl1_w", args.pl1_w),
                        ("pl2_w", args.pl2_w),
                        ("pl4_w", args.pl4_w),
                        ("tau_s", args.tau_s),
                        ("hwp_dynamic_boost", None if args.hwp_dynamic_boost is None else (args.hwp_dynamic_boost == "on")),
                        ("min_perf_pct", args.min_perf_pct),
                        ("max_perf_pct", args.max_perf_pct),
                        ("p_min_mhz", args.p_min_mhz),
                        ("p_max_mhz", args.p_max_mhz),
                        ("e_min_mhz", args.e_min_mhz),
                        ("e_max_mhz", args.e_max_mhz),
                        ("turbo_boost", None if args.turbo is None else (args.turbo == "on")),
                        ("expert", bool(args.expert)),
                    )
                    if v is not None
                }
                return _print_action_result(client.dispatch_action("set_cpu_oc", params), pal, args.json)
        if cmd == "toggle":
            val = args.value in ("on", "1", "true")
            return _print_action_result(
                client.dispatch_action("set_toggle", {"key": args.key, "value": val}), pal, args.json
            )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
