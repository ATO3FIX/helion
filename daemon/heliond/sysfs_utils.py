"""Defensive sysfs, procfs, and Linux hardware helper utilities."""

from __future__ import annotations

import errno
import os
import subprocess
from pathlib import Path
from typing import Dict, List, Optional, Tuple


class HardwareAccessError(Exception):
    """Structured error for sysfs/HID/hardware control failures."""

    def __init__(self, message: str, code: str = "hw_error", hint: Optional[str] = None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.hint = hint

    def to_dict(self) -> Dict[str, Optional[str]]:
        return {"code": self.code, "message": self.message, "hint": self.hint}


def read_text(path: str | Path, default: Optional[str] = None) -> Optional[str]:
    """Read and strip a text file, returning default on any read error."""
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return default


def read_text_checked(path: str | Path) -> Tuple[Optional[str], Optional[str]]:
    """Read a text file, returning (value, error_kind) where error_kind is 'eacces'|'enoent'|'oserror'|None."""
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace").strip(), None
    except PermissionError:
        return None, "eacces"
    except FileNotFoundError:
        return None, "enoent"
    except OSError:
        return None, "oserror"


def read_int(path: str | Path, default: Optional[int] = None) -> Optional[int]:
    """Read an integer from a sysfs/procfs file."""
    raw = read_text(path)
    if raw is None or raw == "":
        return default
    try:
        return int(raw.split()[0], 0)
    except (ValueError, IndexError):
        return default


def read_float(path: str | Path, default: Optional[float] = None) -> Optional[float]:
    """Read a float from a sysfs/procfs file."""
    raw = read_text(path)
    if raw is None or raw == "":
        return default
    try:
        return float(raw.split()[0])
    except (ValueError, IndexError):
        return default


def write_text(path: str | Path, value: str, hint: Optional[str] = None) -> None:
    """Write a string to a sysfs node with structured error reporting."""
    p = Path(path)
    try:
        with p.open("w", encoding="utf-8") as fh:
            fh.write(str(value))
    except PermissionError as exc:
        raise HardwareAccessError(
            f"Permission denied writing {p}: requires root or heliond daemon privileges",
            code="permission_denied",
            hint=hint or "Run via privileged heliond service (sudo systemctl start heliond) or with sudo.",
        ) from exc
    except FileNotFoundError as exc:
        raise HardwareAccessError(
            f"Hardware interface not available: {p}",
            code="not_available",
            hint=hint or "Ensure the required kernel driver (e.g. helion_ec) is loaded.",
        ) from exc
    except OSError as exc:
        if exc.errno == errno.EROFS:
            raise HardwareAccessError(
                f"Read-only sysfs for {p}: requires privileged host access or heliond daemon",
                code="read_only_fs",
                hint=hint or "Run via privileged host heliond service (sudo systemctl start heliond).",
            ) from exc
        raise HardwareAccessError(
            f"Hardware write failed for {p}: {exc.strerror or exc}",
            code="io_error",
            hint=hint,
        ) from exc


def parse_uevent(path: str | Path) -> Dict[str, str]:
    """Parse a Linux sysfs uevent file into a key-value dict."""
    result: Dict[str, str] = {}
    raw = read_text(path)
    if not raw:
        return result
    for line in raw.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            result[k.strip()] = v.strip()
    return result


def parse_cpulist(spec: Optional[str]) -> List[int]:
    """Parse Linux cpulist syntax like '0-7,12,16-23' into sorted ints."""
    if not spec:
        return []
    cpus: List[int] = []
    for part in spec.strip().split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            bounds = part.split("-", 1)
            try:
                lo, hi = int(bounds[0]), int(bounds[1])
                cpus.extend(range(lo, hi + 1))
            except ValueError:
                continue
        else:
            try:
                cpus.append(int(part))
            except ValueError:
                continue
    return sorted(set(cpus))


def is_privileged() -> bool:
    """Return True if running with effective root privileges."""
    try:
        return os.geteuid() == 0
    except AttributeError:
        return False


def is_writable(path: str | Path) -> bool:
    """Return True if a path exists and is writable by the current process."""
    p = Path(path)
    return p.exists() and os.access(p, os.W_OK)


def detect_secure_boot() -> str:
    """Detect Secure Boot state ('enabled' | 'disabled' | 'unknown')."""
    # 1. Try reading EFI variable directly (no subprocess overhead)
    efivars = Path("/sys/firmware/efi/efivars")
    if efivars.is_dir():
        try:
            for entry in efivars.iterdir():
                if entry.name.startswith("SecureBoot-"):
                    data = entry.read_bytes()
                    if len(data) >= 5:
                        return "enabled" if data[4] == 1 else "disabled"
        except OSError:
            pass

    # 2. Fallback to mokutil --sb-state
    try:
        proc = subprocess.run(
            ["mokutil", "--sb-state"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        out = (proc.stdout + " " + proc.stderr).lower()
        if "secureboot enabled" in out:
            return "enabled"
        if "secureboot disabled" in out:
            return "disabled"
    except (OSError, subprocess.SubprocessError):
        pass

    return "unknown"


def read_os_pretty_name() -> str:
    """Read PRETTY_NAME from /etc/os-release."""
    raw = read_text("/etc/os-release", "")
    if raw:
        for line in raw.splitlines():
            if line.startswith("PRETTY_NAME="):
                val = line.split("=", 1)[1].strip()
                return val.strip('"').strip("'")
    return "Linux"


def read_loaded_modules() -> Dict[str, int]:
    """Parse /proc/modules into {module_name: size_bytes}."""
    mods: Dict[str, int] = {}
    raw = read_text("/proc/modules", "")
    if not raw:
        return mods
    for line in raw.splitlines():
        parts = line.split()
        if len(parts) >= 2:
            try:
                mods[parts[0]] = int(parts[1])
            except ValueError:
                mods[parts[0]] = 0
    return mods
