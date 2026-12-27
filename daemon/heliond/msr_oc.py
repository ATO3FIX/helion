"""Intel Core Ultra 9 275HX MSR FIVR Voltage Offset (0x150), Turbo Ratio (0x1AD), and Raw MSR Lab."""

from __future__ import annotations

import errno
import os
import re
import struct
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .sysfs_utils import HardwareAccessError, read_text

# Intel x86 Model-Specific Registers (MSRs)
MSR_OC_MAILBOX = 0x150
MSR_FLEX_RATIO = 0x194
MSR_TURBO_RATIO_LIMIT = 0x1AD
MSR_UNCORE_RATIO_LIMIT = 0x620
MSR_ATOM_TURBO_RATIO_LIMIT = 0x650

SANCTIONED_MSR_UNLOCK_HINT = (
    "Sanctioned unlock: Reboot -> F2 BIOS Setup -> disable Secure Boot so Linux clears "
    "lockdown=integrity and unlocks /dev/cpu/*/msr (plus ensure BIOS OC Lock is disabled)."
)

# Intel OC Mailbox commands (MSR 0x150)
OC_MAILBOX_BUSY = 1 << 63
OC_CMD_READ_VOLTAGE_OFFSET = 0x10
OC_CMD_WRITE_VOLTAGE_OFFSET = 0x11

# Voltage plane indices and safe clamping bounds (mV)
VOLTAGE_PLANES: Dict[str, Tuple[int, float, float]] = {
    "p_core": (0, -150.0, 50.0),
    "igpu": (1, -150.0, 50.0),
    "ring_cache": (2, -150.0, 50.0),
    "system_agent": (3, -100.0, 50.0),
    "e_core": (4, -150.0, 50.0),
}


def encode_voltage_offset_mv(mv: float) -> int:
    """Encode a millivolt offset into Intel OC Mailbox 11-bit signed fixed-point (bits [31:21])."""
    steps = int(round(float(mv) * 1.024))
    steps = max(-1024, min(1023, steps))
    raw11 = steps & 0x7FF
    return raw11 << 21


def decode_voltage_offset_mv(msr_val: int) -> float:
    """Decode Intel OC Mailbox voltage offset (bits [31:21]) into millivolts."""
    raw11 = (int(msr_val) >> 21) & 0x7FF
    if raw11 >= 1024:
        raw11 -= 2048
    return round(raw11 / 1.024, 1)


def read_kernel_lockdown_mode() -> str:
    """Parse /sys/kernel/security/lockdown -> 'none' | 'integrity' | 'confidentiality' | 'unknown'."""
    raw = read_text("/sys/kernel/security/lockdown")
    if not raw:
        return "unknown"
    m = re.search(r"\[([^\]]+)\]", raw)
    if m:
        return m.group(1).strip().lower()
    return raw.strip().lower()


class MsrOverclockController:
    """Guarded MSR reader/writer for Intel OC Mailbox FIVR undervolting, Turbo Ratios, and raw MSR lab."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._last_offsets: Dict[str, Optional[float]] = {k: None for k in VOLTAGE_PLANES}
        self._verified_boot_apply: bool = False
        self._ratio_state: Dict[str, int] = {
            "p_core_max_ratio": 54,
            "p_core_all_ratio": 50,
            "e_core_max_ratio": 47,
            "e_core_all_ratio": 45,
        }
        self._uncore_state: Dict[str, int] = {
            "ring_min_ratio": 8,
            "ring_max_ratio": 42,
        }

    def _msr_path(self, cpu_id: int = 0) -> Path:
        return Path(f"/dev/cpu/{int(cpu_id)}/msr")

    def _read_msr_raw(self, cpu_id: int, reg: int) -> int:
        path = self._msr_path(cpu_id)
        fd = -1
        try:
            fd = os.open(str(path), os.O_RDONLY)
            data = os.pread(fd, 8, reg)
            if len(data) != 8:
                raise HardwareAccessError(f"Short MSR read from {path} reg {hex(reg)}", code="msr_io_error")
            return struct.unpack("<Q", data)[0]
        except PermissionError as exc:
            raise HardwareAccessError(
                f"Permission denied reading MSR {hex(reg)} on CPU {cpu_id}: requires root",
                code="permission_denied",
                hint="Run via privileged heliond service (root).",
            ) from exc
        except FileNotFoundError as exc:
            raise HardwareAccessError(
                f"MSR device {path} not present (load msr kernel module: modprobe msr)",
                code="msr_missing",
                hint="Run `sudo modprobe msr` to expose /dev/cpu/*/msr.",
            ) from exc
        except OSError as exc:
            if exc.errno == errno.EPERM:
                raise HardwareAccessError(
                    f"Kernel rejected MSR read ({hex(reg)}): likely blocked by Secure Boot lockdown",
                    code="lockdown_blocked",
                    hint="Disable Secure Boot or kernel lockdown to allow raw MSR access.",
                ) from exc
            raise HardwareAccessError(f"MSR read failed for {hex(reg)}: {exc.strerror or exc}", code="msr_io_error") from exc
        finally:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass

    def _write_msr_raw(self, cpu_id: int, reg: int, value: int) -> None:
        path = self._msr_path(cpu_id)
        fd = -1
        try:
            fd = os.open(str(path), os.O_WRONLY)
            payload = struct.pack("<Q", int(value) & 0xFFFFFFFFFFFFFFFF)
            written = os.pwrite(fd, payload, reg)
            if written != 8:
                raise HardwareAccessError(f"Short MSR write to {path} reg {hex(reg)}", code="msr_io_error")
        except PermissionError as exc:
            raise HardwareAccessError(
                f"Permission denied writing MSR {hex(reg)} on CPU {cpu_id}: requires root",
                code="permission_denied",
                hint="Run via privileged heliond service (root).",
            ) from exc
        except FileNotFoundError as exc:
            raise HardwareAccessError(
                f"MSR device {path} not present (load msr kernel module: modprobe msr)",
                code="msr_missing",
                hint="Run `sudo modprobe msr`.",
            ) from exc
        except OSError as exc:
            if exc.errno in (errno.EPERM, errno.EACCES):
                raise HardwareAccessError(
                    f"Kernel blocked MSR write ({hex(reg)}): Secure Boot lockdown or BIOS OC Lock active",
                    code="lockdown_blocked",
                    hint="Requires kernel lockdown=none and BIOS Overclocking Lock disabled.",
                ) from exc
            if exc.errno == errno.EROFS:
                raise HardwareAccessError(
                    f"Read-only device for {path}",
                    code="read_only_fs",
                    hint="Run via privileged host heliond service.",
                ) from exc
            raise HardwareAccessError(f"MSR write failed for {hex(reg)}: {exc.strerror or exc}", code="msr_io_error") from exc
        finally:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass

    def get_msr_status(self) -> Dict[str, Any]:
        """Probe kernel lockdown, /dev/cpu/0/msr permissions, and IA32_OC_LOCK (MSR 0x194 bit 20)."""
        with self._lock:
            lockdown = read_kernel_lockdown_mode()
            msr0 = self._msr_path(0)
            present = msr0.exists()
            readable = present and os.access(msr0, os.R_OK)
            writable = present and os.access(msr0, os.W_OK)
            oc_locked: Optional[bool] = None

            if readable:
                try:
                    flex = self._read_msr_raw(0, MSR_FLEX_RATIO)
                    oc_locked = bool((flex >> 20) & 1)
                except HardwareAccessError:
                    oc_locked = None

            lockdown_blocks = lockdown in ("integrity", "confidentiality")
            can_write = bool(present and writable and not lockdown_blocks and (oc_locked is False))

            if not present:
                reason = "/dev/cpu/0/msr not found (run `sudo modprobe msr`)"
            elif lockdown_blocks:
                reason = f"Kernel lockdown ({lockdown}) blocks /dev/cpu/*/msr writes"
            elif not writable:
                reason = "Requires root privileges (heliond service) to access /dev/cpu/0/msr"
            elif oc_locked is True:
                reason = "BIOS IA32_OC_LOCK (MSR 0x194 bit 20) is locked by firmware"
            elif oc_locked is None:
                reason = "Unable to verify MSR_FLEX_RATIO (0x194) OC_LOCK status"
            else:
                reason = "Unlocked and writable"

            return {
                "lockdown_mode": lockdown,
                "msr_device_present": present,
                "msr_readable": readable,
                "msr_writable": writable,
                "oc_locked": oc_locked,
                "can_write": can_write,
                "verified_boot_apply": self._verified_boot_apply,
                "reason": reason,
            }

    def read_voltage_offsets(self) -> Dict[str, Optional[float]]:
        """Read FIVR voltage offsets (mV) from Intel OC Mailbox (MSR 0x150) when unlocked."""
        with self._lock:
            status = self.get_msr_status()
            if not status["can_write"]:
                # OC Mailbox reads require writing the read-command to MSR 0x150 first
                return dict(self._last_offsets)

            offsets: Dict[str, Optional[float]] = {}
            for name, (plane, _lo, _hi) in VOLTAGE_PLANES.items():
                try:
                    cmd = OC_MAILBOX_BUSY | (plane << 40) | (OC_CMD_READ_VOLTAGE_OFFSET << 32)
                    self._write_msr_raw(0, MSR_OC_MAILBOX, cmd)
                    reply = self._read_msr_raw(0, MSR_OC_MAILBOX)
                    offsets[name] = decode_voltage_offset_mv(reply)
                except HardwareAccessError:
                    offsets[name] = self._last_offsets.get(name)
            self._last_offsets = dict(offsets)
            return offsets

    def set_voltage_offsets(
        self,
        *,
        p_core_mv: Optional[float] = None,
        igpu_mv: Optional[float] = None,
        ring_cache_mv: Optional[float] = None,
        system_agent_mv: Optional[float] = None,
        e_core_mv: Optional[float] = None,
        confirm: bool = False,
        verified_boot_apply: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Write clamped FIVR millivolt offsets to Intel OC Mailbox (MSR 0x150)."""
        if not confirm:
            raise HardwareAccessError(
                "FIVR voltage offset write rejected: confirm=true is required for safety.",
                code="confirmation_required",
                hint="Arm the Expert Interlock / pass confirm=true to write MSR 0x150 voltage offsets.",
            )

        with self._lock:
            status = self.get_msr_status()
            if not status["can_write"]:
                raise HardwareAccessError(
                    f"Cannot write FIVR MSR 0x150: {status['reason']}",
                    code="msr_locked",
                    hint="Requires root + kernel lockdown=none + BIOS OC Lock disabled.",
                )

            req_map = {
                "p_core": p_core_mv,
                "igpu": igpu_mv,
                "ring_cache": ring_cache_mv,
                "system_agent": system_agent_mv,
                "e_core": e_core_mv,
            }
            applied: Dict[str, float] = {}
            for key, val in req_map.items():
                if val is None:
                    continue
                plane, lo, hi = VOLTAGE_PLANES[key]
                clamped = round(max(lo, min(hi, float(val))), 1)
                cmd = (
                    OC_MAILBOX_BUSY
                    | (plane << 40)
                    | (OC_CMD_WRITE_VOLTAGE_OFFSET << 32)
                    | encode_voltage_offset_mv(clamped)
                )
                self._write_msr_raw(0, MSR_OC_MAILBOX, cmd)
                applied[key] = clamped
                self._last_offsets[key] = clamped

            if verified_boot_apply is not None:
                self._verified_boot_apply = bool(verified_boot_apply)

            return {
                "applied_mv": applied,
                "voltage_offsets_mv": self.read_voltage_offsets(),
                "verified_boot_apply": self._verified_boot_apply,
            }

    def read_turbo_ratios(self) -> List[int]:
        """Read 8-byte MSR_TURBO_RATIO_LIMIT (0x1AD) multipliers when readable."""
        with self._lock:
            msr0 = self._msr_path(0)
            if not (msr0.exists() and os.access(msr0, os.R_OK)):
                return []
            try:
                raw = self._read_msr_raw(0, MSR_TURBO_RATIO_LIMIT)
                ratios = [(raw >> (i * 8)) & 0xFF for i in range(8)]
                return [r for r in ratios if r > 0]
            except HardwareAccessError:
                return []

    def write_turbo_ratios(self, ratios: List[int], confirm: bool = False) -> List[int]:
        """Write clamped 8-group multipliers to MSR_TURBO_RATIO_LIMIT (0x1AD)."""
        if not confirm:
            raise HardwareAccessError("Turbo ratio MSR write requires confirm=true.", code="confirmation_required")
        if not ratios or len(ratios) > 8:
            raise HardwareAccessError("Provide 1..8 turbo ratio multipliers (8..60).", code="invalid_param")
        with self._lock:
            status = self.get_msr_status()
            if not status["can_write"]:
                raise HardwareAccessError(
                    f"Cannot write MSR 0x1AD: {status['reason']}",
                    code="msr_locked",
                    hint=SANCTIONED_MSR_UNLOCK_HINT,
                )
            clamped = [max(8, min(60, int(r))) for r in ratios]
            packed = 0
            for idx, r in enumerate(clamped):
                packed |= (r & 0xFF) << (idx * 8)
            self._write_msr_raw(0, MSR_TURBO_RATIO_LIMIT, packed)
            return self.read_turbo_ratios() or clamped

    def read_ratio_summary(self) -> Dict[str, int]:
        """Return P-Core and E-Core max/all-core turbo ratio multipliers (from MSR 0x1AD/0x650 or stock defaults)."""
        with self._lock:
            summary = dict(self._ratio_state)
            p_ratios = self.read_turbo_ratios()
            if p_ratios:
                summary["p_core_max_ratio"] = p_ratios[0]
                summary["p_core_all_ratio"] = p_ratios[-1]
            msr0 = self._msr_path(0)
            if msr0.exists() and os.access(msr0, os.R_OK):
                try:
                    raw_e = self._read_msr_raw(0, MSR_ATOM_TURBO_RATIO_LIMIT)
                    e_vals = [(raw_e >> (i * 8)) & 0xFF for i in range(8)]
                    e_vals = [v for v in e_vals if 8 <= v <= 60]
                    if e_vals:
                        summary["e_core_max_ratio"] = e_vals[0]
                        summary["e_core_all_ratio"] = e_vals[-1]
                except HardwareAccessError:
                    pass
            return summary

    def set_cpu_ratios(
        self,
        *,
        p_core_max_ratio: Optional[int] = None,
        p_core_all_ratio: Optional[int] = None,
        e_core_max_ratio: Optional[int] = None,
        e_core_all_ratio: Optional[int] = None,
        confirm: bool = False,
    ) -> Dict[str, Any]:
        """Write Core Ultra 9 275HX P-Core (0x1AD) and E-Core (0x650) turbo ratio multipliers."""
        if not confirm:
            raise HardwareAccessError(
                "CPU Turbo Ratio MSR write rejected: confirm=true is required for safety.",
                code="confirmation_required",
                hint="Arm Expert Interlock / pass confirm=true to write MSR 0x1AD turbo ratios.",
            )

        with self._lock:
            status = self.get_msr_status()
            if not status["can_write"]:
                raise HardwareAccessError(
                    f"Cannot write CPU Turbo Ratios (MSR 0x1AD): {status['reason']}. {SANCTIONED_MSR_UNLOCK_HINT}",
                    code="msr_locked",
                    hint=SANCTIONED_MSR_UNLOCK_HINT,
                )

            cur = self.read_ratio_summary()
            p_max = max(40, min(60, int(p_core_max_ratio))) if p_core_max_ratio is not None else cur["p_core_max_ratio"]
            p_all = max(36, min(58, int(p_core_all_ratio))) if p_core_all_ratio is not None else cur["p_core_all_ratio"]
            if p_all > p_max:
                p_all = p_max

            e_max = max(36, min(52, int(e_core_max_ratio))) if e_core_max_ratio is not None else cur["e_core_max_ratio"]
            e_all = max(32, min(50, int(e_core_all_ratio))) if e_core_all_ratio is not None else cur["e_core_all_ratio"]
            if e_all > e_max:
                e_all = e_max

            # Build smooth 8-group P-Core ratio ramp from p_max (1-2 cores) down to p_all (8 cores)
            p_ramp = [
                int(round(p_max - (p_max - p_all) * (i / 7.0)))
                for i in range(8)
            ]
            packed_p = 0
            for idx, r in enumerate(p_ramp):
                packed_p |= (r & 0xFF) << (idx * 8)
            self._write_msr_raw(0, MSR_TURBO_RATIO_LIMIT, packed_p)

            warnings: List[str] = []
            if e_core_max_ratio is not None or e_core_all_ratio is not None:
                e_ramp = [
                    int(round(e_max - (e_max - e_all) * (i / 7.0)))
                    for i in range(8)
                ]
                packed_e = 0
                for idx, r in enumerate(e_ramp):
                    packed_e |= (r & 0xFF) << (idx * 8)
                try:
                    self._write_msr_raw(0, MSR_ATOM_TURBO_RATIO_LIMIT, packed_e)
                except HardwareAccessError as exc:
                    warnings.append(f"e_core_ratio_msr_0x650: {exc.message}")

            self._ratio_state = {
                "p_core_max_ratio": p_max,
                "p_core_all_ratio": p_all,
                "e_core_max_ratio": e_max,
                "e_core_all_ratio": e_all,
            }
            return {
                "ratios": self.read_ratio_summary(),
                "p_ramp": p_ramp,
                "warnings": warnings,
            }

    def read_uncore_oc(self) -> Dict[str, Any]:
        """Read Intel Cache/Ring ratio (MSR 0x620 bits 6:0 max, 14:8 min) and Ring/SA/iGPU voltages."""
        with self._lock:
            ring_min = self._uncore_state["ring_min_ratio"]
            ring_max = self._uncore_state["ring_max_ratio"]
            msr0 = self._msr_path(0)
            if msr0.exists() and os.access(msr0, os.R_OK):
                try:
                    raw = self._read_msr_raw(0, MSR_UNCORE_RATIO_LIMIT)
                    rmax = raw & 0x7F
                    rmin = (raw >> 8) & 0x7F
                    if 4 <= rmax <= 65:
                        ring_max = rmax
                    if 4 <= rmin <= 65:
                        ring_min = rmin
                except HardwareAccessError:
                    pass
            st = self.get_msr_status()
            volts = self.read_voltage_offsets()
            return {
                "ring_min_ratio": ring_min,
                "ring_max_ratio": ring_max,
                "ring_mv": volts.get("ring_cache"),
                "sa_mv": volts.get("system_agent"),
                "igpu_mv": volts.get("igpu"),
                "can_write": st["can_write"],
                "reason": st["reason"],
            }

    def set_uncore_oc(
        self,
        *,
        ring_min_ratio: Optional[int] = None,
        ring_max_ratio: Optional[int] = None,
        ring_mv: Optional[float] = None,
        sa_mv: Optional[float] = None,
        igpu_mv: Optional[float] = None,
        confirm: bool = False,
    ) -> Dict[str, Any]:
        """Write Intel Cache/Ring ratio (MSR 0x620) and Ring/SA/iGPU FIVR offsets (MSR 0x150)."""
        if not confirm:
            raise HardwareAccessError(
                "Uncore/Cache/Ring MSR write rejected: confirm=true is required for safety.",
                code="confirmation_required",
                hint="Arm Expert Interlock / pass confirm=true to write MSR 0x620 / 0x150.",
            )
        with self._lock:
            st = self.get_msr_status()
            if not st["can_write"]:
                raise HardwareAccessError(
                    f"Cannot write Uncore/Ring OC MSRs: {st['reason']}. {SANCTIONED_MSR_UNLOCK_HINT}",
                    code="msr_locked",
                    hint=SANCTIONED_MSR_UNLOCK_HINT,
                )
            applied: Dict[str, Any] = {}
            if ring_min_ratio is not None or ring_max_ratio is not None:
                cur = self.read_uncore_oc()
                r_min = max(8, min(55, int(ring_min_ratio))) if ring_min_ratio is not None else int(cur["ring_min_ratio"])
                r_max = max(8, min(55, int(ring_max_ratio))) if ring_max_ratio is not None else int(cur["ring_max_ratio"])
                if r_min > r_max:
                    r_min, r_max = r_max, r_min
                val620 = ((r_min & 0x7F) << 8) | (r_max & 0x7F)
                self._write_msr_raw(0, MSR_UNCORE_RATIO_LIMIT, val620)
                self._uncore_state = {"ring_min_ratio": r_min, "ring_max_ratio": r_max}
                applied["ring_min_ratio"] = r_min
                applied["ring_max_ratio"] = r_max

            if any(v is not None for v in (ring_mv, sa_mv, igpu_mv)):
                v_res = self.set_voltage_offsets(
                    ring_cache_mv=ring_mv,
                    system_agent_mv=sa_mv,
                    igpu_mv=igpu_mv,
                    confirm=True,
                )
                applied["voltages_mv"] = v_res.get("applied_mv")

            return {"applied": applied, "uncore_oc": self.read_uncore_oc()}

    def raw_msr_rw(
        self,
        cpu_id: int,
        reg_hex: str,
        value_hex: Optional[str] = None,
        confirm: bool = False,
    ) -> Dict[str, Any]:
        """Guarded raw MSR read/write wrapper for Expert Hardware Lab."""
        cid = int(cpu_id)
        if cid < 0 or cid > 255:
            raise HardwareAccessError(f"Invalid cpu_id {cid}", code="invalid_param")
        try:
            reg = int(str(reg_hex).strip(), 0)
        except ValueError as exc:
            raise HardwareAccessError(f"Invalid MSR register hex: {reg_hex!r}", code="invalid_param") from exc
        if reg < 0 or reg > 0xFFFFFFFF:
            raise HardwareAccessError(f"MSR register out of 32-bit range: {hex(reg)}", code="invalid_param")

        with self._lock:
            if value_hex is None or str(value_hex).strip() == "":
                val = self._read_msr_raw(cid, reg)
                return {
                    "op": "read",
                    "cpu_id": cid,
                    "reg": f"0x{reg:x}",
                    "value": f"0x{val:016x}",
                    "decimal": val,
                }

            if not confirm:
                raise HardwareAccessError(
                    "Raw MSR write rejected: explicit confirm=true is required for safety.",
                    code="confirmation_required",
                    hint="Arm Expert Interlock / pass confirm=true to write raw MSR.",
                )
            try:
                val = int(str(value_hex).strip(), 0)
            except ValueError as exc:
                raise HardwareAccessError(f"Invalid MSR value hex: {value_hex!r}", code="invalid_param") from exc
            if val < 0 or val > 0xFFFFFFFFFFFFFFFF:
                raise HardwareAccessError("MSR value out of 64-bit unsigned range", code="invalid_param")

            status = self.get_msr_status()
            if status["lockdown_mode"] in ("integrity", "confidentiality"):
                raise HardwareAccessError(
                    f"Kernel lockdown ({status['lockdown_mode']}) blocks raw MSR writes",
                    code="lockdown_blocked",
                )

            self._write_msr_raw(cid, reg, val)
            readback = None
            try:
                readback = f"0x{self._read_msr_raw(cid, reg):016x}"
            except HardwareAccessError:
                pass
            return {
                "op": "write",
                "cpu_id": cid,
                "reg": f"0x{reg:x}",
                "written": f"0x{val:016x}",
                "readback": readback,
            }
