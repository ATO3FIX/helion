"""Unlimited Hardware Access — PHN16-73 WMI, HIDraw, PCIe, Thermal, Cooling, and RAPL Lab."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .driver_bridge import DriverBridge
from .rgb_engine import RgbEngine
from .sysfs_utils import (
    HardwareAccessError,
    detect_secure_boot,
    is_privileged,
    parse_uevent,
    read_int,
    read_loaded_modules,
    read_text,
    read_text_checked,
)

# Known Acer Predator / Windows / Intel / NVIDIA WMI GUID Registry
KNOWN_WMI_GUIDS: Dict[str, str] = {
    "7A4DDFE7-5B5D-40B4-8595-4408E0CC7F56": "Acer WMI Gaming v4 (PredatorSense Fans, Thermal Profiles, RGB, Misc)",
    "79772EC5-04B1-4BFD-843C-61E7F77B6CC9": "Acer WMI Battery Health Control (80% Limiter & Calibration)",
    "676AA15E-6A47-4D9F-A2CC-1E6D18D14026": "Acer WMI Event Notification Bus (Predator Key / Hotkeys / Mode Events)",
    "61EF69EA-865C-4BC3-A502-A0DEBA0CB531": "Acer WMI Legacy WMID Device Interface",
    "6AF4F258-B401-42FD-BE91-3D4AC2D7C0D3": "Acer WMI WMID2 General ACPI Control",
    "95764E09-FB56-4E83-B31A-37761F60994A": "Acer WMI WMID1 Mail/Wireless/Bluetooth Control",
    "05901221-D566-11D1-B2F0-00A0C9062910": "Microsoft WMI Binary MOF (BMOF) Schema Descriptor",
    "603E9613-EF25-4338-A3D0-C46177516DB7": "NVIDIA WMI EC Backlight / Hybrid MUX Control",
    "A9D77EF6-55E0-4706-B139-96ACE13F2269": "Acer/OEM Thermal & Sensor Telemetry Interface",
    "F75F5666-B8B3-4A5D-A91C-7488F62E5637": "Acer/OEM System Information & EC Status Interface",
    "FE1DBBDA-3014-4856-870C-5B3A744BF341": "Acer/OEM Extended Hardware Control Method",
    "1EA0BC57-521E-461B-A7A9-5D36F141A82A": "Acer/OEM Platform Feature Discovery",
    "2E6B3CE2-6A58-4AF2-8767-4640CA8A38E3": "Acer/OEM Power & Display Control Interface",
    "48E699DB-C63C-4472-9468-4B4189905D24": "Acer/OEM Firmware Event / Telemetry Block",
    "4BB53443-488A-430D-A25C-874660E23BDD": "Acer/OEM Audio / System Utility Interface",
    "77B0C3A7-F71D-43CB-B749-91CBFF5DDC43": "Acer/OEM EC Sensor Data Block",
    "9F98130E-3B48-40B3-9402-DE8E160F30CC": "Acer/OEM BIOS Configuration Block",
    "A6FEA33E-DABF-46F5-BFC8-460D961BEC9F": "Intel/OEM Platform WMI Interface",
    "2BC49DEF-7B15-4F05-8BB7-EE37B9547C0B": "Intel/OEM Platform Event WMI Interface",
    "1F13AB7F-6220-4210-8F8E-8BB5E71EE969": "Intel/OEM Thunderbolt/HID Platform WMI",
}

RELEVANT_KERNEL_MODULES = (
    "helion_ec",
    "linuwu_sense",
    "acer_wmi",
    "wmi",
    "wmi_bmof",
    "nvidia_wmi_ec_backlight",
    "i2c_hid",
    "i2c_hid_acpi",
    "hid_generic",
    "i915",
    "xe",
    "nouveau",
    "nvidia",
    "coretemp",
    "spd5118",
    "intel_rapl_msr",
    "intel_rapl_common",
)


class HardwareLab:
    """Deep system hardware inspector and guarded raw WMI laboratory."""

    def __init__(self, driver: DriverBridge, rgb: RgbEngine) -> None:
        self._driver = driver
        self._rgb = rgb
        self._pci_ids_cache: Optional[Dict[str, str]] = None

    def enumerate_wmi_devices(self) -> List[Dict[str, Any]]:
        """Enumerate all /sys/bus/wmi/devices/ entries with GUID descriptions and driver bindings."""
        results: List[Dict[str, Any]] = []
        wmi_root = Path("/sys/bus/wmi/devices")
        if not wmi_root.is_dir():
            return results

        for entry in sorted(wmi_root.iterdir(), key=lambda p: p.name):
            name = entry.name
            # Strip trailing instance suffix like -8 from 7A4DDFE7-...-8
            m = re.match(r"^([0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12})(?:-(\d+))?$", name)
            guid = m.group(1).upper() if m else name.upper()
            instance = int(m.group(2)) if (m and m.group(2) is not None) else 0

            driver_name: Optional[str] = None
            drv_link = entry / "driver"
            if drv_link.is_symlink():
                try:
                    driver_name = os.path.basename(os.readlink(drv_link))
                except OSError:
                    pass

            resolved = ""
            try:
                resolved = str(entry.resolve())
            except OSError:
                resolved = str(entry)

            acpi_match = re.search(r"(PNP0C14:\d+)", resolved)
            acpi_bus = acpi_match.group(1) if acpi_match else "unknown"

            results.append(
                {
                    "device": name,
                    "guid": guid,
                    "instance": instance,
                    "description": KNOWN_WMI_GUIDS.get(guid, "OEM / ACPI WMI Interface"),
                    "known": guid in KNOWN_WMI_GUIDS,
                    "driver": driver_name,
                    "acpi_bus": acpi_bus,
                    "setable": bool(read_int(entry / "setable")),
                    "expensive": bool(read_int(entry / "expensive")),
                }
            )
        return results

    def enumerate_hidraw_devices(self) -> List[Dict[str, Any]]:
        """Return ALL /sys/class/hidraw/* devices with permissions and metadata."""
        return self._rgb.scan_hid_devices(include_all=True)

    def _lookup_pci_descriptions(self, wanted_ids: set[str]) -> Dict[str, str]:
        """Pure-Python pci.ids lookup from PCI_ID (VVVV:DDDD) — never touches PCIe config space or wakes D3cold GPUs."""
        norm_wanted = {wid.strip().lower() for wid in wanted_ids if ":" in wid}
        if not norm_wanted:
            return {}
        if self._pci_ids_cache is not None and norm_wanted.issubset(self._pci_ids_cache.keys()):
            return {k: self._pci_ids_cache[k] for k in norm_wanted if k in self._pci_ids_cache}

        cache: Dict[str, str] = dict(self._pci_ids_cache or {})
        pci_ids_path: Optional[Path] = None
        for cand in (Path("/usr/share/hwdata/pci.ids"), Path("/usr/share/misc/pci.ids")):
            if cand.is_file():
                pci_ids_path = cand
                break
        if pci_ids_path is None:
            return cache

        vendors_wanted = {wid.split(":", 1)[0] for wid in norm_wanted}
        cur_vendor_id: Optional[str] = None
        cur_vendor_name = ""
        try:
            with pci_ids_path.open("r", encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    if not line or line.startswith("#"):
                        continue
                    if line.startswith("\t\t"):
                        continue
                    if line.startswith("\t"):
                        if cur_vendor_id is not None:
                            parts = line[1:].strip().split(None, 1)
                            if len(parts) == 2:
                                dev_id = parts[0].lower()
                                key = f"{cur_vendor_id}:{dev_id}"
                                if key in norm_wanted:
                                    cache[key] = f"{cur_vendor_name} {parts[1].strip()}".strip()
                    else:
                        if line.startswith("C "):
                            break
                        parts = line.strip().split(None, 1)
                        if len(parts) == 2 and len(parts[0]) == 4:
                            vid = parts[0].lower()
                            if vid in vendors_wanted:
                                cur_vendor_id = vid
                                cur_vendor_name = parts[1].strip()
                            else:
                                cur_vendor_id = None
                                cur_vendor_name = ""
        except OSError:
            pass
        self._pci_ids_cache = cache
        return cache

    def enumerate_pcie_devices(self) -> List[Dict[str, Any]]:
        """Enumerate PCIe devices from sysfs + pci.ids without waking D3cold-suspended devices."""
        devices: List[Dict[str, Any]] = []
        pci_root = Path("/sys/bus/pci/devices")
        if not pci_root.is_dir():
            return devices

        entries: List[tuple[Path, Dict[str, str]]] = []
        wanted_ids: set[str] = set()
        for pdir in sorted(pci_root.iterdir(), key=lambda p: p.name):
            uev = parse_uevent(pdir / "uevent")
            entries.append((pdir, uev))
            pci_id = uev.get("PCI_ID", "")
            if pci_id:
                wanted_ids.add(pci_id)

        desc_map = self._lookup_pci_descriptions(wanted_ids)

        for pdir, uev in entries:
            slot = pdir.name
            pci_id = uev.get("PCI_ID", "")
            rt_status = read_text(pdir / "power/runtime_status", "unknown") or "unknown"
            rt_ctrl = read_text(pdir / "power/control", "unknown") or "unknown"
            if rt_status == "suspended":
                # Reading current_link_speed/width touches PCIe config space and wakes D3cold GPUs!
                link_speed = "D3cold"
                link_width = "suspended"
            else:
                link_speed = read_text(pdir / "current_link_speed")
                link_width = read_text(pdir / "current_link_width")
            devices.append(
                {
                    "slot": slot,
                    "pci_id": pci_id,
                    "subsys_id": uev.get("PCI_SUBSYS_ID", ""),
                    "pci_class": uev.get("PCI_CLASS", ""),
                    "driver": uev.get("DRIVER"),
                    "description": desc_map.get(pci_id.lower(), uev.get("MODALIAS", slot)),
                    "runtime_status": rt_status,
                    "runtime_control": rt_ctrl,
                    "link_speed": link_speed,
                    "link_width": link_width,
                }
            )
        return devices

    def enumerate_cooling_devices(self) -> List[Dict[str, Any]]:
        devices: List[Dict[str, Any]] = []
        tz_root = Path("/sys/class/thermal")
        if not tz_root.is_dir():
            return devices
        dirs = sorted(
            tz_root.glob("cooling_device*"),
            key=lambda p: int(re.sub(r"\D", "", p.name) or "0"),
        )
        for cdir in dirs:
            devices.append(
                {
                    "name": cdir.name,
                    "type": read_text(cdir / "type", "unknown"),
                    "cur_state": read_int(cdir / "cur_state"),
                    "max_state": read_int(cdir / "max_state"),
                }
            )
        return devices

    def enumerate_thermal_zones(self) -> List[Dict[str, Any]]:
        zones: List[Dict[str, Any]] = []
        tz_root = Path("/sys/class/thermal")
        if not tz_root.is_dir():
            return zones
        dirs = sorted(
            tz_root.glob("thermal_zone*"),
            key=lambda p: int(re.sub(r"\D", "", p.name) or "0"),
        )
        for zdir in dirs:
            t_mc = read_int(zdir / "temp")
            zones.append(
                {
                    "name": zdir.name,
                    "type": read_text(zdir / "type", "unknown"),
                    "temp_c": round(t_mc / 1000.0, 1) if t_mc is not None else None,
                    "mode": read_text(zdir / "mode"),
                    "policy": read_text(zdir / "policy"),
                }
            )
        return zones

    def enumerate_rapl_domains(self) -> List[Dict[str, Any]]:
        domains: List[Dict[str, Any]] = []
        pcap = Path("/sys/class/powercap")
        if not pcap.is_dir():
            return domains
        for entry in sorted(pcap.glob("intel-rapl*"), key=lambda p: p.name):
            name = read_text(entry / "name")
            if not name:
                continue
            energy_raw, err = read_text_checked(entry / "energy_uj")
            pl1_uw = read_int(entry / "constraint_0_power_limit_uw")
            pl2_uw = read_int(entry / "constraint_1_power_limit_uw")
            tau_us = read_int(entry / "constraint_0_time_window_us")
            max_e = read_int(entry / "max_energy_range_uj")
            domains.append(
                {
                    "id": entry.name,
                    "name": name,
                    "energy_readable": err is None,
                    "energy_error": err,
                    "energy_uj": int(energy_raw) if (err is None and energy_raw and energy_raw.isdigit()) else None,
                    "max_energy_range_uj": max_e,
                    "pl1_w": round(pl1_uw / 1_000_000.0, 1) if pl1_uw else None,
                    "pl2_w": round(pl2_uw / 1_000_000.0, 1) if pl2_uw else None,
                    "tau_s": round(tau_us / 1_000_000.0, 2) if tau_us else None,
                    "enabled": bool(read_int(entry / "enabled", 1)),
                }
            )
        return domains

    def get_kernel_modules_status(self) -> Dict[str, Any]:
        loaded = read_loaded_modules()
        status = {mod: (mod in loaded) for mod in RELEVANT_KERNEL_MODULES}
        return {
            "secure_boot": detect_secure_boot(),
            "privileged": is_privileged(),
            "driver_backend": self._driver.backend,
            "modules": status,
        }

    def get_full_lab_report(self) -> Dict[str, Any]:
        """Return the complete Unlimited Hardware Access inspection bundle."""
        return {
            "timestamp": round(time.time(), 2),
            "kernel_status": self.get_kernel_modules_status(),
            "wmi_devices": self.enumerate_wmi_devices(),
            "hidraw_devices": self.enumerate_hidraw_devices(),
            "pcie_devices": self.enumerate_pcie_devices(),
            "cooling_devices": self.enumerate_cooling_devices(),
            "thermal_zones": self.enumerate_thermal_zones(),
            "rapl_domains": self.enumerate_rapl_domains(),
        }

    def wmi_raw_query(self, method_id: str, arg: str, confirm: bool = False) -> Dict[str, Any]:
        """Guarded wrapper around helion_ec's root-only wmi_raw_query sysfs node."""
        if not confirm:
            raise HardwareAccessError(
                "Raw WMI query rejected: explicit confirm=true is required for safety.",
                code="confirmation_required",
                hint="Pass confirm=true only after verifying the Acer WMI Gaming v4 method ID and payload.",
            )
        try:
            mid_int = int(str(method_id).strip(), 0)
            arg_int = int(str(arg).strip(), 0)
        except ValueError as exc:
            raise HardwareAccessError(
                f"Invalid hex/integer WMI arguments: method_id={method_id!r}, arg={arg!r}",
                code="invalid_param",
            ) from exc

        if mid_int < 0 or mid_int > 0xFF:
            raise HardwareAccessError(f"WMI method_id out of range (0x00..0xFF): {hex(mid_int)}", code="invalid_param")
        if arg_int < 0 or arg_int > 0xFFFFFFFFFFFFFFFF:
            raise HardwareAccessError("WMI arg out of 64-bit unsigned range", code="invalid_param")

        raw_out = self._driver.wmi_raw_query(f"0x{mid_int:02x}", f"0x{arg_int:x}")
        return {
            "method_id": f"0x{mid_int:02x}",
            "arg": f"0x{arg_int:x}",
            "response": raw_out,
        }

    def export_snapshot(
        self,
        telemetry: Dict[str, Any],
        capabilities: Dict[str, Any],
        state: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Build a full JSON diagnostic snapshot bundle for export/debugging."""
        return {
            "schema": "helion.diagnostic_snapshot.v1",
            "exported_at": round(time.time(), 2),
            "telemetry": telemetry,
            "capabilities": capabilities,
            "state": state,
            "hardware_lab": self.get_full_lab_report(),
        }
