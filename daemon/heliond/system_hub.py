"""All-in-One Mission Control Backend: Processes, PipeWire Audio, Display, NVMe SMART, Network, Battery ETA, Game Boost."""

from __future__ import annotations

import json
import os
import pwd
import re
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import psutil

from .sysfs_utils import HardwareAccessError, is_privileged, read_int, read_text, write_text

PROTECTED_PROCESS_NAMES = {"systemd", "init", "heliond", "dbus-daemon", "dbus-broker"}

VIRTUAL_NET_PREFIXES = (
    "lo",
    "docker",
    "virbr",
    "br-",
    "veth",
    "podman",
    "tailscale",
    "wg",
    "tun",
    "tap",
    "cni",
    "flannel",
)


def _is_virtual_net_iface(name: str) -> bool:
    if name == "lo":
        return True
    return any(name.startswith(p) for p in VIRTUAL_NET_PREFIXES if p != "lo")


def _discover_dgpu_dev_targets() -> set[str]:
    """Identify discrete GPU device nodes (/dev/nvidia0, /dev/dri/renderD129, etc.) without opening them."""
    targets: set[str] = {"/dev/nvidia0", "/dev/nvidiactl"}
    drm_root = Path("/sys/class/drm")
    if drm_root.is_dir():
        for card in sorted(drm_root.glob("card[0-9]*")):
            if "-" in card.name:
                continue
            uev_raw = read_text(card / "device/uevent", "") or ""
            if "PCI_ID=10DE:" in uev_raw.upper():
                drm_sub = card / "device/drm"
                if drm_sub.is_dir():
                    for node in drm_sub.iterdir():
                        if node.name.startswith("renderD"):
                            targets.add(f"/dev/dri/{node.name}")
    return targets


def scan_gpu_wake_processes() -> List[Dict[str, Any]]:
    """Pure-Python non-waking scan of /proc/<pid>/fd symlinks holding the discrete GPU open."""
    targets = _discover_dgpu_dev_targets()
    found: Dict[int, str] = {}
    my_pid = os.getpid()
    proc_root = Path("/proc")
    if not proc_root.is_dir():
        return []
    for pdir in proc_root.iterdir():
        if not pdir.name.isdigit():
            continue
        pid = int(pdir.name)
        if pid == my_pid:
            continue
        fd_dir = pdir / "fd"
        try:
            for fd_entry in fd_dir.iterdir():
                try:
                    tgt = os.readlink(fd_entry)
                    if tgt in targets:
                        try:
                            cmdline = (pdir / "cmdline").read_bytes().decode("utf-8", errors="ignore")
                            if "heliond.nvml_oc" in cmdline:
                                break
                        except OSError:
                            pass
                        comm = (read_text(pdir / "comm") or f"pid-{pid}").strip()
                        found[pid] = comm
                        break
                except OSError:
                    continue
        except OSError:
            continue
    return [{"pid": pid, "name": found[pid]} for pid in sorted(found.keys())]


def _find_desktop_session_context() -> Tuple[Optional[int], Dict[str, str]]:
    """Locate desktop user UID & XDG_RUNTIME_DIR/DBUS env so wpctl/pactl/gdctl work even when heliond runs as root."""
    env = dict(os.environ)

    # 1. Already in a user session with XDG_RUNTIME_DIR
    cur_xdg = env.get("XDG_RUNTIME_DIR")
    if cur_xdg and Path(cur_xdg).is_dir():
        return os.getuid(), env

    # 2. Look for active /run/user/<uid> containing pipewire-0 or bus socket
    candidates: List[int] = []
    sudo_uid = env.get("SUDO_UID")
    if sudo_uid and sudo_uid.isdigit():
        candidates.append(int(sudo_uid))
    run_user = Path("/run/user")
    if run_user.is_dir():
        for entry in sorted(run_user.iterdir()):
            if entry.name.isdigit():
                uid = int(entry.name)
                if uid >= 1000 and uid not in candidates:
                    candidates.append(uid)

    for uid in candidates:
        rdir = Path(f"/run/user/{uid}")
        if not rdir.is_dir():
            continue
        if (rdir / "pipewire-0").exists() or (rdir / "bus").exists() or (rdir / "pulse").is_dir():
            env["XDG_RUNTIME_DIR"] = str(rdir)
            bus = rdir / "bus"
            if bus.exists():
                env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={bus}"
            try:
                pw = pwd.getpwuid(uid)
                env["USER"] = pw.pw_name
                env["HOME"] = pw.pw_dir
            except KeyError:
                pass
            return uid, env

    return None, env


def _run_session_cmd(argv: List[str], timeout: float = 2.0) -> Tuple[int, str, str]:
    """Run a user-session desktop tool (wpctl/pactl/gdctl), dropping to desktop UID if running as root."""
    if not argv or not shutil.which(argv[0]):
        return -1, "", f"Command not found: {argv[0] if argv else ''}"
    uid, env = _find_desktop_session_context()
    cmd = list(argv)
    if is_privileged() and uid is not None and uid != 0:
        if shutil.which("runuser"):
            try:
                uname = pwd.getpwuid(uid).pw_name
                cmd = ["runuser", "-u", uname, "--", *argv]
            except KeyError:
                pass
    try:
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout, check=False)
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return -1, "", str(exc)


def _find_backlight_dir() -> Optional[Path]:
    primary = Path("/sys/class/backlight/intel_backlight")
    if primary.is_dir():
        return primary
    bl_root = Path("/sys/class/backlight")
    if bl_root.is_dir():
        for entry in sorted(bl_root.iterdir()):
            if (entry / "brightness").exists() and (entry / "max_brightness").exists():
                return entry
    return None


class SystemHub:
    """Fast, delta-cached All-in-One Mission Control backend (never wakes D3cold GPU)."""

    def __init__(
        self,
        p_cores: List[int],
        e_cores: List[int],
        *,
        apply_game_boost_cb: Callable[[bool, Dict[str, Any]], Dict[str, Any]],
    ) -> None:
        self._p_cores = set(p_cores)
        self._e_cores = set(e_cores)
        self._all_cores = sorted(self._p_cores | self._e_cores)
        self._apply_game_boost_cb = apply_game_boost_cb

        self._lock = threading.RLock()
        self._disk_prev: Dict[str, Tuple[int, int, float]] = {}
        self._disk_rates: Dict[str, Tuple[float, float]] = {}
        self._net_prev: Dict[str, Tuple[int, int, float]] = {}
        self._net_rates: Dict[str, Tuple[float, float]] = {}

        self._smart_cache: Dict[str, Dict[str, Any]] = {}
        self._smart_last_ts: float = 0.0

        self._game_boost: Dict[str, Any] = {
            "enabled": False,
            "previous_profile": None,
            "previous_epp": None,
            "previous_hwp_boost": None,
            "active_tweaks": [],
        }

        # Prime psutil process CPU counters once non-blockingly
        try:
            for p in psutil.process_iter(["pid"]):
                try:
                    p.cpu_percent(interval=None)
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
        except Exception:
            pass

    def _classify_affinity(self, aff: Optional[List[int]]) -> str:
        if not aff:
            return f"All {len(self._all_cores) or 24}"
        aset = set(aff)
        if self._p_cores and aset == self._p_cores:
            return "P-Cores"
        if self._e_cores and aset == self._e_cores:
            return "E-Cores"
        if len(aset) >= max(1, len(self._all_cores)):
            return f"All {len(self._all_cores) or 24}"
        return "Custom"

    def get_processes(self, limit: int = 30) -> List[Dict[str, Any]]:
        """Collect top processes sorted by CPU% desc then RAM MB desc."""
        rows: List[Tuple[float, float, psutil.Process, Dict[str, Any]]] = []
        for proc in psutil.process_iter(["pid", "name", "username", "memory_info", "nice", "status"]):
            try:
                info = proc.info
                cpu_pct = float(proc.cpu_percent(interval=None) or 0.0)
                mem_info = info.get("memory_info")
                mem_mb = round((mem_info.rss / (1024.0 * 1024.0)), 1) if mem_info else 0.0
                rows.append((cpu_pct, mem_mb, proc, info))
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue

        rows.sort(key=lambda r: (r[0], r[1]), reverse=True)
        out: List[Dict[str, Any]] = []
        for cpu_pct, mem_mb, proc, info in rows[:limit]:
            try:
                aff = proc.cpu_affinity()
            except (psutil.NoSuchProcess, psutil.AccessDenied, AttributeError):
                aff = None
            out.append(
                {
                    "pid": int(info["pid"]),
                    "name": str(info.get("name") or "?"),
                    "user": str(info.get("username") or "?"),
                    "cpu_pct": round(cpu_pct, 1),
                    "mem_mb": mem_mb,
                    "nice": int(info.get("nice") or 0),
                    "affinity_label": self._classify_affinity(aff),
                    "status": str(info.get("status") or "unknown"),
                }
            )
        return out

    def process_action(self, pid: int, op: str) -> Dict[str, Any]:
        """Execute safe process control (term/kill/nice/P-Core or E-Core affinity pinning)."""
        target_pid = int(pid)
        action = str(op).strip().lower()
        allowed = ("term", "kill", "nice_high", "nice_normal", "pin_pcores", "pin_ecores", "pin_all")
        if action not in allowed:
            raise HardwareAccessError(f"Unsupported process_action '{action}'. Allowed: {', '.join(allowed)}", code="invalid_param")

        if target_pid <= 1 or target_pid == os.getpid():
            raise HardwareAccessError(f"Refusing to modify protected PID {target_pid}.", code="safety_blocked")

        try:
            proc = psutil.Process(target_pid)
            pname = proc.name()
        except psutil.NoSuchProcess as exc:
            raise HardwareAccessError(f"Process PID {target_pid} no longer exists.", code="not_found") from exc
        except psutil.AccessDenied as exc:
            raise HardwareAccessError(f"Access denied inspecting PID {target_pid}.", code="permission_denied") from exc

        if pname.lower() in PROTECTED_PROCESS_NAMES and action in ("term", "kill"):
            raise HardwareAccessError(f"Refusing to terminate protected system daemon '{pname}' (PID {target_pid}).", code="safety_blocked")

        try:
            if action == "term":
                proc.send_signal(signal.SIGTERM)
                return {"pid": target_pid, "name": pname, "op": action, "message": f"Sent SIGTERM to {pname} ({target_pid})"}
            if action == "kill":
                proc.send_signal(signal.SIGKILL)
                return {"pid": target_pid, "name": pname, "op": action, "message": f"Sent SIGKILL to {pname} ({target_pid})"}
            if action == "nice_high":
                proc.nice(-5)
                return {"pid": target_pid, "name": pname, "op": action, "nice": proc.nice()}
            if action == "nice_normal":
                proc.nice(0)
                return {"pid": target_pid, "name": pname, "op": action, "nice": proc.nice()}
            if action == "pin_pcores":
                cpus = sorted(self._p_cores) or [0]
                proc.cpu_affinity(cpus)
                return {"pid": target_pid, "name": pname, "op": action, "affinity_label": "P-Cores", "cpus": cpus}
            if action == "pin_ecores":
                cpus = sorted(self._e_cores) or self._all_cores
                proc.cpu_affinity(cpus)
                return {"pid": target_pid, "name": pname, "op": action, "affinity_label": "E-Cores", "cpus": cpus}
            if action == "pin_all":
                proc.cpu_affinity(self._all_cores)
                return {"pid": target_pid, "name": pname, "op": action, "affinity_label": f"All {len(self._all_cores)}", "cpus": self._all_cores}
        except psutil.AccessDenied as exc:
            raise HardwareAccessError(
                f"Permission denied running '{action}' on {pname} (PID {target_pid}).",
                code="permission_denied",
                hint="Requires process ownership or privileged heliond service.",
            ) from exc
        except psutil.NoSuchProcess as exc:
            raise HardwareAccessError(f"Process PID {target_pid} exited.", code="not_found") from exc

        return {"pid": target_pid, "op": action}

    def get_audio_status(self) -> Dict[str, Any]:
        """Read live PipeWire audio volume, mute, mic mute, and output sinks via wpctl/pactl."""
        available = False
        volume_pct = 50
        muted = False
        mic_muted = False
        default_sink = None
        sinks: List[Dict[str, Any]] = []

        rc, out, _ = _run_session_cmd(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"], timeout=1.5)
        if rc == 0 and out:
            available = True
            m = re.search(r"Volume:\s*([0-9.]+)", out)
            if m:
                volume_pct = int(round(float(m.group(1)) * 100.0))
            muted = "[MUTED]" in out.upper()

        rc_m, out_m, _ = _run_session_cmd(["wpctl", "get-volume", "@DEFAULT_AUDIO_SOURCE@"], timeout=1.5)
        if rc_m == 0 and out_m:
            mic_muted = "[MUTED]" in out_m.upper()

        rc_ds, out_ds, _ = _run_session_cmd(["pactl", "get-default-sink"], timeout=1.5)
        if rc_ds == 0 and out_ds:
            default_sink = out_ds.splitlines()[0].strip()

        rc_s, out_s, _ = _run_session_cmd(["pactl", "list", "short", "sinks"], timeout=1.5)
        if rc_s == 0 and out_s:
            available = True
            for ln in out_s.splitlines():
                parts = ln.split("\t")
                if len(parts) >= 2:
                    sname = parts[1].strip()
                    sinks.append(
                        {
                            "id": parts[0].strip(),
                            "name": sname,
                            "description": sname.replace("alsa_output.", "").replace("_", " "),
                            "active": sname == default_sink,
                        }
                    )

        return {
            "available": available,
            "volume_pct": volume_pct,
            "muted": muted,
            "mic_muted": mic_muted,
            "default_sink": default_sink,
            "sinks": sinks,
        }

    def set_audio(
        self,
        *,
        volume_pct: Optional[int] = None,
        muted: Optional[bool] = None,
        mic_muted: Optional[bool] = None,
        sink_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        applied: Dict[str, Any] = {}
        errors: List[str] = []

        if volume_pct is not None:
            pct = max(0, min(150, int(round(float(volume_pct)))))
            rc, _o, err = _run_session_cmd(["wpctl", "set-volume", "-l", "1.5", "@DEFAULT_AUDIO_SINK@", f"{pct}%"])
            if rc == 0:
                applied["volume_pct"] = pct
            else:
                errors.append(f"wpctl volume: {err or 'session unavailable'}")

        if muted is not None:
            rc, _o, err = _run_session_cmd(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "1" if muted else "0"])
            if rc == 0:
                applied["muted"] = bool(muted)
            else:
                errors.append(f"wpctl mute: {err or 'session unavailable'}")

        if mic_muted is not None:
            rc, _o, err = _run_session_cmd(["wpctl", "set-mute", "@DEFAULT_AUDIO_SOURCE@", "1" if mic_muted else "0"])
            if rc == 0:
                applied["mic_muted"] = bool(mic_muted)
            else:
                errors.append(f"wpctl mic mute: {err or 'session unavailable'}")

        if sink_name:
            rc, _o, err = _run_session_cmd(["pactl", "set-default-sink", str(sink_name).strip()])
            if rc == 0:
                applied["sink_name"] = str(sink_name).strip()
            else:
                errors.append(f"pactl sink: {err or 'session unavailable'}")

        if errors and not applied:
            raise HardwareAccessError(
                "; ".join(errors),
                code="session_unavailable",
                hint="PipeWire lives in the desktop user session; UI will execute wpctl/pactl in user context.",
            )
        return {"applied": applied, "warnings": errors, "audio": self.get_audio_status()}

    def get_display_status(self) -> Dict[str, Any]:
        """Read hardware screen brightness from /sys/class/backlight and displays/Hz from gdctl show."""
        bl_dir = _find_backlight_dir()
        brightness_pct: Optional[int] = None
        bl_avail = False
        bl_path = str(bl_dir) if bl_dir else None
        if bl_dir is not None:
            cur = read_int(bl_dir / "brightness")
            mx = read_int(bl_dir / "max_brightness")
            if cur is not None and mx and mx > 0:
                brightness_pct = max(0, min(100, int(round((cur / float(mx)) * 100.0))))
                bl_avail = True

        displays: List[Dict[str, Any]] = []
        rc, out, _ = _run_session_cmd(["gdctl", "show", "-m"], timeout=1.5)
        if rc != 0 or not out:
            rc, out, _ = _run_session_cmd(["gdctl", "show"], timeout=1.5)
        if rc == 0 and out:
            cur_disp: Optional[Dict[str, Any]] = None
            for raw in out.splitlines():
                line = raw.strip()
                m_mon = re.search(r"Monitor\s+([A-Za-z0-9\-]+)\s*(?:\(([^)]+)\))?", line)
                if m_mon:
                    cur_disp = {
                        "connector": m_mon.group(1),
                        "name": (m_mon.group(2) or m_mon.group(1)).strip(),
                        "current_hz": None,
                        "available_hz": [],
                        "current_mode": None,
                    }
                    displays.append(cur_disp)
                    continue
                if cur_disp is not None:
                    m_mode = re.search(r"(\d+x\d+@(\d+(?:\.\d+)?))", line)
                    if m_mode:
                        mode_id = m_mode.group(1)
                        hz = int(round(float(m_mode.group(2))))
                        if hz not in cur_disp["available_hz"]:
                            cur_disp["available_hz"].append(hz)
                        if "current" in line.lower() or cur_disp["current_hz"] is None:
                            cur_disp["current_hz"] = hz
                            cur_disp["current_mode"] = mode_id
            for d in displays:
                d["available_hz"].sort(reverse=True)

        return {
            "backlight_available": bl_avail,
            "backlight_path": bl_path,
            "brightness_pct": brightness_pct if brightness_pct is not None else 50,
            "displays": displays,
        }

    def set_display(
        self,
        *,
        brightness_pct: Optional[int] = None,
        connector: Optional[str] = None,
        refresh_hz: Optional[int] = None,
    ) -> Dict[str, Any]:
        applied: Dict[str, Any] = {}

        if brightness_pct is not None:
            bl_dir = _find_backlight_dir()
            if bl_dir is None:
                raise HardwareAccessError("No /sys/class/backlight interface found", code="not_available")
            mx = read_int(bl_dir / "max_brightness")
            if not mx or mx <= 0:
                raise HardwareAccessError("Invalid backlight max_brightness", code="io_error")
            pct = max(1, min(100, int(round(float(brightness_pct)))))
            raw_val = max(1, min(mx, int(round((pct / 100.0) * mx))))
            write_text(
                bl_dir / "brightness",
                str(raw_val),
                hint="Run via privileged heliond service to adjust backlight sysfs directly.",
            )
            applied["brightness_pct"] = pct

        if connector and refresh_hz is not None:
            conn = str(connector).strip()
            hz = int(refresh_hz)
            # Find matching mode via gdctl show
            st = self.get_display_status()
            target_mode = None
            for d in st["displays"]:
                if d["connector"] == conn and d.get("current_mode"):
                    res = d["current_mode"].split("@")[0]
                    target_mode = f"{res}@{hz}"
                    break
            if target_mode:
                rc, _o, err = _run_session_cmd(["gdctl", "set", "-L", "-M", conn, "-m", target_mode], timeout=3.0)
                if rc != 0:
                    raise HardwareAccessError(f"gdctl failed: {err or 'desktop session required'}", code="session_unavailable")
                applied["connector"] = conn
                applied["refresh_hz"] = hz
                applied["mode"] = target_mode
            else:
                raise HardwareAccessError(
                    f"Display connector '{conn}' not found in gdctl session.",
                    code="session_unavailable",
                )

        return {"applied": applied, "display": self.get_display_status()}

    def _read_nvme_hwmon_temps(self) -> Dict[str, float]:
        temps: Dict[str, float] = {}
        hw_root = Path("/sys/class/hwmon")
        if not hw_root.is_dir():
            return temps
        for hdir in hw_root.iterdir():
            if read_text(hdir / "name") != "nvme":
                continue
            t_mc = read_int(hdir / "temp1_input")
            if t_mc is None:
                continue
            try:
                dev_name = os.path.basename(os.path.realpath(hdir / "device"))
            except OSError:
                continue
            temps[dev_name] = round(t_mc / 1000.0, 1)
        return temps

    def _refresh_smart_cache(self, nvme_devs: List[str]) -> None:
        now = time.monotonic()
        if self._smart_cache and (now - self._smart_last_ts) < 60.0:
            return
        self._smart_last_ts = now
        nvme_bin = shutil.which("nvme")
        smart_bin = shutil.which("smartctl")

        for dev in nvme_devs:
            dev_path = f"/dev/{dev}"
            entry: Dict[str, Any] = {
                "smart_available": False,
                "health_pct": None,
                "wear_pct": None,
                "power_on_hours": None,
                "data_written_tb": None,
                "smart_temp_c": None,
            }
            if nvme_bin and os.path.exists(dev_path):
                try:
                    proc = subprocess.run(
                        [nvme_bin, "smart-log", dev_path, "-o", "json"],
                        capture_output=True,
                        text=True,
                        timeout=2.0,
                        check=False,
                    )
                    if proc.returncode == 0 and proc.stdout.strip():
                        data = json.loads(proc.stdout)
                        wear = int(data.get("percent_used", 0))
                        duw = int(data.get("data_units_written", 0))
                        poh = int(data.get("power_on_hours", 0))
                        temp_k = data.get("temperature")
                        entry.update(
                            {
                                "smart_available": True,
                                "wear_pct": wear,
                                "health_pct": max(0, min(100, 100 - wear)),
                                "power_on_hours": poh,
                                "data_written_tb": round((duw * 512_000.0) / 1e12, 2),
                                "smart_temp_c": round(float(temp_k) - 273.15, 1) if (temp_k and temp_k > 200) else None,
                            }
                        )
                except Exception:
                    pass

            if not entry["smart_available"] and smart_bin and os.path.exists(dev_path):
                try:
                    proc = subprocess.run(
                        [smart_bin, "-j", "-A", dev_path],
                        capture_output=True,
                        text=True,
                        timeout=2.0,
                        check=False,
                    )
                    if proc.stdout.strip():
                        data = json.loads(proc.stdout)
                        log = data.get("nvme_smart_health_information_log")
                        if isinstance(log, dict):
                            wear = int(log.get("percentage_used", 0))
                            duw = int(log.get("data_units_written", 0))
                            poh = int(log.get("power_on_hours", 0))
                            t_c = log.get("temperature")
                            entry.update(
                                {
                                    "smart_available": True,
                                    "wear_pct": wear,
                                    "health_pct": max(0, min(100, 100 - wear)),
                                    "power_on_hours": poh,
                                    "data_written_tb": round((duw * 512_000.0) / 1e12, 2),
                                    "smart_temp_c": float(t_c) if t_c is not None else None,
                                }
                            )
                except Exception:
                    pass

            self._smart_cache[dev] = entry

    def get_storage_status(self) -> List[Dict[str, Any]]:
        """Read live NVMe read/write MB/s from /proc/diskstats deltas + 60s cached SMART health."""
        now = time.monotonic()
        nvme_root = Path("/sys/class/nvme")
        nvme_devs = sorted(p.name for p in nvme_root.glob("nvme[0-9]*")) if nvme_root.is_dir() else []
        self._refresh_smart_cache(nvme_devs)
        hw_temps = self._read_nvme_hwmon_temps()

        # Parse /proc/diskstats for nvmeXn1
        raw_ds = read_text("/proc/diskstats", "") or ""
        with self._lock:
            for ln in raw_ds.splitlines():
                parts = ln.split()
                if len(parts) < 10:
                    continue
                bdev = parts[2]
                m = re.fullmatch(r"(nvme\d+)n1", bdev)
                if not m:
                    continue
                ctrl = m.group(1)
                r_sec = int(parts[5])
                w_sec = int(parts[9])
                prev = self._disk_prev.get(ctrl)
                if prev is not None:
                    dt = now - prev[2]
                    if dt >= 0.1:
                        r_mbs = max(0.0, ((r_sec - prev[0]) * 512.0 / (1024.0 * 1024.0)) / dt)
                        w_mbs = max(0.0, ((w_sec - prev[1]) * 512.0 / (1024.0 * 1024.0)) / dt)
                        self._disk_rates[ctrl] = (round(r_mbs, 2), round(w_mbs, 2))
                        self._disk_prev[ctrl] = (r_sec, w_sec, now)
                else:
                    self._disk_prev[ctrl] = (r_sec, w_sec, now)
                    self._disk_rates[ctrl] = (0.0, 0.0)

        results: List[Dict[str, Any]] = []
        for dev in nvme_devs:
            model = (read_text(nvme_root / dev / "model") or dev).strip()
            smart = self._smart_cache.get(dev, {})
            r_mbs, w_mbs = self._disk_rates.get(dev, (0.0, 0.0))
            temp_c = hw_temps.get(dev)
            if temp_c is None:
                temp_c = smart.get("smart_temp_c")
            results.append(
                {
                    "device": f"/dev/{dev}",
                    "name": dev.upper(),
                    "model": model,
                    "temp_c": temp_c,
                    "health_pct": smart.get("health_pct"),
                    "wear_pct": smart.get("wear_pct"),
                    "power_on_hours": smart.get("power_on_hours"),
                    "data_written_tb": smart.get("data_written_tb"),
                    "read_mb_s": r_mbs,
                    "write_mb_s": w_mbs,
                    "smart_available": bool(smart.get("smart_available", False)),
                }
            )
        return results

    def get_network_status(self) -> Dict[str, Any]:
        """Read live active physical NIC RX/TX KB/s & MB/s excluding loopback & virtual interfaces."""
        now = time.monotonic()
        ifaces: Dict[str, Tuple[int, int, str]] = {}

        # Primary: /sys/class/net/*/statistics (visible even in network namespaces!)
        net_sys = Path("/sys/class/net")
        if net_sys.is_dir():
            for ndir in sorted(net_sys.iterdir()):
                name = ndir.name
                rx_b = read_int(ndir / "statistics/rx_bytes")
                tx_b = read_int(ndir / "statistics/tx_bytes")
                state = (read_text(ndir / "operstate", "unknown") or "unknown").lower()
                if rx_b is not None and tx_b is not None:
                    ifaces[name] = (rx_b, tx_b, state)

        # Merge /proc/net/dev in case any interface wasn't in sysfs
        raw = read_text("/proc/net/dev", "") or ""
        for ln in raw.splitlines()[2:]:
            if ":" not in ln:
                continue
            name, rest = ln.split(":", 1)
            iface = name.strip()
            cols = rest.split()
            if len(cols) >= 9 and iface not in ifaces:
                state = (read_text(f"/sys/class/net/{iface}/operstate", "unknown") or "unknown").lower()
                ifaces[iface] = (int(cols[0]), int(cols[8]), state)

        # Filter out loopback & virtual interfaces (docker*, virbr*, br-*, veth*, podman*, tailscale*, wg*, tun*)
        physical = {k: v for k, v in ifaces.items() if not _is_virtual_net_iface(k)}
        up_phys = {k: v for k, v in physical.items() if v[2] == "up"}

        if up_phys:
            chosen = max(up_phys.keys(), key=lambda k: up_phys[k][0] + up_phys[k][1])
        elif physical:
            chosen = max(physical.keys(), key=lambda k: physical[k][0] + physical[k][1])
        elif "lo" in ifaces:
            chosen = "lo"
        else:
            chosen = "none"

        rx_b, tx_b, chosen_state = ifaces.get(chosen, (0, 0, "down"))
        with self._lock:
            prev = self._net_prev.get(chosen)
            if prev is not None:
                dt = now - prev[2]
                if dt >= 0.1:
                    rx_mbs = max(0.0, ((rx_b - prev[0]) / (1024.0 * 1024.0)) / dt)
                    tx_mbs = max(0.0, ((tx_b - prev[1]) / (1024.0 * 1024.0)) / dt)
                    self._net_rates[chosen] = (round(rx_mbs, 3), round(tx_mbs, 3))
                    self._net_prev[chosen] = (rx_b, tx_b, now)
            else:
                self._net_prev[chosen] = (rx_b, tx_b, now)
                self._net_rates[chosen] = (0.0, 0.0)
            rx_rate, tx_rate = self._net_rates.get(chosen, (0.0, 0.0))

        kind = "loopback" if chosen in ("lo", "none") else (
            "wifi" if Path(f"/sys/class/net/{chosen}/wireless").exists() or chosen.startswith("wl") else "ethernet"
        )
        return {
            "interface": chosen,
            "kind": kind,
            "link_state": chosen_state,
            "rx_kb_s": round(rx_rate * 1024.0, 1),
            "tx_kb_s": round(tx_rate * 1024.0, 1),
            "rx_mb_s": rx_rate,
            "tx_mb_s": tx_rate,
            "rx_total_mb": round(rx_b / (1024.0 * 1024.0), 1),
            "tx_total_mb": round(tx_b / (1024.0 * 1024.0), 1),
        }

    def get_battery_eta(self, *, psys_w: Optional[float] = None) -> Dict[str, Any]:
        """Compute live signed battery power (+W charging / -W discharging), state label, psys_w, and ETA."""
        bat = Path("/sys/class/power_supply/BAT1")
        if not bat.is_dir():
            # Fallback to first Battery in /sys/class/power_supply
            ps_root = Path("/sys/class/power_supply")
            if ps_root.is_dir():
                for d in sorted(ps_root.iterdir()):
                    if (read_text(d / "type", "") or "").lower() == "battery":
                        bat = d
                        break
        if not bat.is_dir():
            return {
                "status": "Unknown",
                "state_label": "Unknown",
                "percent": 0,
                "minutes_remaining": None,
                "formatted": "No Battery",
                "power_w": 0.0,
                "battery_power_w": 0.0,
                "signed_power_w": 0.0,
                "psys_w": psys_w,
            }

        status = (read_text(bat / "status", "Unknown") or "Unknown").strip()
        low_st = status.lower()
        pct = read_int(bat / "capacity", 0) or 0
        c_now = read_int(bat / "charge_now")
        c_full = read_int(bat / "charge_full")
        i_now = read_int(bat / "current_now")
        v_now = read_int(bat / "voltage_now")
        p_now = read_int(bat / "power_now")

        mag_w = 0.0
        if p_now is not None:
            mag_w = round(abs(p_now) / 1_000_000.0, 2)
        elif i_now is not None and v_now is not None:
            mag_w = round((abs(i_now) * v_now) / 1e12, 2)

        if low_st == "charging":
            signed_w = mag_w
            state_label = "Charging"
        elif low_st == "discharging":
            signed_w = -mag_w if mag_w > 0 else 0.0
            state_label = "Discharging"
        elif low_st == "full":
            signed_w = 0.0
            state_label = "Full"
        else:
            signed_w = 0.0
            state_label = "AC Bypass"

        mins: Optional[int] = None
        if low_st == "discharging" and c_now and i_now and abs(i_now) > 10_000:
            mins = max(1, int(round((c_now / float(abs(i_now))) * 60.0)))
        elif low_st == "charging" and c_now is not None and c_full and i_now and abs(i_now) > 10_000:
            rem = max(0, c_full - c_now)
            mins = max(1, int(round((rem / float(abs(i_now))) * 60.0)))

        if mins is not None:
            h, m = divmod(mins, 60)
            dur_s = f"{h}h {m:02d}m" if h else f"{m}m"
            formatted = f"{dur_s} remaining" if low_st == "discharging" else f"{dur_s} to full"
        elif low_st == "full":
            formatted = "Fully Charged"
        elif low_st == "not charging":
            formatted = f"AC Bypass ({pct}% Held)"
        else:
            formatted = status

        return {
            "status": status,
            "state_label": state_label,
            "percent": pct,
            "minutes_remaining": mins,
            "formatted": formatted,
            "power_w": mag_w,
            "battery_power_w": mag_w,
            "signed_power_w": signed_w,
            "psys_w": psys_w,
        }

    def set_game_boost(self, enabled: bool) -> Dict[str, Any]:
        with self._lock:
            state_copy = dict(self._game_boost)
        res = self._apply_game_boost_cb(bool(enabled), state_copy)
        with self._lock:
            self._game_boost = dict(res.get("game_boost", state_copy))
        return res

    def get_game_boost_status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "enabled": bool(self._game_boost["enabled"]),
                "previous_profile": self._game_boost["previous_profile"],
                "active_tweaks": list(self._game_boost["active_tweaks"]),
            }

    def get_snapshot(self, *, psys_w: Optional[float] = None) -> Dict[str, Any]:
        """Assemble full `get_system_hub` Mission Control snapshot."""
        return {
            "timestamp": round(time.time(), 2),
            "processes": self.get_processes(limit=30),
            "audio": self.get_audio_status(),
            "display": self.get_display_status(),
            "storage": self.get_storage_status(),
            "network": self.get_network_status(),
            "battery_eta": self.get_battery_eta(psys_w=psys_w),
            "game_boost": self.get_game_boost_status(),
            "gpu_wake_processes": scan_gpu_wake_processes(),
        }
