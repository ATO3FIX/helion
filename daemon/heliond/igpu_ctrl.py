"""Universal Intel (i915/xe) & AMD (amdgpu) iGPU / Radeon Clock & Power Cap Controller."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Dict, Optional

from .sysfs_utils import HardwareAccessError, parse_uevent, read_int, read_text, write_text


class IgpuController:
    """Auto-detecting iGPU frequency ceiling & boost controller (works with Secure Boot ON!)."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._vendor: str = "none"
        self._driver: str = "none"
        self._pci: str = ""
        self._card_dir: Optional[Path] = None
        self._gt0_dir: Optional[Path] = None
        self._discover()

    def _discover(self) -> None:
        drm_root = Path("/sys/class/drm")
        if not drm_root.is_dir():
            return
        for card in sorted(drm_root.glob("card[0-9]*")):
            if "-" in card.name:
                continue
            dev_dir = card / "device"
            if not dev_dir.exists():
                continue
            uev = parse_uevent(dev_dir / "uevent")
            pci_id = uev.get("PCI_ID", "").upper()
            drv = uev.get("DRIVER", "unknown")
            slot = uev.get("PCI_SLOT_NAME", "")
            short_pci = slot[5:] if slot.startswith("0000:") else slot

            if pci_id.startswith("8086:"):
                self._vendor = "intel"
                self._driver = drv
                self._pci = short_pci or "00:02.0"
                self._card_dir = card
                gt0 = card / "gt/gt0"
                self._gt0_dir = gt0 if gt0.is_dir() else None
                return
            if pci_id.startswith("1002:") and self._card_dir is None:
                self._vendor = "amd"
                self._driver = drv
                self._pci = short_pci
                self._card_dir = card
                self._gt0_dir = None

    def _intel_node(self, suffix: str) -> Optional[Path]:
        if self._gt0_dir is not None:
            p = self._gt0_dir / f"rps_{suffix}_freq_mhz"
            if p.exists():
                return p
        if self._card_dir is not None:
            # xe driver tile0/gt0/freq0 layout
            xe_map = {
                "act": "act_freq",
                "cur": "cur_freq",
                "min": "min_freq",
                "max": "max_freq",
                "RP0": "rp0_freq",
                "RPn": "rpn_freq",
            }
            if suffix in xe_map:
                xp = self._card_dir / "device/tile0/gt0/freq0" / xe_map[suffix]
                if xp.exists():
                    return xp
            p = self._card_dir / f"gt_{suffix}_freq_mhz"
            if p.exists():
                return p
        return None

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            if self._card_dir is None:
                self._discover()
            if self._vendor == "intel" and self._card_dir is not None:
                cur = read_int(self._intel_node("act") or "") or read_int(self._intel_node("cur") or "")
                mn = read_int(self._intel_node("min") or "")
                mx = read_int(self._intel_node("max") or "")
                boost = read_int(self._intel_node("boost") or "")
                hw_min = read_int(self._intel_node("RPn") or "") or mn or 300
                hw_max = read_int(self._intel_node("RP0") or "") or mx or 1900
                return {
                    "available": (mn is not None and mx is not None),
                    "vendor": "intel",
                    "driver": self._driver,
                    "pci": self._pci,
                    "cur_mhz": cur if cur is not None else 0,
                    "min_mhz": mn if mn is not None else hw_min,
                    "max_mhz": mx if mx is not None else hw_max,
                    "boost_mhz": boost if boost is not None else (mx if mx is not None else hw_max),
                    "hw_min_mhz": hw_min,
                    "hw_max_mhz": hw_max,
                    "path": str(self._gt0_dir or self._card_dir),
                }

            if self._vendor == "amd" and self._card_dir is not None:
                dev = self._card_dir / "device"
                sclk_raw = read_text(dev / "pp_dpm_sclk", "") or ""
                freqs = []
                cur_mhz = 0
                for ln in sclk_raw.splitlines():
                    parts = ln.split()
                    for tok in parts:
                        if tok.lower().endswith("mhz"):
                            try:
                                v = int(tok[:-3])
                                freqs.append(v)
                                if "*" in ln:
                                    cur_mhz = v
                            except ValueError:
                                pass
                hw_min = min(freqs) if freqs else 300
                hw_max = max(freqs) if freqs else 2400
                return {
                    "available": bool(freqs),
                    "vendor": "amd",
                    "driver": self._driver,
                    "pci": self._pci,
                    "cur_mhz": cur_mhz,
                    "min_mhz": hw_min,
                    "max_mhz": hw_max,
                    "boost_mhz": hw_max,
                    "hw_min_mhz": hw_min,
                    "hw_max_mhz": hw_max,
                    "path": str(dev),
                }

            return {
                "available": False,
                "vendor": "none",
                "driver": "none",
                "pci": "",
                "cur_mhz": 0,
                "min_mhz": 0,
                "max_mhz": 0,
                "boost_mhz": 0,
                "hw_min_mhz": 0,
                "hw_max_mhz": 0,
                "path": None,
            }

    def set_igpu_oc(
        self,
        *,
        min_mhz: Optional[int] = None,
        max_mhz: Optional[int] = None,
        boost_mhz: Optional[int] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            st = self.get_status()
            if not st["available"]:
                raise HardwareAccessError("iGPU frequency control sysfs interface not available.", code="not_available")

            if self._vendor != "intel":
                raise HardwareAccessError(
                    f"Direct MHz sliders are currently supported on Intel i915/xe (detected vendor '{self._vendor}').",
                    code="not_supported",
                )

            hw_min = int(st["hw_min_mhz"])
            hw_max = int(st["hw_max_mhz"])
            cur_min = int(st["min_mhz"])
            cur_max = int(st["max_mhz"])

            t_min = max(hw_min, min(hw_max, int(round(float(min_mhz))))) if min_mhz is not None else cur_min
            t_max = max(hw_min, min(hw_max, int(round(float(max_mhz))))) if max_mhz is not None else cur_max
            if t_min > t_max:
                if min_mhz is not None and max_mhz is None:
                    t_max = t_min
                elif max_mhz is not None and min_mhz is None:
                    t_min = t_max
                else:
                    t_min, t_max = t_max, t_min

            min_node = self._intel_node("min")
            max_node = self._intel_node("max")
            boost_node = self._intel_node("boost")
            if min_node is None or max_node is None:
                raise HardwareAccessError("Intel iGPU min/max frequency sysfs nodes not found.", code="not_available")

            applied: Dict[str, Any] = {}
            if t_max >= cur_max:
                write_text(max_node, str(t_max))
                write_text(min_node, str(t_min))
            else:
                write_text(min_node, str(t_min))
                write_text(max_node, str(t_max))
            applied["min_mhz"] = t_min
            applied["max_mhz"] = t_max

            if boost_mhz is not None and boost_node is not None:
                t_boost = max(t_min, min(hw_max, int(round(float(boost_mhz)))))
                write_text(boost_node, str(t_boost))
                applied["boost_mhz"] = t_boost

            return {"applied": applied, "igpu_oc": self.get_status()}
