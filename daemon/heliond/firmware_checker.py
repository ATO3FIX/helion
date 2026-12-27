"""BIOS & LVFS (fwupdmgr) Firmware Update Center backend (read-only audit, never auto-flashes BIOS)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .sysfs_utils import read_text

DEFAULT_MANIFEST_PATHS = (
    Path("/opt/helion/packaging/firmware-manifest.json"),
    Path(__file__).resolve().parent.parent.parent / "packaging" / "firmware-manifest.json",
)

# Priority keywords to surface key laptop firmware devices first
_PRIORITY_KEYWORDS = (
    "system firmware",
    "bios",
    "uefi",
    "spi",
    "nvme",
    "ssd",
    "lexar",
    "micron",
    "microcode",
    "cpu",
    "processor",
    "thunderbolt",
    "usb4",
    "camera",
    "webcam",
    "tpm",
    "me",
    "csme",
)


def extract_acer_model_code(product_name: str) -> str:
    """Extract clean Acer model code like 'PHN16-73' from 'Predator PHN16-73'."""
    raw = (product_name or "").strip()
    m = re.search(r"\b([A-Z]{2,5}\d{2,3}[A-Z]?-\d{2,3}[A-Z]?)\b", raw.upper())
    if m:
        return m.group(1)
    # Fallback: strip common marketing prefixes
    cleaned = re.sub(r"^(Acer|Predator|Nitro|Swift|Aspire)\s+", "", raw, flags=re.IGNORECASE).strip()
    return cleaned or "UNKNOWN"


def _parse_version_tuple(version: str) -> Optional[Tuple[int, ...]]:
    """Extract numeric version tuple from strings like 'V1.28', '1.28.0', 'v2.04'."""
    if not version:
        return None
    nums = re.findall(r"\d+", version)
    if not nums:
        return None
    return tuple(int(n) for n in nums)


def _compare_bios_versions(installed: str, latest: str) -> str:
    """Compare installed vs latest BIOS version strings."""
    inst_t = _parse_version_tuple(installed)
    lat_t = _parse_version_tuple(latest)
    if inst_t is None or lat_t is None:
        return "unknown"
    # Pad shorter tuple with zeros for semantic comparison
    max_len = max(len(inst_t), len(lat_t))
    inst_p = inst_t + (0,) * (max_len - len(inst_t))
    lat_p = lat_t + (0,) * (max_len - len(lat_t))
    if inst_p == lat_p:
        return "up_to_date"
    if inst_p < lat_p:
        return "update_available"
    return "newer_than_manifest"


def _load_manifest() -> Tuple[Optional[Dict[str, Any]], str]:
    """Load firmware manifest from optional HTTPS env URL (5s timeout) or local packaging manifest."""
    remote_url = (os.environ.get("HELION_FIRMWARE_MANIFEST_URL") or "").strip()
    if remote_url.startswith("https://"):
        try:
            req = urllib.request.Request(remote_url, headers={"User-Agent": "HELION-FirmwareChecker/2.1"})
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if isinstance(data, dict) and isinstance(data.get("models"), dict):
                    return data, "remote_https"
        except (OSError, urllib.error.URLError, json.JSONDecodeError, ValueError):
            pass

    for path in DEFAULT_MANIFEST_PATHS:
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("models"), dict):
                    return data, "local"
            except (OSError, json.JSONDecodeError):
                continue

    return None, "none"


def _device_priority_score(dev: Dict[str, Any]) -> Tuple[int, str]:
    hay = f"{dev.get('name', '')} {dev.get('summary', '')} {dev.get('vendor', '')}".lower()
    for idx, kw in enumerate(_PRIORITY_KEYWORDS):
        if kw in hay:
            return (idx, dev.get("name", ""))
    return (len(_PRIORITY_KEYWORDS) + 1, dev.get("name", ""))


def _query_lvfs(refresh_lvfs: bool = False) -> Dict[str, Any]:
    """Query Linux LVFS via fwupdmgr cleanly (treats get-updates exit code 2 as up_to_date)."""
    fwupd = shutil.which("fwupdmgr")
    if not fwupd:
        return {
            "available": False,
            "status": "unavailable",
            "device_count": 0,
            "update_count": 0,
            "devices": [],
            "updates": [],
            "note": "fwupdmgr not installed (install package `fwupd`).",
        }

    refresh_note: Optional[str] = None
    if refresh_lvfs:
        try:
            p_ref = subprocess.run(
                [fwupd, "refresh", "--force"],
                capture_output=True,
                text=True,
                timeout=25.0,
                check=False,
            )
            if p_ref.returncode not in (0, 2):
                msg = (p_ref.stderr or p_ref.stdout or "").strip()
                if msg:
                    refresh_note = f"LVFS refresh note: {msg.splitlines()[0]}"
        except (OSError, subprocess.SubprocessError) as exc:
            refresh_note = f"LVFS refresh skipped: {exc}"

    # 1. Enumerate firmware devices via `fwupdmgr get-devices --json`
    devices: List[Dict[str, Any]] = []
    try:
        p_dev = subprocess.run(
            [fwupd, "get-devices", "--json"],
            capture_output=True,
            text=True,
            timeout=10.0,
            check=False,
        )
        raw_out = (p_dev.stdout or "").strip()
        if not raw_out:
            err_msg = (p_dev.stderr or "").strip() or f"fwupdmgr exited with code {p_dev.returncode}"
            return {
                "available": False,
                "status": "unavailable",
                "device_count": 0,
                "update_count": 0,
                "devices": [],
                "updates": [],
                "note": err_msg.splitlines()[0],
            }
        parsed = json.loads(raw_out)
        if isinstance(parsed, dict) and "Error" in parsed:
            err_obj = parsed["Error"]
            err_msg = err_obj.get("Message", "fwupd daemon unavailable") if isinstance(err_obj, dict) else str(err_obj)
            return {
                "available": False,
                "status": "unavailable",
                "device_count": 0,
                "update_count": 0,
                "devices": [],
                "updates": [],
                "note": err_msg,
            }

        raw_devs = parsed.get("Devices", []) if isinstance(parsed, dict) else []
        for d in raw_devs:
            if not isinstance(d, dict):
                continue
            flags = [str(f).lower() for f in (d.get("Flags") or [])]
            guids = d.get("Guid") or []
            devices.append(
                {
                    "name": str(d.get("Name") or "Unknown Device"),
                    "vendor": str(d.get("Vendor") or "Unknown"),
                    "version": str(d.get("Version") or "—"),
                    "summary": str(d.get("Summary") or ""),
                    "updatable": ("updatable" in flags) or ("updatable-hidden" in flags),
                    "guid": str(guids[0]) if guids else None,
                }
            )
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        return {
            "available": False,
            "status": "unavailable",
            "device_count": 0,
            "update_count": 0,
            "devices": [],
            "updates": [],
            "note": str(exc),
        }

    # Prioritize key firmware devices (BIOS/SPI, NVMe, CPU microcode, Thunderbolt, Webcam), max 12
    total_dev_count = len(devices)
    devices.sort(key=_device_priority_score)
    top_devices = devices[:12]

    # 2. Query available LVFS updates via `fwupdmgr get-updates --json`
    updates: List[Dict[str, Any]] = []
    lvfs_status = "up_to_date"
    try:
        p_upd = subprocess.run(
            [fwupd, "get-updates", "--json"],
            capture_output=True,
            text=True,
            timeout=10.0,
            check=False,
        )
        # fwupdmgr exit code 2 means "no updates available" (normal/healthy!)
        if p_upd.returncode == 2:
            updates = []
            lvfs_status = "up_to_date"
        elif p_upd.stdout.strip():
            upd_data = json.loads(p_upd.stdout)
            if isinstance(upd_data, dict) and "Error" not in upd_data:
                for dev in upd_data.get("Devices", []):
                    if not isinstance(dev, dict):
                        continue
                    cur_ver = str(dev.get("Version") or "—")
                    dev_name = str(dev.get("Name") or "Unknown Device")
                    for rel in dev.get("Releases", []):
                        if not isinstance(rel, dict):
                            continue
                        updates.append(
                            {
                                "device": dev_name,
                                "current_version": cur_ver,
                                "new_version": str(rel.get("Version") or "unknown"),
                                "summary": str(rel.get("Summary") or rel.get("Description") or "").strip()[:200],
                            }
                        )
            if updates:
                lvfs_status = "updates_available"
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        pass

    return {
        "available": True,
        "status": lvfs_status,
        "device_count": total_dev_count,
        "update_count": len(updates),
        "devices": top_devices,
        "updates": updates,
        "note": refresh_note,
    }


class FirmwareChecker:
    """Read-only BIOS & LVFS firmware status auditor (never auto-flashes BIOS)."""

    def check_updates(self, *, refresh_lvfs: bool = False) -> Dict[str, Any]:
        product_name = read_text("/sys/class/dmi/id/product_name", "Unknown") or "Unknown"
        board_name = read_text("/sys/class/dmi/id/board_name", "Unknown") or "Unknown"
        installed_bios = read_text("/sys/class/dmi/id/bios_version", "Unknown") or "Unknown"
        bios_date = read_text("/sys/class/dmi/id/bios_date", "Unknown") or "Unknown"
        bios_vendor = read_text("/sys/class/dmi/id/bios_vendor", "Unknown") or "Unknown"
        ec_version = read_text("/sys/class/dmi/id/ec_firmware_release", "Unknown") or "Unknown"

        model_code = extract_acer_model_code(product_name)
        default_url = f"https://www.acer.com/us-en/support/product-support/{model_code}/downloads"

        manifest, manifest_source = _load_manifest()
        entry: Optional[Dict[str, Any]] = None
        if isinstance(manifest, dict):
            models = manifest.get("models") or {}
            entry = models.get(model_code)
            if entry is None:
                # Secondary lookup by board_name
                for m_entry in models.values():
                    if isinstance(m_entry, dict) and m_entry.get("board_name") == board_name:
                        entry = m_entry
                        break

        latest_known = str(entry.get("latest_bios")) if (entry and entry.get("latest_bios")) else None
        latest_date = str(entry.get("release_date")) if (entry and entry.get("release_date")) else None
        official_url = str(entry.get("official_url")) if (entry and entry.get("official_url")) else default_url
        manifest_notes = str(entry.get("notes")) if (entry and entry.get("notes")) else None

        bios_status = _compare_bios_versions(installed_bios, latest_known) if latest_known else "unknown"

        lvfs = _query_lvfs(refresh_lvfs=bool(refresh_lvfs))

        # Detect /sys/class/firmware-attributes/ (exposed by Dell/Lenovo/HP BIOS WMI, absent on Acer InsydeH2O)
        fa_root = Path("/sys/class/firmware-attributes")
        fa_supported = False
        fa_count = 0
        if fa_root.is_dir():
            try:
                drivers = [d for d in fa_root.iterdir() if d.is_dir()]
                for drv_dir in drivers:
                    attr_dir = drv_dir / "attributes"
                    if attr_dir.is_dir():
                        fa_count += sum(1 for a in attr_dir.iterdir() if a.is_dir())
                fa_supported = len(drivers) > 0
            except OSError:
                pass
        fa_note = (
            f"Linux firmware-attributes exposed ({fa_count} BIOS settings available)."
            if fa_supported
            else "Not exposed by Acer InsydeH2O firmware (Linux /sys/class/firmware-attributes is absent; use Reboot to UEFI BIOS Setup to change Secure Boot or BIOS options)."
        )

        return {
            "checked_at": round(time.time(), 2),
            "bios_attributes_supported": fa_supported,
            "bios_attributes_count": fa_count,
            "note": fa_note,
            "bios": {
                "model_code": model_code,
                "product_name": product_name,
                "board_name": board_name,
                "installed_version": installed_bios,
                "bios_date": bios_date,
                "bios_vendor": bios_vendor,
                "ec_version": ec_version,
                "latest_known_version": latest_known,
                "latest_release_date": latest_date,
                "manifest_source": manifest_source,
                "manifest_notes": manifest_notes,
                "status": bios_status,
                "official_acer_url": official_url,
                "bios_attributes_supported": fa_supported,
                "bios_attributes_count": fa_count,
                "bios_attributes_note": fa_note,
            },
            "lvfs": lvfs,
        }
