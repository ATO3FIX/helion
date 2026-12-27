"""Comprehensive cross-module contract, live hardware, CLI, daemon, and UI integration test suite for HELION."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
DRIVER_DIR = REPO_ROOT / "driver"
PACKAGING_DIR = REPO_ROOT / "packaging"
DAEMON_DIR = REPO_ROOT / "daemon"
UI_DIR = REPO_ROOT / "ui"
WEB_DIR = UI_DIR / "web"

for p in (str(DAEMON_DIR), str(UI_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from heliond.controller import HelionClient, HelionController  # noqa: E402
from heliond.driver_bridge import DriverBridge, EMERGENCY_TEMP_C, FanCurveEngine  # noqa: E402
from heliond.oc_scanner import OcScanner  # noqa: E402
from heliond.rgb_engine import RgbEngine, thermal_color_for_temp  # noqa: E402
from heliond.server import HelionDaemonServer  # noqa: E402
from heliond.silicon_ctrl import BUILTIN_PROFILES, SiliconController  # noqa: E402
from heliond.sysfs_utils import HardwareAccessError  # noqa: E402
from fallback_backend import HelionBackendAdapter, UnixSocketClientBackend  # noqa: E402
import helion_ui  # noqa: E402


CONTRACTED_SYSFS_ATTRS = (
    "thermal_profile",
    "thermal_profile_choices",
    "fan_mode",
    "cpu_fan_pwm",
    "gpu_fan_pwm",
    "battery_limiter",
    "battery_calibration",
    "usb_charging",
    "lcd_override",
    "boot_sound",
    "four_zone_rgb",
    "per_zone_rgb",
    "wmi_raw_query",
    "driver_version",
)

CONTRACTED_ACTIONS = (
    "set_thermal_profile",
    "set_fan_mode",
    "set_fan_curve",
    "set_toggle",
    "set_rgb",
    "set_cpu_policy",
    "set_core_online",
    "set_rapl",
    "set_gpu_pm",
    "save_profile",
    "load_profile",
    "delete_profile",
    "get_hardware_lab",
    "wmi_raw_query",
    "export_snapshot",
)


def _http_json(
    url: str,
    *,
    method: str = "GET",
    payload: Dict[str, Any] | None = None,
    headers: Dict[str, str] | None = None,
) -> Tuple[int, Dict[str, Any]]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req_headers = {"Accept": "application/json"}
    if data is not None:
        req_headers["Content-Type"] = "application/json"
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        try:
            return err.code, json.loads(err.read().decode("utf-8"))
        finally:
            err.close()


class TestCrossModuleContract(unittest.TestCase):
    """Verify 100% sysfs, hwmon, packaging, and JS syntax alignment across driver/, daemon/, ui/, packaging/."""

    def test_driver_sysfs_attrs_match_contract_and_bridge(self) -> None:
        c_src = (DRIVER_DIR / "helion_ec.c").read_text(encoding="utf-8")
        h_src = (DRIVER_DIR / "helion_ec.h").read_text(encoding="utf-8")
        bridge_src = (DAEMON_DIR / "heliond" / "driver_bridge.py").read_text(encoding="utf-8")

        for attr in CONTRACTED_SYSFS_ATTRS:
            with self.subTest(attr=attr):
                self.assertIn(f"&dev_attr_{attr}.attr", c_src, f"Missing sysfs attr {attr} in helion_ec.c")
                self.assertIn(f'"{attr}"', bridge_src, f"driver_bridge.py does not reference sysfs attr {attr}")

        # Verify hwmon device name and channels
        self.assertIn('#define HELION_MODULE_NAME\t"helion_ec"', h_src)
        self.assertIn('"helion_ec"', bridge_src)
        for label in ('"CPU Fan"', '"GPU Fan"'):
            self.assertIn(label, c_src)
        for hwmon_file in ("fan1_input", "fan2_input", "pwm1", "pwm2", "temp1_input", "temp2_input", "temp3_input"):
            self.assertIn(f'"{hwmon_file}"', bridge_src)

        # Verify Acer WMI Gaming v4 & Battery GUIDs match across driver & hardware_lab
        lab_src = (DAEMON_DIR / "heliond" / "hardware_lab.py").read_text(encoding="utf-8")
        for guid in ("7A4DDFE7-5B5D-40B4-8595-4408E0CC7F56", "79772EC5-04B1-4BFD-843C-61E7F77B6CC9"):
            self.assertIn(guid, h_src)
            self.assertIn(guid, lab_src)

    def test_rgb_direction_mapping_matches_driver_semantics(self) -> None:
        """driver/helion_ec.c uses 1=left(RTL) and 2=right(LTR); verify rgb_engine sends distinct 1 vs 2."""
        written = []

        class StubDriver:
            def get_capabilities(self) -> Dict[str, Any]:
                return {"rgb_wmi": True}

            def write_four_zone_rgb(
                self, mode_id: int, speed: int, brightness: int, direction: int, r: int, g: int, b: int
            ) -> None:
                written.append((mode_id, speed, brightness, direction, r, g, b))

            def write_per_zone_rgb(self, zones_rgb: Any, brightness: int) -> None:
                pass

        eng = RgbEngine(StubDriver())  # type: ignore[arg-type]
        try:
            eng.apply_config(mode="wave", direction="left", speed=5, brightness=80, zones=["#FF5A1F"] * 4)
            eng.apply_config(mode="wave", direction="right", speed=5, brightness=80, zones=["#FF5A1F"] * 4)
        finally:
            eng.stop()
        self.assertEqual(len(written), 2)
        self.assertEqual(written[0][3], 1, "left direction should map to Acer WMI direction=1")
        self.assertEqual(written[1][3], 2, "right direction should map to Acer WMI direction=2")

    def test_packaging_files_and_shell_syntax(self) -> None:
        required = (
            PACKAGING_DIR / "install-fedora.sh",
            PACKAGING_DIR / "uninstall-fedora.sh",
            PACKAGING_DIR / "sign-mok.sh",
            PACKAGING_DIR / "heliond.service",
            PACKAGING_DIR / "helion.desktop",
            PACKAGING_DIR / "helion.svg",
            PACKAGING_DIR / "99-helion.rules",
            PACKAGING_DIR / "helion-ec.conf",
            PACKAGING_DIR / "org.helion.Daemon.policy",
            DRIVER_DIR / "sign-helion-dkms.sh",
        )
        for path in required:
            with self.subTest(path=str(path)):
                self.assertTrue(path.is_file(), f"Missing packaging asset: {path}")

        for sh in (
            PACKAGING_DIR / "install-fedora.sh",
            PACKAGING_DIR / "uninstall-fedora.sh",
            PACKAGING_DIR / "sign-mok.sh",
            DRIVER_DIR / "sign-helion-dkms.sh",
        ):
            proc = subprocess.run(["bash", "-n", str(sh)], capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, f"bash -n failed for {sh}: {proc.stderr}")

        # Validate XML assets
        ET.parse(PACKAGING_DIR / "org.helion.Daemon.policy")
        ET.parse(PACKAGING_DIR / "helion.svg")

        # Validate systemd service uses StateDirectory & HELION_CONFIG_DIR
        svc = (PACKAGING_DIR / "heliond.service").read_text(encoding="utf-8")
        self.assertIn("Environment=HELION_CONFIG_DIR=/var/lib/helion", svc)
        self.assertIn("ExecStart=/usr/bin/python3 -m heliond --socket /run/helion/heliond.sock serve", svc)

        # Validate udev rules reference real PHN16-73 I2C-HID IDs and non-raw sysfs attrs
        rules = (PACKAGING_DIR / "99-helion.rules").read_text(encoding="utf-8")
        self.assertIn("0CF2:5130", rules)
        self.assertIn("1025:174B", rules)
        self.assertNotIn("wmi_raw_query", rules.split("for f in")[1])

        # Validate desktop file references installed launcher
        desktop = (PACKAGING_DIR / "helion.desktop").read_text(encoding="utf-8")
        self.assertIn("Exec=/usr/local/bin/helion", desktop)

    def test_ui_actions_match_contract(self) -> None:
        app_js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
        ctrl_py = (DAEMON_DIR / "heliond" / "controller.py").read_text(encoding="utf-8")
        for action in CONTRACTED_ACTIONS:
            with self.subTest(action=action):
                self.assertIn(f'action == "{action}"', ctrl_py)
                self.assertIn(f'"{action}"', app_js)

    def test_web_js_syntax_with_gjs(self) -> None:
        gjs = shutil.which("gjs")
        if not gjs:
            self.skipTest("gjs not installed for JS syntax verification")
        js_files = [WEB_DIR / "app.js", *sorted((WEB_DIR / "components").glob("*.js"))]
        self.assertGreaterEqual(len(js_files), 6)
        for jsf in js_files:
            with self.subTest(file=jsf.name):
                code = (
                    "const GLib = imports.gi.GLib;"
                    f"const bytes = GLib.file_get_contents({json.dumps(str(jsf))})[1];"
                    "const src = new TextDecoder('utf-8').decode(bytes);"
                    "new Function(src);"
                )
                proc = subprocess.run([gjs, "-c", code], capture_output=True, text=True, check=False)
                self.assertEqual(proc.returncode, 0, f"JS syntax error in {jsf}: {proc.stderr}")


class TestLiveHardwareAndActions(unittest.TestCase):
    """Live hardware telemetry, safety guards, fan curves, and all 15 dispatch_action tests on PHN16-73."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="helion-test-")
        self.ctrl = HelionController(config_dir=Path(self._tmp.name))

    def tearDown(self) -> None:
        self.ctrl.close()
        self._tmp.cleanup()

    def test_live_phn16_73_telemetry_schema(self) -> None:
        snap = self.ctrl.get_telemetry()
        expected_top = (
            "timestamp",
            "system",
            "driver",
            "cpu",
            "gpu",
            "fans",
            "thermals",
            "memory",
            "power",
            "toggles",
            "rgb",
        )
        for key in expected_top:
            self.assertIn(key, snap)

        # Verify authentic PHN16-73 DMI & 24-core Arrow Lake-HX topology
        self.assertIn("PHN16-73", snap["system"]["product_name"])
        self.assertEqual(snap["system"]["board_name"], "Macan_ARX")
        self.assertIn("275HX", snap["cpu"]["model"])

        cores = snap["cpu"]["cores"]
        self.assertEqual(len(cores), 24)
        p_cores = [c for c in cores if c["kind"] == "P"]
        e_cores = [c for c in cores if c["kind"] == "E"]
        self.assertEqual(len(p_cores), 8)
        self.assertEqual(len(e_cores), 16)
        # Every core must have live coretemp temperature mapped
        temps = [c["temp_c"] for c in cores if c["temp_c"] is not None]
        online_cores = [c for c in cores if c["online"]]
        self.assertEqual(len(temps), len(online_cores))
        self.assertIsNotNone(snap["cpu"]["package_temp_c"])

        # RAPL limits present (PL1/PL2 readable even when unprivileged)
        rapl = snap["cpu"]["rapl"]
        for k in ("package_w", "core_w", "uncore_w", "psys_w", "pl1_w", "pl2_w", "tau_s"):
            self.assertIn(k, rapl)
        self.assertIsNotNone(rapl["pl1_w"])
        self.assertIsNotNone(rapl["pl2_w"])

        # Chassis thermals: thermal zones, DDR5 DIMMs, NVMe drives
        self.assertGreaterEqual(len(snap["thermals"]["zones"]), 5)
        self.assertGreaterEqual(len(snap["thermals"]["dimms"]), 2)
        self.assertGreaterEqual(len(snap["thermals"]["nvme"]), 2)

        # Battery & USB-C PD
        self.assertGreaterEqual(snap["power"]["battery_percent"], 0)
        self.assertLessEqual(snap["power"]["battery_percent"], 100)
        self.assertGreater(snap["power"]["battery_voltage_v"], 10.0)
        self.assertGreaterEqual(len(snap["power"]["usbc_ports"]), 1)

        # RGB HIDraw ENE 0CF2:5130 detected
        hid_vids = {(d["vid"], d["pid"]) for d in snap["rgb"]["hid_devices"]}
        self.assertIn(("0CF2", "5130"), hid_vids)

    def test_all_15_actions_and_safety_guards(self) -> None:
        # 1. get_hardware_lab
        lab = self.ctrl.dispatch_action("get_hardware_lab", {})
        self.assertTrue(lab["ok"], lab)
        guids = {d["guid"] for d in lab["result"]["wmi_devices"]}
        self.assertIn("7A4DDFE7-5B5D-40B4-8595-4408E0CC7F56", guids)
        self.assertIn("79772EC5-04B1-4BFD-843C-61E7F77B6CC9", guids)

        # 2. export_snapshot
        exp = self.ctrl.dispatch_action("export_snapshot", {})
        self.assertTrue(exp["ok"])
        self.assertEqual(exp["result"]["schema"], "helion.diagnostic_snapshot.v1")
        self.assertIn("telemetry", exp["result"])
        self.assertIn("hardware_lab", exp["result"])

        # 3. wmi_raw_query safety guard (must reject without confirm=True)
        wmi_no_confirm = self.ctrl.dispatch_action("wmi_raw_query", {"method_id": "0x05", "arg": "0x0201"})
        self.assertFalse(wmi_no_confirm["ok"])
        self.assertEqual(wmi_no_confirm["error_detail"]["code"], "confirmation_required")

        # With confirm=True but invalid method_id -> rejected safely
        wmi_bad = self.ctrl.dispatch_action(
            "wmi_raw_query", {"method_id": "0x999", "arg": "0x01", "confirm": True}
        )
        self.assertFalse(wmi_bad["ok"])
        self.assertEqual(wmi_bad["error_detail"]["code"], "invalid_param")

        # 4. set_core_online CPU 0 hard lock
        c0 = self.ctrl.dispatch_action("set_core_online", {"core_id": 0, "online": False})
        self.assertFalse(c0["ok"])
        self.assertEqual(c0["error_detail"]["code"], "safety_blocked")
        c0_on = self.ctrl.dispatch_action("set_core_online", {"core_id": 0, "online": True})
        self.assertTrue(c0_on["ok"])

        # 5. set_rgb (static, wave, thermal reactive, and invalid color guard)
        r_wave = self.ctrl.dispatch_action(
            "set_rgb",
            {
                "mode": "wave",
                "brightness": 85,
                "speed": 6,
                "direction": "right",
                "zones": ["#FF5A1F", "#FFB800", "#00E5FF", "#FF5A1F"],
                "reactive_source": "none",
            },
        )
        self.assertTrue(r_wave["ok"])
        r_therm = self.ctrl.dispatch_action("set_rgb", {"mode": "thermal", "reactive_source": "cpu_temp"})
        self.assertTrue(r_therm["ok"])
        self.assertEqual(r_therm["result"]["rgb"]["mode"], "thermal")
        r_bad = self.ctrl.dispatch_action("set_rgb", {"mode": "static", "zones": ["NOT_A_COLOR"]})
        self.assertFalse(r_bad["ok"])

        # 6. set_fan_curve + validation
        fc = self.ctrl.dispatch_action(
            "set_fan_curve",
            {"target": "cpu", "points": [[40, 20], [60, 45], [80, 80], [92, 100]], "hysteresis_c": 4},
        )
        self.assertTrue(fc["ok"])
        self.assertEqual(fc["result"]["hysteresis_c"], 4.0)
        fc_bad = self.ctrl.dispatch_action("set_fan_curve", {"target": "cpu", "points": [[50, 50]]})
        self.assertFalse(fc_bad["ok"])

        # 7. set_fan_mode (curve works in userspace; invalid mode rejected)
        fm_curve = self.ctrl.dispatch_action("set_fan_mode", {"mode": "curve"})
        self.assertTrue(fm_curve["ok"])
        self.assertEqual(fm_curve["result"]["mode"], "curve")
        fm_bad = self.ctrl.dispatch_action("set_fan_mode", {"mode": "jet_afterburner"})
        self.assertFalse(fm_bad["ok"])

        # 8. set_thermal_profile validation
        tp_bad = self.ctrl.dispatch_action("set_thermal_profile", {"profile": "meltdown"})
        self.assertFalse(tp_bad["ok"])

        # 9. set_toggle validation
        tg_bad = self.ctrl.dispatch_action("set_toggle", {"key": "nonexistent_switch", "value": True})
        self.assertFalse(tg_bad["ok"])

        # 10. set_cpu_policy validation
        cp_bad = self.ctrl.dispatch_action("set_cpu_policy", {"governor": "invalid_gov"})
        self.assertFalse(cp_bad["ok"])

        # 11. set_gpu_pm validation
        gp_bad = self.ctrl.dispatch_action("set_gpu_pm", {"control": "invalid"})
        self.assertFalse(gp_bad["ok"])

        # 12-14. save_profile, load_profile, delete_profile + builtin protection
        sp = self.ctrl.dispatch_action("save_profile", {"name": "QA Test Preset"})
        self.assertTrue(sp["ok"])
        lp = self.ctrl.dispatch_action("load_profile", {"name": "QA Test Preset"})
        self.assertTrue(lp["ok"])
        self.assertEqual(lp["result"]["profile"], "QA Test Preset")
        dp = self.ctrl.dispatch_action("delete_profile", {"name": "QA Test Preset"})
        self.assertTrue(dp["ok"])
        dp_builtin = self.ctrl.dispatch_action("delete_profile", {"name": "Balanced Daily"})
        self.assertFalse(dp_builtin["ok"])
        self.assertEqual(dp_builtin["error_detail"]["code"], "builtin_protected")
        self.assertGreaterEqual(len(self.ctrl.get_state()["profiles"]), len(BUILTIN_PROFILES))

        # 15. set_rapl bounds clamping (test via monkeypatched write_text so no root needed)
        written_rapl: Dict[str, str] = {}
        orig_write = sys.modules["heliond.silicon_ctrl"].write_text
        try:
            def _capture_write(path: Any, value: str, **_kw: Any) -> None:
                written_rapl[str(path)] = value

            sys.modules["heliond.silicon_ctrl"].write_text = _capture_write  # type: ignore[assignment]
            res_low = self.ctrl.dispatch_action("set_rapl", {"pl1_w": 5, "pl2_w": 10, "tau_s": 0.1})
            self.assertTrue(res_low["ok"])
            self.assertEqual(res_low["result"]["pl1_w"], 15.0)
            self.assertEqual(res_low["result"]["pl2_w"], 25.0)
            self.assertEqual(res_low["result"]["tau_s"], 1.0)

            res_high = self.ctrl.dispatch_action("set_rapl", {"pl1_w": 500, "pl2_w": 900, "tau_s": 999})
            self.assertTrue(res_high["ok"])
            self.assertEqual(res_high["result"]["pl1_w"], 125.0)
            self.assertEqual(res_high["result"]["pl2_w"], 190.0)
            self.assertEqual(res_high["result"]["tau_s"], 128.0)

            # PL2 must be >= PL1 when PL2 < PL1 is requested
            res_inv = self.ctrl.dispatch_action("set_rapl", {"pl1_w": 100, "pl2_w": 60})
            self.assertTrue(res_inv["ok"])
            self.assertEqual(res_inv["result"]["pl1_w"], 100.0)
            self.assertEqual(res_inv["result"]["pl2_w"], 100.0)
        finally:
            sys.modules["heliond.silicon_ctrl"].write_text = orig_write  # type: ignore[assignment]

        # Unknown action
        unk = self.ctrl.dispatch_action("nonexistent_action", {})
        self.assertFalse(unk["ok"])

    def test_fan_curve_interpolation_hysteresis_and_95c_emergency(self) -> None:
        applied: list[Tuple[int, int]] = []
        temps = [50.0, 45.0]

        engine = FanCurveEngine(
            apply_pwm_cb=lambda c, g: (applied.append((c, g)) or True, None),
            read_temps_cb=lambda: (temps[0], temps[1]),
        )
        engine.set_curve("cpu", [[40, 20], [60, 60], [80, 100]], hysteresis_c=5.0)
        engine.set_curve("gpu", [[40, 20], [80, 100]], hysteresis_c=5.0)

        # Piecewise linear interpolation check
        self.assertEqual(FanCurveEngine.interpolate([[40, 20], [60, 60]], 50.0), 40)
        self.assertEqual(FanCurveEngine.interpolate([[40, 20], [60, 60]], 30.0), 20)
        self.assertEqual(FanCurveEngine.interpolate([[40, 20], [60, 60]], 80.0), 60)

        # Ramp up to 60°C -> 60%
        temps[0] = 60.0
        c_pwm, _ = engine.step_once()
        self.assertEqual(c_pwm, 60)
        self.assertFalse(engine.emergency_active)

        # Drop by 2°C (within 5°C hysteresis) -> holds 60%
        temps[0] = 58.0
        c_pwm, _ = engine.step_once()
        self.assertEqual(c_pwm, 60)

        # Drop by 6°C (exceeds 5°C hysteresis) -> ramps down smoothly (max 8%/step)
        temps[0] = 54.0
        c_pwm, _ = engine.step_once()
        self.assertEqual(c_pwm, 52)

        # Thermal emergency override >= 95°C forces BOTH fans to 100%
        temps[0] = EMERGENCY_TEMP_C
        temps[1] = 42.0
        c_pwm, g_pwm = engine.step_once()
        self.assertTrue(engine.emergency_active)
        self.assertEqual((c_pwm, g_pwm), (100, 100))

    def test_thermal_rgb_gradient(self) -> None:
        self.assertEqual(thermal_color_for_temp(30.0), (0x00, 0xE5, 0xFF))
        self.assertEqual(thermal_color_for_temp(95.0), (0xFF, 0x2A, 0x2A))


class TestCLIAndServers(unittest.TestCase):
    """Verify helionctl CLI, top-level ./helion launcher, Unix socket RPC, and UI HTTP bridge."""

    def test_helionctl_and_launcher_cli(self) -> None:
        env = os.environ.copy()
        with tempfile.TemporaryDirectory(prefix="helion-cli-cfg-") as cfg:
            env["HELION_CONFIG_DIR"] = cfg

            for cmd in (
                [str(DAEMON_DIR / "helionctl"), "--local", "doctor"],
                [str(DAEMON_DIR / "helionctl"), "--local", "status"],
                [str(DAEMON_DIR / "helionctl"), "--local", "lab"],
                [str(REPO_ROOT / "helion"), "--help"],
                [str(REPO_ROOT / "helion"), "doctor"],
            ):
                with self.subTest(cmd=cmd):
                    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=15, check=False)
                    self.assertEqual(proc.returncode, 0, f"Command failed: {cmd}\n{proc.stderr}")

            # Verify helionctl telemetry --json outputs valid Section 3 JSON
            proc = subprocess.run(
                [str(DAEMON_DIR / "helionctl"), "--local", "telemetry", "--json"],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            snap = json.loads(proc.stdout)
            self.assertEqual(len(snap["cpu"]["cores"]), 24)
            self.assertIn("PHN16-73", snap["system"]["product_name"])

    def test_daemon_unix_socket_and_ui_socket_client_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory(prefix="helion-sock-") as tmp:
            sock_path = os.path.join(tmp, "heliond.sock")
            ctrl = HelionController(config_dir=Path(tmp) / "cfg")
            srv = HelionDaemonServer(
                ctrl,
                host="127.0.0.1",
                port=0,
                enable_http=True,
                socket_path=sock_path,
                enable_socket=True,
                require_token=True,
            )
            info = srv.start()
            try:
                # 1. HTTP auth check
                status_unauth, _ = _http_json(f"{info['http']}/api/telemetry")
                self.assertEqual(status_unauth, 401)
                status_ok, http_tele = _http_json(
                    f"{info['http']}/api/telemetry",
                    headers={"X-Helion-Token": info["auth_token"]},
                )
                self.assertEqual(status_ok, 200)
                self.assertEqual(len(http_tele["cpu"]["cores"]), 24)

                # 2. daemon HelionClient over Unix socket
                with HelionClient(socket_path=sock_path) as client:
                    self.assertTrue(client.via_daemon)
                    self.assertEqual(len(client.get_telemetry()["cpu"]["cores"]), 24)
                    self.assertIn("driver", client.get_capabilities())
                    self.assertIn("profiles", client.get_state())
                    res = client.dispatch_action("get_hardware_lab", {})
                    self.assertTrue(res["ok"])

                # 3. UI UnixSocketClientBackend over the EXACT same heliond Unix socket
                ui_sock = UnixSocketClientBackend(sock_path)
                ui_caps = ui_sock.get_capabilities()
                self.assertIsInstance(ui_caps, dict)
                self.assertIn("driver", ui_caps)
                ui_tele = ui_sock.get_telemetry()
                self.assertEqual(len(ui_tele["cpu"]["cores"]), 24)
                ui_state = ui_sock.get_state()
                self.assertIn("profiles", ui_state)
                ui_act = ui_sock.dispatch_action("get_hardware_lab", {})
                self.assertTrue(ui_act["ok"])
                self.assertIn("wmi_devices", ui_act["result"])
            finally:
                srv.stop()
                ctrl.close()

    def test_ui_http_bridge_uses_real_helion_controller(self) -> None:
        with tempfile.TemporaryDirectory(prefix="helion-ui-cfg-") as tmp:
            old_cfg = os.environ.get("HELION_CONFIG_DIR")
            os.environ["HELION_CONFIG_DIR"] = tmp
            backend = HelionBackendAdapter(force_mock=False)
            server, port = helion_ui.start_embedded_server(backend, port=0)
            try:
                # MUST use real HelionController (or running daemon socket), NEVER fallback mock
                self.assertNotEqual(backend.source, "simulated", "UI bridge unexpectedly fell back to mock!")
                self.assertTrue(
                    backend.source == "direct:HelionController" or backend.source.startswith("socket:"),
                    f"Unexpected backend source: {backend.source}",
                )

                base = f"http://127.0.0.1:{port}"
                # Static assets + bootstrap injection
                for path, must_contain in (
                    ("/", "__HELION_BOOTSTRAP__"),
                    ("/styles.css", "--bg-obsidian"),
                    ("/app.js", "buildKineticDial"),
                    ("/components/turbines.js", "TurbineGauge"),
                    ("/components/oscilloscope.js", "ThermalOscilloscope"),
                    ("/components/silicon.js", "SiliconDieMap"),
                    ("/components/fancurve.js", "FanCurveEditor"),
                    ("/components/keyboard.js", "ChromaKeyboard"),
                ):
                    with urllib.request.urlopen(f"{base}{path}", timeout=5.0) as r:
                        self.assertEqual(r.status, 200)
                        body = r.read().decode("utf-8")
                        self.assertIn(must_contain, body)

                # JSON API endpoints
                st, health = _http_json(f"{base}/api/health")
                self.assertEqual(st, 200)
                self.assertTrue(health["ok"])
                self.assertEqual(health["source"], backend.source)

                st, tele = _http_json(f"{base}/api/telemetry")
                self.assertEqual(st, 200)
                self.assertIn("PHN16-73", tele["system"]["product_name"])
                self.assertEqual(len(tele["cpu"]["cores"]), 24)
                self.assertNotEqual(tele["driver"]["backend"], "simulated")

                st, caps = _http_json(f"{base}/api/capabilities")
                self.assertEqual(st, 200)
                self.assertIn("driver", caps)

                st, state = _http_json(f"{base}/api/state")
                self.assertEqual(st, 200)
                self.assertIn("profiles", state)

                st, act = _http_json(
                    f"{base}/api/action",
                    method="POST",
                    payload={"action": "get_hardware_lab", "params": {}},
                )
                self.assertEqual(st, 200)
                self.assertTrue(act["ok"])
                self.assertIn("wmi_devices", act["result"])
            finally:
                server.shutdown()
                server.server_close()
                if hasattr(backend, "close"):
                    backend.close()
                if old_cfg is None:
                    os.environ.pop("HELION_CONFIG_DIR", None)
                else:
                    os.environ["HELION_CONFIG_DIR"] = old_cfg

    def test_oc_scanner_thermal_pacing_continues_instead_of_aborting(self) -> None:
        import time

        class _FakeNvml:
            def set_scan_active(self, _v: bool) -> None:
                pass

            def close(self) -> None:
                pass

        class _FakeSilicon:
            def __init__(self) -> None:
                self._p_cores = [0, 1, 2, 3]
                self._e_cores = [4, 5, 6, 7]
                self.policy_calls = []

            def read_cpu_oc_telemetry(self, _msr: Any) -> Dict[str, Any]:
                return {"pl1_w": 95.0, "pl2_w": 150.0, "p_max_mhz": 5400, "e_max_mhz": 4200, "hwp_dynamic_boost": True}

            def set_cpu_policy(self, **kw: Any) -> Dict[str, Any]:
                self.policy_calls.append(kw)
                return kw

        class _FakeMsr:
            def get_msr_status(self) -> Dict[str, Any]:
                return {"can_write": False}

        class _FakeThermalLimits:
            def __init__(self) -> None:
                self.cpu_max_temp_c = 105
                self.set_calls = []

            def get_status(self) -> Dict[str, Any]:
                return {"cpu_tcc_available": True, "cpu_max_temp_c": self.cpu_max_temp_c}

            def set_temp_limits(self, *, cpu_max_temp_c: int | None = None, **_kw: Any) -> Dict[str, Any]:
                if cpu_max_temp_c is not None:
                    self.set_calls.append(int(cpu_max_temp_c))
                    self.cpu_max_temp_c = int(cpu_max_temp_c)
                return self.get_status()

        sil = _FakeSilicon()
        tl = _FakeThermalLimits()
        fan_events = []
        poll_count = {"n": 0}

        def _read_metrics() -> Dict[str, Any]:
            poll_count["n"] += 1
            # Oscillate between 89C (exceeds 85C target & 87C TCC band!) and 79C (cooldown ready)
            temp = 89.0 if (poll_count["n"] % 2 == 1) else 79.0
            return {"package_temp_c": temp, "avg_freq_mhz": 4000.0, "package_w": 72.0}

        scanner = OcScanner(
            nvml=_FakeNvml(),  # type: ignore[arg-type]
            silicon=sil,  # type: ignore[arg-type]
            msr=_FakeMsr(),  # type: ignore[arg-type]
            read_cpu_metrics_cb=_read_metrics,
            thermal_limits=tl,
            fan_boost_enter_cb=lambda: (fan_events.append("enter"), {"changed": True, "mode": "auto"})[1],
            fan_boost_exit_cb=lambda snap: fan_events.append(f"exit:{snap['mode']}"),
        )
        scanner.start_scan(
            {
                "target": "cpu",
                "mode": "clocks_only",
                "core_scope": "e_only",
                "clocks_only": True,
                "max_temp_c": 85,
                "step_seconds": 1.0,
                "cpu_step_mhz": 300,
                "cpu_max_mhz": 4200,
                "auto_fan_boost": True,
                "dry_run": False,
            }
        )
        deadline = time.monotonic() + 25.0
        st = scanner.get_status()
        while st["running"] and time.monotonic() < deadline:
            time.sleep(0.15)
            st = scanner.get_status()

        self.assertFalse(st["running"])
        self.assertEqual(st["phase"], "completed", msg=f"Unexpected state: {st}")
        self.assertIsNone(st["error"])
        self.assertIsNotNone(st["verified_result"])
        self.assertGreaterEqual(st["thermal_pace_events"], 1)
        self.assertTrue(any(h.get("thermal_paced") for h in st["history"]))
        self.assertEqual(tl.set_calls[0], 85)
        self.assertEqual(tl.cpu_max_temp_c, 105)
        self.assertEqual(fan_events, ["enter", "exit:auto"])

    def test_oc_scanner_emergency_temp_still_aborts_and_restores(self) -> None:
        import time

        class _FakeNvml:
            def set_scan_active(self, _v: bool) -> None:
                pass

            def close(self) -> None:
                pass

        class _FakeSilicon:
            def __init__(self) -> None:
                self._p_cores = [0, 1]
                self._e_cores = [2, 3]

            def read_cpu_oc_telemetry(self, _msr: Any) -> Dict[str, Any]:
                return {"pl1_w": 95.0, "pl2_w": 150.0, "p_max_mhz": 5400, "e_max_mhz": 4200, "hwp_dynamic_boost": True}

            def set_cpu_policy(self, **kw: Any) -> Dict[str, Any]:
                return kw

        class _FakeMsr:
            def get_msr_status(self) -> Dict[str, Any]:
                return {"can_write": False}

        class _FakeThermalLimits:
            def __init__(self) -> None:
                self.cpu_max_temp_c = 102

            def get_status(self) -> Dict[str, Any]:
                return {"cpu_tcc_available": True, "cpu_max_temp_c": self.cpu_max_temp_c}

            def set_temp_limits(self, *, cpu_max_temp_c: int | None = None, **_kw: Any) -> Dict[str, Any]:
                if cpu_max_temp_c is not None:
                    self.cpu_max_temp_c = int(cpu_max_temp_c)
                return self.get_status()

        tl = _FakeThermalLimits()
        fan_events = []
        scanner = OcScanner(
            nvml=_FakeNvml(),  # type: ignore[arg-type]
            silicon=_FakeSilicon(),  # type: ignore[arg-type]
            msr=_FakeMsr(),  # type: ignore[arg-type]
            read_cpu_metrics_cb=lambda: {"package_temp_c": 100.0, "avg_freq_mhz": 4000.0, "package_w": 95.0},
            thermal_limits=tl,
            fan_boost_enter_cb=lambda: (fan_events.append("enter"), {"changed": True, "mode": "auto"})[1],
            fan_boost_exit_cb=lambda snap: fan_events.append(f"exit:{snap['mode']}"),
        )
        scanner.start_scan(
            {
                "target": "cpu",
                "mode": "clocks_only",
                "core_scope": "e_only",
                "clocks_only": True,
                "max_temp_c": 85,
                "step_seconds": 1.0,
                "cpu_step_mhz": 300,
                "cpu_max_mhz": 4200,
                "dry_run": False,
            }
        )
        deadline = time.monotonic() + 15.0
        st = scanner.get_status()
        while st["running"] and time.monotonic() < deadline:
            time.sleep(0.15)
            st = scanner.get_status()

        self.assertFalse(st["running"])
        self.assertEqual(st["phase"], "failed")
        self.assertIn("Emergency", st["error"] or "")
        self.assertEqual(tl.cpu_max_temp_c, 102)
        self.assertEqual(fan_events, ["enter", "exit:auto"])


if __name__ == "__main__":
    unittest.main()
