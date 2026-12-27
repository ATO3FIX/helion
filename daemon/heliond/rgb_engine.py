"""Dual-backend RGB Lighting Engine: Native ENEK5130 (0CF2:5130) I2C-HID (primary) + WMI fallback + Reactive Loop."""

from __future__ import annotations

import fcntl
import os
import re
import struct
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .driver_bridge import DriverBridge
from .sysfs_utils import HardwareAccessError, parse_uevent

# Known Predator PHN16-73 I2C-HID controllers
KNOWN_HID_DEVICES: Dict[Tuple[str, str], str] = {
    ("0CF2", "5130"): "ENEK5130",
    ("1025", "174B"): "Acer I2C-HID Controller",
}

# Verified live ENEK5130 (0CF2:5130) target IDs on Predator PHN16-73
ENEK5130_TARGET_NAMES: Dict[int, str] = {
    0x21: "4-Zone Keyboard",
    0x65: "Lid Crest",
    0x83: "Chassis LED",
}

# Verified live ENEK5130 mode codes matching 0x7FB (keyboard) and 0x3B (lid/chassis) bitmasks
# Bit (code - 1) is set in modes_mask when supported.
ENEK5130_MODES: Dict[str, int] = {
    "off": 0x01,
    "static": 0x02,
    "breathing": 0x04,
    "neon": 0x05,
    "wave": 0x07,
    "shifting": 0x08,
    "zoom": 0x09,
    "meteor": 0x0A,
    "twinkle": 0x0B,
}

# Legacy Acer WMI Gaming v4 fallback mode codes (for laptops without ENEK5130)
WMI_RGB_MODES: Dict[str, int] = {
    "off": 0,
    "static": 0,
    "breathing": 1,
    "neon": 2,
    "wave": 3,
    "shifting": 4,
    "zoom": 5,
    "meteor": 3,
    "twinkle": 4,
}

VALID_RGB_MODES = (
    "off",
    "static",
    "breathing",
    "neon",
    "wave",
    "shifting",
    "zoom",
    "meteor",
    "twinkle",
    "thermal",
    "load",
)
VALID_REACTIVE_SOURCES = ("none", "cpu_temp", "gpu_temp", "cpu_load")

# Linux HIDRAW ioctl constants: _IOWR('H', 0x06/0x07, len)
_IOC_NRBITS = 8
_IOC_TYPEBITS = 8
_IOC_SIZEBITS = 14
_IOC_NRSHIFT = 0
_IOC_TYPESHIFT = _IOC_NRSHIFT + _IOC_NRBITS
_IOC_SIZESHIFT = _IOC_TYPESHIFT + _IOC_TYPEBITS
_IOC_DIRSHIFT = _IOC_SIZESHIFT + _IOC_SIZEBITS
_IOC_WRITE = 1
_IOC_READ = 2


def _hidiocsfeature(length: int) -> int:
    return (
        ((_IOC_WRITE | _IOC_READ) << _IOC_DIRSHIFT)
        | (ord("H") << _IOC_TYPESHIFT)
        | (0x06 << _IOC_NRSHIFT)
        | (length << _IOC_SIZESHIFT)
    )


def _hidiocgfeature(length: int) -> int:
    return (
        ((_IOC_WRITE | _IOC_READ) << _IOC_DIRSHIFT)
        | (ord("H") << _IOC_TYPESHIFT)
        | (0x07 << _IOC_NRSHIFT)
        | (length << _IOC_SIZESHIFT)
    )


def hex_to_rgb(color: str) -> Tuple[int, int, int]:
    """Parse '#RRGGBB' or 'RRGGBB' into (r, g, b)."""
    c = color.strip().lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    if not re.fullmatch(r"[0-9a-fA-F]{6}", c):
        raise HardwareAccessError(f"Invalid hex color '{color}': expected '#RRGGBB'", code="invalid_color")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def rgb_to_hex(r: int, g: int, b: int) -> str:
    return f"#{max(0, min(255, int(r))):02X}{max(0, min(255, int(g))):02X}{max(0, min(255, int(b))):02X}"


def _lerp_color(c1: Tuple[int, int, int], c2: Tuple[int, int, int], t: float) -> Tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    return (
        int(round(c1[0] + (c2[0] - c1[0]) * t)),
        int(round(c1[1] + (c2[1] - c1[1]) * t)),
        int(round(c1[2] + (c2[2] - c1[2]) * t)),
    )


def thermal_color_for_temp(temp_c: float) -> Tuple[int, int, int]:
    """Map 35°C -> 90°C smoothly: Cryo-Cyan (#00E5FF) -> Solar-Amber (#FFB000) -> Crimson (#FF2A2A)."""
    cryo = (0x00, 0xE5, 0xFF)
    amber = (0xFF, 0xB0, 0x00)
    crimson = (0xFF, 0x2A, 0x2A)
    norm = max(0.0, min(1.0, (temp_c - 35.0) / 55.0))
    if norm <= 0.55:
        return _lerp_color(cryo, amber, norm / 0.55)
    return _lerp_color(amber, crimson, (norm - 0.55) / 0.45)


def load_color_for_percent(load_pct: float, phase: float = 0.0) -> Tuple[int, int, int]:
    """Map CPU load 0%..100% to dynamic hue/luminance: Deep Cyan -> Electric Violet -> Solar Orange -> Hot Red."""
    norm = max(0.0, min(1.0, load_pct / 100.0))
    pulse = 0.92 + 0.08 * (0.5 + 0.5 * (1.0 if int(phase * 2) % 2 == 0 else -1.0) * 0.5)
    low = (0x00, 0x9E, 0xD8)
    mid = (0x7B, 0x3F, 0xF2)
    high = (0xFF, 0x5A, 0x1F)
    peak = (0xFF, 0x1E, 0x38)
    if norm < 0.35:
        base = _lerp_color(low, mid, norm / 0.35)
    elif norm < 0.75:
        base = _lerp_color(mid, high, (norm - 0.35) / 0.40)
    else:
        base = _lerp_color(high, peak, (norm - 0.75) / 0.25)
    return (
        min(255, int(base[0] * pulse)),
        min(255, int(base[1] * pulse)),
        min(255, int(base[2] * pulse)),
    )


class RgbEngine:
    """Dual-backend RGB controller: Native ENEK5130 I2C-HID (primary on PHN16-73) + WMI fallback."""

    def __init__(
        self,
        driver: DriverBridge,
        metrics_cb: Optional[Callable[[], Dict[str, Any]]] = None,
        prefer_hid: Optional[bool] = None,
    ) -> None:
        self._driver = driver
        self._metrics_cb = metrics_cb
        self._prefer_hid = isinstance(driver, DriverBridge) if prefer_hid is None else bool(prefer_hid)
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self._state: Dict[str, Any] = {
            "mode": "wave",
            "brightness": 80,
            "speed": 5,
            "direction": "right",
            "zones": ["#FF5A1F", "#FFB000", "#00E5FF", "#FF5A1F"],
            "reactive_source": "none",
        }
        self._live_zones: List[str] = list(self._state["zones"])
        self._ene_targets: Optional[List[Dict[str, Any]]] = None
        self._last_hw_backend: str = "none"
        self._last_hw_error: Optional[str] = None

        # Discover ENEK5130 targets lazily (or immediately if writable) without changing LEDs
        if self._prefer_hid:
            ene_path = self._find_writable_ene_hid()
            if ene_path:
                self._discover_ene_targets(ene_path)
                self._last_hw_backend = "enek5130_hid"

    def set_metrics_callback(self, cb: Callable[[], Dict[str, Any]]) -> None:
        self._metrics_cb = cb

    def scan_hid_devices(self, include_all: bool = False) -> List[Dict[str, Any]]:
        """Scan /sys/class/hidraw/* for ENE 0CF2:5130 & Acer 1025:174B controllers."""
        devices: List[Dict[str, Any]] = []
        hid_root = Path("/sys/class/hidraw")
        if not hid_root.is_dir():
            return devices

        for hdir in sorted(hid_root.iterdir(), key=lambda p: p.name):
            uev = parse_uevent(hdir / "device/uevent")
            hid_id = uev.get("HID_ID", "")
            vid, pid = "", ""
            parts = hid_id.split(":")
            if len(parts) == 3:
                vid = parts[1][-4:].upper()
                pid = parts[2][-4:].upper()
            is_known = (vid, pid) in KNOWN_HID_DEVICES
            if not include_all and not is_known:
                continue

            dev_path = f"/dev/{hdir.name}"
            accessible = os.path.exists(dev_path) and os.access(dev_path, os.R_OK | os.W_OK)
            raw_name = uev.get("HID_NAME", "")
            friendly = KNOWN_HID_DEVICES.get((vid, pid), raw_name or hdir.name)
            devices.append(
                {
                    "path": dev_path,
                    "name": friendly,
                    "raw_name": raw_name,
                    "vid": vid,
                    "pid": pid,
                    "driver": uev.get("DRIVER", "unknown"),
                    "phys": uev.get("HID_PHYS", ""),
                    "accessible": accessible,
                    "is_predator_rgb": (vid, pid) == ("0CF2", "5130"),
                }
            )
        return devices

    def _find_writable_ene_hid(self) -> Optional[str]:
        for dev in self.scan_hid_devices(include_all=False):
            if dev["vid"] == "0CF2" and dev["pid"] == "5130" and dev["accessible"]:
                return str(dev["path"])
        return None

    def _discover_ene_targets(self, dev_path: str, force: bool = False) -> List[Dict[str, Any]]:
        """Query live ENEK5130 lighting targets via 0xA1 (Get Targets) + 0xA2/0xA3 (Target Info)."""
        if self._ene_targets is not None and not force:
            return self._ene_targets

        discovered: List[Dict[str, Any]] = []
        fd = -1
        try:
            fd = os.open(dev_path, os.O_RDWR | os.O_NONBLOCK)
            # 0xA1: 5-byte Get Feature -> [0xA1, count, target1, target2, target3]
            buf_a1 = bytearray([0xA1, 0, 0, 0, 0])
            fcntl.ioctl(fd, _hidiocgfeature(5), buf_a1)
            cnt = min(3, int(buf_a1[1]))
            raw_ids = [int(b) for b in buf_a1[2 : 2 + cnt] if b != 0]

            for tid in raw_ids:
                # 0xA2: 2-byte Set Feature -> select target before 0xA3
                sel = bytearray([0xA2, tid & 0xFF])
                fcntl.ioctl(fd, _hidiocsfeature(2), sel)

                # 0xA3: 9-byte Get Feature -> [0xA3, target_id, flag, ver, zone_count, mode_bitmap_u32le]
                info = bytearray([0xA3] + [0] * 8)
                fcntl.ioctl(fd, _hidiocgfeature(9), info)
                rtid, flag, ver, zone_cnt, modes_mask = struct.unpack("<BBBBI", info[1:9])
                target_id = rtid or tid
                discovered.append(
                    {
                        "id_int": target_id,
                        "id": f"0x{target_id:02x}",
                        "name": ENEK5130_TARGET_NAMES.get(target_id, f"Target 0x{target_id:02X}"),
                        "zones": int(zone_cnt) or 1,
                        "modes_mask_int": int(modes_mask),
                        "modes_mask": f"0x{modes_mask:x}",
                        "version": int(ver),
                        "flag": int(flag),
                    }
                )
        except OSError:
            # Fallback to verified PHN16-73 defaults if transient IO error occurs
            discovered = [
                {"id_int": 0x21, "id": "0x21", "name": "4-Zone Keyboard", "zones": 4, "modes_mask_int": 0x7FB, "modes_mask": "0x7fb"},
                {"id_int": 0x65, "id": "0x65", "name": "Lid Crest", "zones": 1, "modes_mask_int": 0x3B, "modes_mask": "0x3b"},
                {"id_int": 0x83, "id": "0x83", "name": "Chassis LED", "zones": 1, "modes_mask_int": 0x3B, "modes_mask": "0x3b"},
            ]
        finally:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass

        # Put 4-Zone Keyboard (0x21) first, then Lid Crest (0x65), then Chassis LED (0x83)
        order = {0x21: 0, 0x65: 1, 0x83: 2}
        discovered.sort(key=lambda t: (order.get(t["id_int"], 99), t["id_int"]))
        self._ene_targets = discovered
        return discovered

    @staticmethod
    def _pack_ene_a4(
        target_id: int,
        mode_code: int,
        brightness: int,
        speed: int,
        direction_byte: int,
        r: int,
        g: int,
        b: int,
        zone_mask: int,
    ) -> bytearray:
        """Pack the verified 11-byte ENEK5130 0xA4 Set Feature report."""
        return bytearray(
            struct.pack(
                "<BBBBBBBBBH",
                0xA4,
                target_id & 0xFF,
                mode_code & 0xFF,
                max(0, min(100, int(brightness))),
                max(0, min(9, int(speed))),
                direction_byte & 0xFF,
                max(0, min(255, int(r))),
                max(0, min(255, int(g))),
                max(0, min(255, int(b))),
                zone_mask & 0xFFFF,
            )
        )

    def _send_enek5130(
        self,
        dev_path: str,
        hw_mode: str,
        speed: int,
        brightness: int,
        direction: str,
        zones_rgb: List[Tuple[int, int, int]],
    ) -> None:
        """Send verified ENEK5130 0xA4 HID Feature reports across all discovered RGB targets."""
        targets = self._discover_ene_targets(dev_path)
        mode_code = ENEK5130_MODES.get(hw_mode, 0x02)
        eff_brightness = 0 if hw_mode == "off" else max(0, min(100, int(brightness)))
        eff_speed = max(0, min(9, int(speed)))

        # Direction byte: 0x01=right, 0x02=left, 0x00 for off/static/breathing
        if hw_mode in ("off", "static", "breathing"):
            dir_byte = 0x00
        else:
            dir_byte = 0x01 if direction == "right" else 0x02

        packets: List[bytearray] = []

        for tgt in targets:
            tid = int(tgt["id_int"])
            zcount = int(tgt["zones"])
            mmask = int(tgt["modes_mask_int"])

            if hw_mode == "off":
                mask = 0x000F if zcount >= 4 else ((1 << zcount) - 1)
                packets.append(self._pack_ene_a4(tid, 0x01, 0, 0, 0x00, 0, 0, 0, mask))
                continue

            if hw_mode == "static":
                if zcount >= 4:
                    # Single 0x000F write when all 4 zones match; per-zone 1<<z writes otherwise
                    if len(set(zones_rgb[:4])) == 1:
                        r0, g0, b0 = zones_rgb[0]
                        packets.append(self._pack_ene_a4(tid, 0x02, eff_brightness, eff_speed, 0x00, r0, g0, b0, 0x000F))
                    else:
                        for z_idx, (r, g, b) in enumerate(zones_rgb[:4]):
                            packets.append(
                                self._pack_ene_a4(tid, 0x02, eff_brightness, eff_speed, 0x00, r, g, b, 1 << z_idx)
                            )
                else:
                    # 1-zone LEDs: Lid Crest (0x65) uses zone 0, Chassis LED (0x83) uses zone 3
                    r, g, b = zones_rgb[3] if tid == 0x83 else zones_rgb[0]
                    packets.append(self._pack_ene_a4(tid, 0x02, eff_brightness, eff_speed, 0x00, r, g, b, 0x0001))
                continue

            # Animated modes: check per-target mode bitmask (bit code-1)
            supported = bool(mmask & (1 << (mode_code - 1))) if mode_code >= 1 else False
            if supported:
                tgt_mode = mode_code
                tgt_dir = dir_byte if tgt_mode not in (0x01, 0x02, 0x04) else 0x00
            elif mmask & (1 << (0x04 - 1)):
                # Graceful animated fallback for 1-zone Lid/Chassis LEDs: Breathing (0x04)
                tgt_mode = 0x04
                tgt_dir = 0x00
            else:
                tgt_mode = 0x02
                tgt_dir = 0x00

            mask = 0x000F if zcount >= 4 else 0x0001
            r, g, b = zones_rgb[3] if (zcount == 1 and tid == 0x83) else zones_rgb[0]
            packets.append(self._pack_ene_a4(tid, tgt_mode, eff_brightness, eff_speed, tgt_dir, r, g, b, mask))

        fd = -1
        try:
            fd = os.open(dev_path, os.O_RDWR | os.O_NONBLOCK)
            for pkt in packets:
                fcntl.ioctl(fd, _hidiocsfeature(len(pkt)), pkt)
        except PermissionError as exc:
            raise HardwareAccessError(
                f"Permission denied opening {dev_path} (ENEK5130 RGB controller)",
                code="permission_denied",
                hint="Install packaging/99-helion.rules udev rules or run heliond as root.",
            ) from exc
        except OSError as exc:
            raise HardwareAccessError(
                f"ENEK5130 HIDIOCSFEATURE failed on {dev_path}: {exc.strerror or exc}",
                code="hid_io_error",
                hint="Ensure ENEK5130 (0CF2:5130) I2C-HID controller is active.",
            ) from exc
        finally:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass

    def _push_to_hardware(
        self,
        mode: str,
        brightness: int,
        speed: int,
        direction: str,
        zones_hex: List[str],
    ) -> Tuple[bool, str, Optional[str]]:
        """PRIORITY 1: Native ENEK5130 I2C-HID (PHN16-73). PRIORITY 2: WMI helion_ec fallback (non-ENE laptops)."""
        zones_rgb = [hex_to_rgb(z) for z in zones_hex[:4]]
        while len(zones_rgb) < 4:
            zones_rgb.append(zones_rgb[-1] if zones_rgb else (255, 90, 31))

        hw_mode = "static" if mode in ("thermal", "load") else mode

        # 1. Prioritize ENEK5130 HIDraw FIRST — NEVER fall into WMI when ENEK5130 is active!
        if self._prefer_hid:
            ene_path = self._find_writable_ene_hid()
            if ene_path is not None:
                try:
                    self._send_enek5130(ene_path, hw_mode, speed, brightness, direction, zones_rgb)
                    return True, "enek5130_hid", None
                except HardwareAccessError as exc:
                    return False, "enek5130_hid", exc.message

            # If ENEK5130 hardware exists on this laptop but is not writable, do NOT poke WMI Method 2
            if self.has_hid_controller():
                return (
                    False,
                    "preview_only",
                    "ENEK5130 (0CF2:5130) detected but not writable; install 99-helion.rules or run via heliond service.",
                )

        # 2. Fallback to Acer WMI Gaming v4 sysfs ONLY on laptops without ENEK5130
        mode_id = WMI_RGB_MODES.get(hw_mode, 0)
        eff_brightness = 0 if hw_mode == "off" else brightness
        # Acer WMID Gaming v4 firmware uses 1 = left (right-to-left), 2 = right (left-to-right)
        wmi_dir = 2 if direction == "right" else 1

        caps = self._driver.get_capabilities()
        if caps.get("rgb_wmi"):
            try:
                if mode_id == 0:
                    self._driver.write_per_zone_rgb(zones_rgb, eff_brightness)
                else:
                    r0, g0, b0 = zones_rgb[0]
                    self._driver.write_four_zone_rgb(mode_id, speed, eff_brightness, wmi_dir, r0, g0, b0)
                return True, "wmi_sysfs", None
            except HardwareAccessError as exc:
                wmi_err = exc.message
        else:
            wmi_err = "WMI RGB sysfs (helion_ec) not loaded or not writable"

        return (
            False,
            "preview_only",
            f"State updated for UI preview; hardware write unavailable ({wmi_err}).",
        )

    def _compute_reactive_zones(self, mode: str, reactive_source: str, phase: float) -> List[str]:
        metrics = self._metrics_cb() if self._metrics_cb else {}
        cpu_temp = metrics.get("cpu_temp_c")
        gpu_temp = metrics.get("gpu_temp_c")
        cpu_load = metrics.get("cpu_load_pct", 0.0)
        core_loads = metrics.get("cluster_loads", [])

        if mode == "thermal" or reactive_source in ("cpu_temp", "gpu_temp"):
            src = reactive_source
            if src == "none":
                src = "cpu_temp"
            temp = gpu_temp if (src == "gpu_temp" and gpu_temp is not None) else cpu_temp
            if temp is None:
                temp = 45.0
            offsets = (-4.0, -1.0, 2.0, 4.0)
            return [rgb_to_hex(*thermal_color_for_temp(temp + off)) for off in offsets]

        if len(core_loads) == 4:
            return [rgb_to_hex(*load_color_for_percent(ld, phase + i * 0.25)) for i, ld in enumerate(core_loads)]
        return [rgb_to_hex(*load_color_for_percent(float(cpu_load or 0.0), phase + i * 0.25)) for i in range(4)]

    def _ensure_reactive_loop(self) -> None:
        need_loop = self._state["mode"] in ("thermal", "load") or self._state["reactive_source"] != "none"
        if need_loop:
            if self._thread is None or not self._thread.is_alive():
                self._stop_event.clear()
                self._thread = threading.Thread(target=self._reactive_loop, name="helion-rgb-reactive", daemon=True)
                self._thread.start()
        else:
            self._stop_event.set()

    def _reactive_loop(self) -> None:
        phase = 0.0
        while not self._stop_event.is_set():
            with self._lock:
                mode = self._state["mode"]
                source = self._state["reactive_source"]
                brightness = self._state["brightness"]
                speed = self._state["speed"]
                direction = self._state["direction"]
            if mode not in ("thermal", "load") and source == "none":
                break

            try:
                zones = self._compute_reactive_zones(mode, source, phase)
                with self._lock:
                    self._live_zones = zones
                ok, backend, err = self._push_to_hardware(mode, brightness, speed, direction, zones)
                with self._lock:
                    self._last_hw_backend = backend
                    self._last_hw_error = None if ok else err
            except Exception as exc:
                with self._lock:
                    self._last_hw_error = str(exc)

            phase += 0.25
            self._stop_event.wait(0.25)

    def stop(self) -> None:
        self._stop_event.set()

    def apply_config(
        self,
        *,
        mode: Optional[str] = None,
        brightness: Optional[int] = None,
        speed: Optional[int] = None,
        direction: Optional[str] = None,
        zones: Optional[List[str]] = None,
        reactive_source: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Update RGB configuration, validate inputs, start/stop reactive loop, and push to hardware."""
        with self._lock:
            new_mode = (mode or self._state["mode"]).strip().lower()
            if new_mode not in VALID_RGB_MODES:
                raise HardwareAccessError(
                    f"Invalid RGB mode '{new_mode}'. Valid: {', '.join(VALID_RGB_MODES)}",
                    code="invalid_param",
                )
            new_brightness = self._state["brightness"] if brightness is None else max(0, min(100, int(brightness)))
            new_speed = self._state["speed"] if speed is None else max(0, min(9, int(speed)))
            new_dir = (direction or self._state["direction"]).strip().lower()
            if new_dir not in ("left", "right"):
                raise HardwareAccessError("RGB direction must be 'left' or 'right'", code="invalid_param")

            new_source = (reactive_source if reactive_source is not None else self._state["reactive_source"]).strip().lower()
            if new_source not in VALID_REACTIVE_SOURCES:
                raise HardwareAccessError(
                    f"Invalid reactive_source '{new_source}'. Valid: {', '.join(VALID_REACTIVE_SOURCES)}",
                    code="invalid_param",
                )
            if mode is not None and reactive_source is None:
                if new_mode == "thermal" and new_source == "none":
                    new_source = "cpu_temp"
                elif new_mode == "load":
                    new_source = "cpu_load"
                elif new_mode not in ("thermal", "load"):
                    new_source = "none"

            new_zones = list(self._state["zones"])
            if zones is not None:
                if not isinstance(zones, list) or len(zones) == 0:
                    raise HardwareAccessError("RGB zones must be a non-empty list of hex colors", code="invalid_param")
                parsed = [rgb_to_hex(*hex_to_rgb(z)) for z in zones[:4]]
                while len(parsed) < 4:
                    parsed.append(parsed[-1])
                new_zones = parsed

            self._state = {
                "mode": new_mode,
                "brightness": new_brightness,
                "speed": new_speed,
                "direction": new_dir,
                "zones": new_zones,
                "reactive_source": new_source,
            }

            if new_mode in ("thermal", "load") or new_source != "none":
                self._live_zones = self._compute_reactive_zones(new_mode, new_source, 0.0)
            else:
                self._live_zones = list(new_zones)

            ok, backend, err = self._push_to_hardware(
                new_mode, new_brightness, new_speed, new_dir, self._live_zones
            )
            self._last_hw_backend = backend
            self._last_hw_error = None if ok else err
            self._ensure_reactive_loop()

            return {
                "rgb": self.get_telemetry_block(),
                "hardware_applied": ok,
                "backend": backend,
                "note": err,
            }

    def get_targets_public(self) -> List[Dict[str, Any]]:
        ene_path = self._find_writable_ene_hid()
        if ene_path and self._ene_targets is None:
            self._discover_ene_targets(ene_path)
        targets = self._ene_targets or []
        return [
            {
                "id": t["id"],
                "name": t["name"],
                "zones": t["zones"],
                "modes_mask": t["modes_mask"],
            }
            for t in targets
        ]

    def get_telemetry_block(self) -> Dict[str, Any]:
        """Build the `rgb` section of CONTRACT.md Telemetry Snapshot (+ ENEK5130 targets & active_backend)."""
        hid_devices = [
            {
                "path": d["path"],
                "name": d["name"],
                "vid": d["vid"],
                "pid": d["pid"],
                "accessible": d["accessible"],
            }
            for d in self.scan_hid_devices(include_all=False)
        ]
        targets_pub = self.get_targets_public()
        with self._lock:
            active_backend = self._last_hw_backend
            if active_backend == "none":
                active_backend = "enek5130_hid" if self.has_writable_hid() else "preview_only"
            return {
                "mode": self._state["mode"],
                "brightness": self._state["brightness"],
                "speed": self._state["speed"],
                "direction": self._state["direction"],
                "zones": list(self._live_zones),
                "reactive_source": self._state["reactive_source"],
                "active_backend": active_backend,
                "targets": targets_pub,
                "hid_devices": hid_devices,
            }

    def has_hid_controller(self) -> bool:
        return any(d["is_predator_rgb"] for d in self.scan_hid_devices(include_all=False))

    def has_writable_hid(self) -> bool:
        return self._find_writable_ene_hid() is not None
