"""Fedora 45 Driver Status Auditor & Allowlisted Streaming Driver Installation Job Runner."""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .driver_bridge import DriverBridge, HELION_EC_PATH
from .nvml_oc import detect_nvidia_pci_driver, _nvml_library_exists
from .rgb_engine import RgbEngine
from .sysfs_utils import HardwareAccessError, detect_secure_boot, is_privileged, read_loaded_modules, read_text
from .thermal_limits import find_tcc_offset_path

MAX_JOB_LOG_LINES = 400


def _run_cmd_short(cmd: List[str], timeout: float = 3.0) -> Tuple[int, str]:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        return proc.returncode, (proc.stdout + "\n" + proc.stderr).strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return -1, str(exc)


def _check_service_active(name: str) -> str:
    rc, out = _run_cmd_short(["systemctl", "is-active", name], timeout=1.5)
    if rc == 0 and out:
        return out.splitlines()[0].strip()
    if "inactive" in out:
        return "inactive"
    if "activating" in out:
        return "activating"
    # Fallback when running inside container/sandbox without systemd PID 1: check /proc
    try:
        for pid_dir in Path("/proc").iterdir():
            if not pid_dir.name.isdigit():
                continue
            comm = read_text(pid_dir / "comm", "") or ""
            if name.replace(".service", "") in comm:
                return "active"
    except OSError:
        pass
    return "unknown"


def _detect_distro() -> Tuple[str, str]:
    """Detect Linux distro family ('fedora'|'arch'|'debian'|'opensuse'|'unknown') and display name."""
    os_id = ""
    os_like = ""
    pretty = "Linux"
    try:
        for raw in Path("/etc/os-release").read_text(encoding="utf-8", errors="ignore").splitlines():
            if raw.startswith("ID="):
                os_id = raw.split("=", 1)[1].strip().strip('"').lower()
            elif raw.startswith("ID_LIKE="):
                os_like = raw.split("=", 1)[1].strip().strip('"').lower()
            elif raw.startswith("PRETTY_NAME="):
                pretty = raw.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    tokens = f" {os_id} {os_like} "
    if any(k in tokens for k in (" fedora ", " rhel ", " centos ", " nobara ", " bazzite ", " rocky ", " almalinux ")):
        return "fedora", pretty
    if any(k in tokens for k in (" arch ", " cachyos ", " endeavouros ", " manjaro ", " garuda ", " steamos ")):
        return "arch", pretty
    if any(k in tokens for k in (" ubuntu ", " debian ", " pop ", " linuxmint ", " elementary ", " zorin ", " kali ")):
        return "debian", pretty
    if any(k in tokens for k in (" opensuse ", " suse ", " opensuse-tumbleweed ", " opensuse-leap ")):
        return "opensuse", pretty
    if shutil.which("dnf"):
        return "fedora", pretty
    if shutil.which("pacman"):
        return "arch", pretty
    if shutil.which("apt-get"):
        return "debian", pretty
    if shutil.which("zypper"):
        return "opensuse", pretty
    return "unknown", pretty


def _query_installed_packages(family: str) -> Tuple[List[str], bool]:
    """Query installed GPU/CUDA/helion packages across rpm, pacman, or dpkg."""
    installed_pkgs: List[str] = []
    rpmfusion_enabled = False
    keywords = ("nvidia", "cuda", "akmod", "helion")

    if shutil.which("rpm"):
        rc_r, out_r = _run_cmd_short(["rpm", "-qa"], timeout=3.0)
        if rc_r == 0 and out_r:
            for pkg in sorted(out_r.splitlines()):
                low = pkg.lower()
                if any(k in low for k in keywords):
                    installed_pkgs.append(pkg.strip())
                if "rpmfusion-nonfree" in low:
                    rpmfusion_enabled = True
    elif shutil.which("pacman"):
        rc_p, out_p = _run_cmd_short(["pacman", "-Q"], timeout=3.0)
        if rc_p == 0 and out_p:
            for pkg in sorted(out_p.splitlines()):
                if any(k in pkg.lower() for k in keywords):
                    installed_pkgs.append(pkg.strip())
    elif shutil.which("dpkg-query"):
        rc_d, out_d = _run_cmd_short(["dpkg-query", "-W", "-f=${Package}-${Version}\n"], timeout=3.0)
        if rc_d == 0 and out_d:
            for pkg in sorted(out_d.splitlines()):
                if any(k in pkg.lower() for k in keywords):
                    installed_pkgs.append(pkg.strip())

    if family == "fedora" and not rpmfusion_enabled:
        repos_dir = Path("/etc/yum.repos.d")
        if repos_dir.is_dir():
            for rf in repos_dir.glob("*rpmfusion*nonfree*.repo"):
                txt = read_text(rf, "") or ""
                if "enabled=1" in txt:
                    rpmfusion_enabled = True
                    break

    return installed_pkgs, rpmfusion_enabled


# Strict allowlisted job catalog (ZERO arbitrary user shell injection!)
# Each entry: (label, requires_reboot, list_of_argv_steps)
def _build_job_steps(job_id: str) -> Tuple[str, bool, List[List[str]]]:
    kver = platform.release()
    family, _pretty = _detect_distro()
    repo_root = Path(__file__).resolve().parent.parent.parent
    sign_mok = repo_root / "packaging" / "sign-mok.sh"
    udev_src = repo_root / "packaging" / "99-helion.rules"

    if job_id == "rebuild_helion_ec":
        steps: List[List[str]] = [
            ["dkms", "status", "helion-ec"],
            ["dkms", "build", "-m", "helion-ec", "-v", "1.0.0", "-k", kver, "--force"],
            ["dkms", "install", "-m", "helion-ec", "-v", "1.0.0", "-k", kver, "--force"],
        ]
        if sign_mok.is_file():
            steps.append(["bash", str(sign_mok), "--kver", kver, "--no-enroll"])
        steps.append(["depmod", "-a", kver])
        steps.append(["modprobe", "-r", "helion_ec"])
        steps.append(["modprobe", "helion_ec"])
        return "Rebuild & Reload helion_ec DKMS Module", False, steps

    if job_id == "reload_helion_ec":
        return (
            "Reload helion_ec Kernel Module",
            False,
            [
                ["modprobe", "-r", "helion_ec"],
                ["modprobe", "helion_ec"],
            ],
        )

    if job_id == "install_nvidia_open":
        if family == "arch":
            return ("Install NVIDIA Open DKMS Driver (pacman)", True, [["pacman", "-S", "--noconfirm", "nvidia-open-dkms", "nvidia-utils"], ["mkinitcpio", "-P"]])
        if family == "debian":
            return ("Install NVIDIA Open Driver (apt)", True, [["apt-get", "update"], ["apt-get", "install", "-y", "nvidia-open"], ["update-initramfs", "-u"]])
        if family == "opensuse":
            return ("Install NVIDIA Open Driver (zypper)", True, [["zypper", "--non-interactive", "install", "-y", "nvidia-open-driver-G06-signed-kmp-default"], ["dracut", "--regenerate-all", "--force"]])
        return (
            "Install NVIDIA Official Open Kernel Driver (akmod-nvidia-open)",
            True,
            [
                ["dnf", "-y", "install", "--allowerasing", "akmod-nvidia-open", "xorg-x11-drv-nvidia-power"],
                ["akmods", "--force"],
                ["dracut", "--regenerate-all", "--force"],
            ],
        )

    if job_id == "install_nvidia_proprietary":
        if family == "arch":
            return ("Install NVIDIA Proprietary DKMS Driver (pacman)", True, [["pacman", "-S", "--noconfirm", "nvidia-dkms", "nvidia-utils"], ["mkinitcpio", "-P"]])
        if family == "debian":
            return ("Install NVIDIA Proprietary Driver (apt)", True, [["apt-get", "update"], ["apt-get", "install", "-y", "nvidia-driver"], ["update-initramfs", "-u"]])
        if family == "opensuse":
            return ("Install NVIDIA Proprietary Driver (zypper)", True, [["zypper", "--non-interactive", "install", "-y", "nvidia-driver-G06-kmp-default"], ["dracut", "--regenerate-all", "--force"]])
        return (
            "Install NVIDIA Proprietary Kernel Driver (akmod-nvidia)",
            True,
            [
                ["dnf", "-y", "install", "--allowerasing", "akmod-nvidia", "xorg-x11-drv-nvidia-power"],
                ["akmods", "--force"],
                ["dracut", "--regenerate-all", "--force"],
            ],
        )

    if job_id == "switch_nouveau":
        if family == "arch":
            return ("Switch to Open-Source Nouveau Driver (pacman)", True, [["pacman", "-Rns", "--noconfirm", "nvidia-open-dkms", "nvidia-dkms"], ["mkinitcpio", "-P"]])
        if family == "debian":
            return ("Switch to Open-Source Nouveau Driver (apt)", True, [["apt-get", "remove", "-y", "nvidia-*"], ["update-initramfs", "-u"]])
        if family == "opensuse":
            return ("Switch to Open-Source Nouveau Driver (zypper)", True, [["zypper", "--non-interactive", "remove", "-y", "nvidia-open-driver-G06-signed-kmp-default", "nvidia-driver-G06-kmp-default"], ["dracut", "--regenerate-all", "--force"]])
        return (
            "Switch to Open-Source Nouveau Driver",
            True,
            [
                ["dnf", "-y", "remove", "akmod-nvidia*", "kmod-nvidia*", "xorg-x11-drv-nvidia*"],
                ["dracut", "--regenerate-all", "--force"],
            ],
        )

    if job_id == "install_cuda":
        if family == "arch":
            return ("Install NVIDIA CUDA Runtime (pacman)", False, [["pacman", "-S", "--noconfirm", "cuda"]])
        if family == "debian":
            return ("Install NVIDIA CUDA Toolkit (apt)", False, [["apt-get", "update"], ["apt-get", "install", "-y", "nvidia-cuda-toolkit"]])
        if family == "opensuse":
            return ("Install NVIDIA CUDA Compute (zypper)", False, [["zypper", "--non-interactive", "install", "-y", "nvidia-compute-G06"]])
        return (
            "Install NVIDIA CUDA & Compute Runtime Libraries",
            False,
            [
                ["dnf", "-y", "install", "xorg-x11-drv-nvidia-cuda", "xorg-x11-drv-nvidia-cuda-libs"],
            ],
        )

    if job_id == "reload_udev":
        steps_u: List[List[str]] = []
        if udev_src.is_file() and not Path("/etc/udev/rules.d/99-helion.rules").exists():
            steps_u.append(["cp", str(udev_src), "/etc/udev/rules.d/99-helion.rules"])
        steps_u.extend(
            [
                ["udevadm", "control", "--reload-rules"],
                ["udevadm", "trigger"],
            ]
        )
        return "Reload HELION udev Rules", False, steps_u

    raise HardwareAccessError(
        f"Unknown driver job '{job_id}'. Allowed: rebuild_helion_ec, reload_helion_ec, install_nvidia_open, install_nvidia_proprietary, switch_nouveau, install_cuda, reload_udev",
        code="invalid_param",
    )


ALLOWED_DRIVER_JOBS = (
    "rebuild_helion_ec",
    "reload_helion_ec",
    "install_nvidia_open",
    "install_nvidia_proprietary",
    "switch_nouveau",
    "install_cuda",
    "reload_udev",
    "enroll_mok",
)

MOK_PUB_PATH = Path("/var/lib/dkms/mok.pub")
MOK_CODE_RE = re.compile(r"^[A-Za-z0-9]{6,20}$")


def _parse_mokutil_short(out: str) -> List[str]:
    """Parse `mokutil --list-enrolled --short` or `--list-new --short` into clean key labels."""
    keys: List[str] = []
    for raw in out.splitlines():
        line = raw.strip()
        if not line:
            continue
        low = line.lower()
        if "efi variables are not supported" in low or "moklistrt is empty" in low or "moknew is empty" in low:
            continue
        keys.append(line)
    return keys


def collect_mok_info() -> Dict[str, Any]:
    """Collect live Secure Boot & DKMS MOK enrollment status cleanly (never crashes without EFI vars)."""
    sb = detect_secure_boot()
    mok_exists = MOK_PUB_PATH.is_file()
    enrolled_keys: List[str] = []
    pending_keys: List[str] = []
    dkms_enrolled = False
    dkms_pending = False

    if shutil.which("mokutil"):
        rc_e, out_e = _run_cmd_short(["mokutil", "--list-enrolled", "--short"], timeout=2.0)
        if rc_e == 0 and out_e:
            enrolled_keys = _parse_mokutil_short(out_e)

        rc_p, out_p = _run_cmd_short(["mokutil", "--list-new", "--short"], timeout=2.0)
        if rc_p == 0 and out_p:
            pending_keys = _parse_mokutil_short(out_p)
            dkms_pending = len(pending_keys) > 0

        if mok_exists:
            rc_t, out_t = _run_cmd_short(["mokutil", "--test-key", str(MOK_PUB_PATH)], timeout=2.0)
            low_t = out_t.lower()
            if "already enrolled" in low_t:
                dkms_enrolled = True
            elif rc_t == 0 and "not enrolled" in low_t:
                dkms_enrolled = False
            elif any("dkms" in k.lower() or "helion" in k.lower() for k in enrolled_keys):
                dkms_enrolled = True

    return {
        "secure_boot": sb,
        "mok_pub_path": str(MOK_PUB_PATH),
        "mok_pub_exists": mok_exists,
        "dkms_key_enrolled": dkms_enrolled,
        "dkms_key_pending": dkms_pending,
        "enrolled_keys": enrolled_keys,
        "pending_keys": pending_keys,
    }


class DriverManager:
    """Live driver stack auditor and allowlisted streaming installer job runner."""

    def __init__(self, driver: DriverBridge, rgb: RgbEngine) -> None:
        self._driver = driver
        self._rgb = rgb
        self._lock = threading.RLock()
        self._cancel_event = threading.Event()
        self._proc: Optional[subprocess.Popen[str]] = None
        self._thread: Optional[threading.Thread] = None

        self._job_state: Dict[str, Any] = {
            "running": False,
            "job": None,
            "label": None,
            "status": "idle",
            "exit_code": None,
            "requires_reboot": False,
            "progress_pct": 0.0,
            "logs": [],
        }

    def get_driver_status(self) -> Dict[str, Any]:
        """Read-only live audit of EC, GPU, and system hardware drivers (never wakes D3cold GPU!)."""
        mods = read_loaded_modules()
        self._driver.refresh_backend()

        # 1. EC Driver audit
        dkms_lines: List[str] = []
        if shutil.which("dkms"):
            rc, out = _run_cmd_short(["dkms", "status"], timeout=2.5)
            if rc == 0 and out:
                dkms_lines = [ln.strip() for ln in out.splitlines() if ln.strip()]

        mok_info = collect_mok_info()
        mok_enrolled: Optional[bool] = mok_info["dkms_key_enrolled"] if (mok_info["enrolled_keys"] or mok_info["secure_boot"] != "unknown") else None

        ec_loaded = ("helion_ec" in mods) or HELION_EC_PATH.is_dir()
        ec_version = (
            read_text(HELION_EC_PATH / "driver_version")
            or (self._driver.driver_version if ec_loaded else None)
            or "not loaded"
        )
        heliond_active = _check_service_active("heliond") == "active" or Path("/run/helion/heliond.sock").exists()
        udev_installed = Path("/etc/udev/rules.d/99-helion.rules").is_file()

        ec_driver = {
            "loaded": ec_loaded,
            "version": ec_version,
            "dkms_status": dkms_lines,
            "mok_enrolled": mok_enrolled,
            "mok_info": mok_info,
            "secure_boot": mok_info["secure_boot"],
            "heliond_active": heliond_active,
            "udev_installed": udev_installed,
            "acer_wmi_loaded": "acer_wmi" in mods,
        }

        # 2. GPU Driver audit
        pci_drv, rt_status = detect_nvidia_pci_driver()
        nv_license = ""
        nv_version = None
        if pci_drv == "nvidia" or "nvidia" in mods:
            rc_l, out_l = _run_cmd_short(["modinfo", "-F", "license", "nvidia"], timeout=2.0)
            if rc_l == 0:
                nv_license = out_l.splitlines()[0].strip() if out_l else ""
            rc_v, out_v = _run_cmd_short(["modinfo", "-F", "version", "nvidia"], timeout=2.0)
            if rc_v == 0:
                nv_version = out_v.splitlines()[0].strip() if out_v else None

        if pci_drv == "nvidia":
            active_driver = "nvidia-open" if ("mit" in nv_license.lower() or "gpl" in nv_license.lower()) else "nvidia-proprietary"
        elif pci_drv == "nouveau":
            active_driver = "nouveau"
        else:
            active_driver = "none"

        distro_family, distro_name = _detect_distro()
        installed_pkgs, rpmfusion_enabled = _query_installed_packages(distro_family)

        cuda_installed = (
            os.path.exists("/lib64/libcuda.so.1")
            or os.path.exists("/usr/lib64/libcuda.so.1")
            or any("nvidia-cuda" in p.lower() for p in installed_pkgs)
        )

        # Read /proc/driver/nvidia/gpus/0000:02:00.0/power safely (pure procfs read, never wakes GPU)
        rtd3_detail = rt_status
        nv_pwr_info = read_text("/proc/driver/nvidia/gpus/0000:02:00.0/power", "") or ""
        for ln in nv_pwr_info.splitlines():
            if ln.lower().startswith("runtime d3 status:"):
                val = ln.split(":", 1)[1].strip()
                rtd3_detail = f"{val} ({rt_status})"
                break

        gpu_driver = {
            "active_driver": active_driver,
            "kernel_module": pci_drv,
            "version": nv_version,
            "license": nv_license or None,
            "cuda_installed": cuda_installed,
            "nvml_available": _nvml_library_exists() and pci_drv == "nvidia",
            "rpmfusion_enabled": rpmfusion_enabled,
            "rtd3_status": rtd3_detail,
            "installed_packages": installed_pkgs,
        }

        # 3. System hardware drivers audit
        system_drivers: List[Dict[str, str]] = []

        tcc_path = find_tcc_offset_path()
        tcc_val = read_text(tcc_path) if tcc_path else None
        system_drivers.append(
            {
                "name": "Intel DTT TCC Offset",
                "device": str(tcc_path) if tcc_path else "0000:00:04.0",
                "status": "active" if tcc_path else "missing",
                "detail": f"offset={tcc_val}°C (TjMax cap {105 - int(tcc_val)}°C)" if (tcc_val and tcc_val.isdigit()) else "Not detected",
            }
        )

        rapl_msr = Path("/sys/class/powercap/intel-rapl:0").is_dir()
        rapl_mmio = Path("/sys/class/powercap/intel-rapl-mmio:0").is_dir()
        system_drivers.append(
            {
                "name": "Intel RAPL",
                "device": "intel-rapl:0 / intel-rapl-mmio:0",
                "status": "active" if (rapl_msr or rapl_mmio) else "missing",
                "detail": f"MSR={'present' if rapl_msr else 'absent'}, MMIO={'present' if rapl_mmio else 'absent'}",
            }
        )

        hid_devs = self._rgb.scan_hid_devices(include_all=False)
        ene = next((h for h in hid_devs if h["vid"] == "0CF2" and h["pid"] == "5130"), None)
        acer_hid = next((h for h in hid_devs if h["vid"] == "1025" and h["pid"] == "174B"), None)
        system_drivers.append(
            {
                "name": "ENEK5130 0CF2:5130",
                "device": ene["path"] if ene else "i2c-ENEK5130",
                "status": ("active" if ene["accessible"] else "no-perm") if ene else "missing",
                "detail": f"{ene['driver']} ({'RW ready' if ene['accessible'] else 'requires udev/root'})" if ene else "Not detected",
            }
        )
        system_drivers.append(
            {
                "name": "Acer 1025:174B",
                "device": acer_hid["path"] if acer_hid else "i2c-1025174B",
                "status": ("active" if acer_hid["accessible"] else "no-perm") if acer_hid else "missing",
                "detail": f"{acer_hid['driver']} ({'RW ready' if acer_hid['accessible'] else 'requires udev/root'})" if acer_hid else "Not detected",
            }
        )

        th_st = _check_service_active("thermald")
        tppd_st = _check_service_active("tuned-ppd")
        system_drivers.append(
            {
                "name": "thermald / tuned-ppd",
                "device": "systemd thermal daemons",
                "status": "active" if (th_st == "active" or tppd_st == "active") else "inactive",
                "detail": f"thermald={th_st}, tuned-ppd={tppd_st}",
            }
        )

        return {
            "distro_family": distro_family,
            "distro_name": distro_name,
            "ec_driver": ec_driver,
            "gpu_driver": gpu_driver,
            "system_drivers": system_drivers,
            "allowed_jobs": list(ALLOWED_DRIVER_JOBS),
            "job_status": self.get_job_status(),
        }

    def get_job_status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "running": self._job_state["running"],
                "job": self._job_state["job"],
                "label": self._job_state["label"],
                "status": self._job_state["status"],
                "exit_code": self._job_state["exit_code"],
                "requires_reboot": self._job_state["requires_reboot"],
                "progress_pct": round(float(self._job_state["progress_pct"]), 1),
                "logs": list(self._job_state["logs"]),
            }

    def _append_log(self, line: str) -> None:
        with self._lock:
            self._job_state["logs"].append(line)
            if len(self._job_state["logs"]) > MAX_JOB_LOG_LINES:
                self._job_state["logs"] = self._job_state["logs"][-MAX_JOB_LOG_LINES:]

    def start_job(self, job_id: str, confirm: bool = False, mok_code: Optional[str] = None) -> Dict[str, Any]:
        job = str(job_id).strip().lower()
        clean_code = "helion123"
        if job == "enroll_mok":
            if mok_code is not None and str(mok_code).strip() != "":
                clean_code = str(mok_code).strip()
            if not MOK_CODE_RE.fullmatch(clean_code):
                raise HardwareAccessError(
                    "Invalid MOK one-time code: must be 6-20 alphanumeric characters (A-Z, a-z, 0-9).",
                    code="invalid_param",
                )
            label = "Queue DKMS MOK Key Enrollment (Secure Boot)"
            req_reboot = True
            steps: List[List[str]] = []
        else:
            label, req_reboot, steps = _build_job_steps(job)

        if not confirm:
            raise HardwareAccessError(
                f"Driver job '{job}' requires explicit confirm=true before execution.",
                code="confirmation_required",
                hint="Confirm the operation in the UI or pass confirm=true.",
            )

        if not is_privileged():
            raise HardwareAccessError(
                f"Driver job '{job}' requires root privileges. Ensure the privileged heliond systemd service is running.",
                code="requires_root",
                hint="Start heliond as root (`sudo systemctl enable --now heliond`) so the UI can delegate driver jobs safely.",
            )

        with self._lock:
            if self._job_state["running"]:
                raise HardwareAccessError("Another driver installation job is already running.", code="job_busy")

            self._cancel_event.clear()
            self._job_state = {
                "running": True,
                "job": job,
                "label": label,
                "status": "running",
                "exit_code": None,
                "requires_reboot": req_reboot,
                "progress_pct": 2.0,
                "logs": [f"[{time.strftime('%H:%M:%S')}] Starting job: {label}"],
            }
            target_fn = self._run_enroll_mok_thread if job == "enroll_mok" else self._run_job_thread
            args = (clean_code,) if job == "enroll_mok" else (job, label, req_reboot, steps)
            self._thread = threading.Thread(
                target=target_fn,
                args=args,
                name=f"helion-drvjob-{job}",
                daemon=True,
            )
            self._thread.start()

        return self.get_job_status()

    def _run_enroll_mok_thread(self, mok_code: str) -> None:
        """Securely hash one-time MOK code into a 0600 temp file and run mokutil --import."""
        tmp_path: Optional[str] = None
        try:
            if not MOK_PUB_PATH.is_file():
                self._append_log(f"ERROR: DKMS MOK public key not found at {MOK_PUB_PATH}")
                with self._lock:
                    self._job_state["status"] = "error"
                    self._job_state["exit_code"] = 2
                return

            self._append_log(f"Generating one-time MOK password hash for {MOK_PUB_PATH}...")
            with self._lock:
                self._job_state["progress_pct"] = 25.0

            p_hash = subprocess.run(
                ["mokutil", "--generate-hash"],
                input=f"{mok_code}\n{mok_code}\n",
                capture_output=True,
                text=True,
                timeout=10.0,
                check=False,
            )
            if p_hash.returncode != 0 or not p_hash.stdout.strip():
                self._append_log(f"mokutil --generate-hash failed (rc={p_hash.returncode}): {p_hash.stderr.strip()}")
                with self._lock:
                    self._job_state["status"] = "error"
                    self._job_state["exit_code"] = p_hash.returncode or 1
                return

            # Extract the $6$... or sha256 hash line
            hash_lines = [ln.strip() for ln in p_hash.stdout.splitlines() if ln.strip().startswith("$")]
            hash_str = hash_lines[-1] if hash_lines else p_hash.stdout.strip().splitlines()[-1]

            fd, tmp_path = tempfile.mkstemp(prefix="helion_mok_", suffix=".hash")
            os.chmod(tmp_path, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(hash_str + "\n")

            self._append_log(f"$ mokutil --import {MOK_PUB_PATH} --hash-file <0600-temp>")
            with self._lock:
                self._job_state["progress_pct"] = 65.0

            p_imp = subprocess.run(
                ["mokutil", "--import", str(MOK_PUB_PATH), "--hash-file", tmp_path],
                capture_output=True,
                text=True,
                timeout=15.0,
                check=False,
            )
            for ln in (p_imp.stdout + "\n" + p_imp.stderr).splitlines():
                if ln.strip():
                    self._append_log(ln.strip())

            if p_imp.returncode != 0:
                with self._lock:
                    self._job_state["status"] = "error"
                    self._job_state["exit_code"] = p_imp.returncode
                return

            with self._lock:
                self._job_state["status"] = "success"
                self._job_state["exit_code"] = 0
                self._job_state["progress_pct"] = 100.0
            self._append_log(
                "MOK key queued! Reboot -> press any key at blue UEFI MOK Manager -> Enroll MOK -> enter your one-time code -> Reboot."
            )
        except Exception as exc:
            self._append_log(f"enroll_mok exception: {exc}")
            with self._lock:
                self._job_state["status"] = "error"
                self._job_state["exit_code"] = -1
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            with self._lock:
                self._job_state["running"] = False

    def _run_job_thread(self, job: str, label: str, req_reboot: bool, steps: List[List[str]]) -> None:
        final_rc = 0
        try:
            total = max(1, len(steps))
            for idx, argv in enumerate(steps):
                if self._cancel_event.is_set():
                    with self._lock:
                        self._job_state["status"] = "cancelled"
                        self._job_state["exit_code"] = -15
                    self._append_log(f"[{time.strftime('%H:%M:%S')}] Job cancelled by user.")
                    return

                self._append_log(f"$ {' '.join(argv)}")
                with self._lock:
                    self._job_state["progress_pct"] = round((idx / total) * 100.0, 1)

                proc = subprocess.Popen(
                    argv,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                )
                with self._lock:
                    self._proc = proc

                assert proc.stdout is not None
                for raw_ln in proc.stdout:
                    self._append_log(raw_ln.rstrip("\r\n"))
                    if self._cancel_event.is_set():
                        proc.terminate()
                        break

                rc = proc.wait()
                with self._lock:
                    self._proc = None

                # Allow `modprobe -r helion_ec` to return non-zero if module wasn't loaded yet
                if rc != 0 and not (argv[:2] == ["modprobe", "-r"]):
                    final_rc = rc
                    self._append_log(f"[{time.strftime('%H:%M:%S')}] Step failed with exit code {rc}.")
                    with self._lock:
                        self._job_state["status"] = "error"
                        self._job_state["exit_code"] = rc
                    return

            with self._lock:
                self._job_state["status"] = "success"
                self._job_state["exit_code"] = final_rc
                self._job_state["progress_pct"] = 100.0
            self._append_log(
                f"[{time.strftime('%H:%M:%S')}] Completed '{label}' successfully."
                + (" Reboot required to activate kernel/GPU changes." if req_reboot else "")
            )
        except Exception as exc:
            self._append_log(f"[{time.strftime('%H:%M:%S')}] Job exception: {exc}")
            with self._lock:
                self._job_state["status"] = "error"
                self._job_state["exit_code"] = -1
        finally:
            with self._lock:
                self._proc = None
                self._job_state["running"] = False

    def cancel_job(self) -> Dict[str, Any]:
        self._cancel_event.set()
        with self._lock:
            proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        t = None
        with self._lock:
            t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=4.0)
        with self._lock:
            self._job_state["running"] = False
            if self._job_state["status"] == "running":
                self._job_state["status"] = "cancelled"
        return self.get_job_status()

    def close(self) -> None:
        if self.get_job_status().get("running"):
            self.cancel_job()
