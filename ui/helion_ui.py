#!/usr/bin/env python3
"""HELION — Native Fedora 45 Wayland Hardware Command Suite (GTK4 + Adw + WebKit6).

Modes:
  - Default: Launch native GTK 4 + libadwaita + WebKitGTK 6.0 desktop window
    backed by an embedded ephemeral 127.0.0.1 HTTP/JSON bridge.
  - --serve [PORT]: Run the standalone local web cockpit + live API on 127.0.0.1:PORT.
  - --screenshot <path.png> [--view <view>] [--width 1440] [--height 900]:
    Render the cockpit via WebKitGTK 6.0 and capture a high-DPI PNG screenshot.
  - --mock: Use built-in stateful PHN16-73 simulator even if daemon is present.
"""

from __future__ import annotations

import argparse
import functools
import http.server
import json
import mimetypes
import os
import posixpath
import shutil
import signal
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlparse

# Pin HELION UI GTK4/WebKitGTK compositing strictly to Mesa iGPU so NVIDIA GLVND
# (10_nvidia.json) never opens /dev/nvidia0 and wakes the discrete GPU from 0.0W D3cold.
if "--mock" not in sys.argv:
    os.environ.pop("DRI_PRIME", None)
    os.environ.setdefault("__NV_PRIME_RENDER_OFFLOAD", "0")
    os.environ.setdefault("__GLX_VENDOR_LIBRARY_NAME", "mesa")
    if os.path.exists("/usr/share/glvnd/egl_vendor.d/50_mesa.json"):
        os.environ.setdefault(
            "__EGL_VENDOR_LIBRARY_FILENAMES",
            "/usr/share/glvnd/egl_vendor.d/50_mesa.json",
        )
    for _vk_icd in (
        "/usr/share/vulkan/icd.d/intel_icd.x86_64.json",
        "/usr/share/vulkan/icd.d/radeon_icd.x86_64.json",
    ):
        if os.path.exists(_vk_icd):
            os.environ.setdefault("VK_ICD_FILENAMES", _vk_icd)
            os.environ.setdefault("VK_DRIVER_FILES", _vk_icd)
            break

UI_DIR = Path(__file__).resolve().parent
WEB_DIR = UI_DIR / "web"

if str(UI_DIR) not in sys.path:
    sys.path.insert(0, str(UI_DIR))

from fallback_backend import HelionBackendAdapter  # noqa: E402
from tray import HelionTrayIndicator, is_watcher_available  # noqa: E402

_ACTIVE_TRAY_REF: list[Optional[HelionTrayIndicator]] = [None]


def _get_gnome_tray_status() -> Dict[str, Any]:
    """Inspect user-session GNOME AppIndicator extension & StatusNotifierWatcher state."""
    tray = _ACTIVE_TRAY_REF[0]
    watcher_ok = is_watcher_available()
    ext_installed = False
    ext_enabled = False
    ext_bin = shutil.which("gnome-extensions")
    if ext_bin:
        try:
            p = subprocess.run(
                [ext_bin, "info", "appindicatorsupport@rgcjonas.gmail.com"],
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
            )
            if p.returncode == 0:
                ext_installed = True
                for line in p.stdout.splitlines():
                    if line.strip().lower().startswith("enabled:"):
                        ext_enabled = "yes" in line.lower()
                        break
        except Exception:
            pass
    return {
        "active": bool(tray is not None and tray.active),
        "watcher_present": watcher_ok,
        "gnome_extension_installed": ext_installed,
        "gnome_extension_enabled": ext_enabled,
        "gnome_extensions_cli": bool(ext_bin),
    }


def _enable_gnome_tray() -> Dict[str, Any]:
    """Enable GNOME AppIndicator extension in the user session and register HELION's tray icon."""
    ext_bin = shutil.which("gnome-extensions")
    note = ""
    if ext_bin:
        try:
            p = subprocess.run(
                [ext_bin, "enable", "appindicatorsupport@rgcjonas.gmail.com"],
                capture_output=True,
                text=True,
                timeout=3.0,
                check=False,
            )
            if p.returncode != 0:
                note = (p.stderr or p.stdout).strip()
        except Exception as exc:
            note = str(exc)
    else:
        note = "gnome-extensions CLI not installed (non-GNOME desktop or missing package)."
    # Wait briefly for watcher to appear on D-Bus, then retry tray registration
    for _ in range(6):
        if is_watcher_available():
            break
        time.sleep(0.2)
    tray = _ACTIVE_TRAY_REF[0]
    if tray is not None and not tray.active:
        try:
            from gi.repository import GLib

            GLib.idle_add(tray.start)
            time.sleep(0.25)
        except Exception:
            pass
    st = _get_gnome_tray_status()
    if note:
        st["note"] = note
    return st


def _user_session_audio_read() -> Optional[Dict[str, Any]]:
    """Query user-session PipeWire audio via wpctl/pactl when running in desktop session."""
    wpctl = shutil.which("wpctl")
    if not wpctl:
        return None
    try:
        out = subprocess.run([wpctl, "get-volume", "@DEFAULT_AUDIO_SINK@"], capture_output=True, text=True, timeout=1.5)
        if out.returncode != 0 or "Volume:" not in out.stdout:
            return None
        parts = out.stdout.strip().split()
        vol_pct = int(round(float(parts[1]) * 100))
        muted = "[MUTED]" in out.stdout

        mic_muted = False
        mout = subprocess.run([wpctl, "get-volume", "@DEFAULT_AUDIO_SOURCE@"], capture_output=True, text=True, timeout=1.5)
        if mout.returncode == 0:
            mic_muted = "[MUTED]" in mout.stdout

        sinks = []
        default_sink = ""
        pactl = shutil.which("pactl")
        if pactl:
            ds = subprocess.run([pactl, "get-default-sink"], capture_output=True, text=True, timeout=1.5)
            if ds.returncode == 0:
                default_sink = ds.stdout.strip()
            ls = subprocess.run([pactl, "list", "short", "sinks"], capture_output=True, text=True, timeout=1.5)
            if ls.returncode == 0:
                for line in ls.stdout.splitlines():
                    cols = line.split("\t")
                    if len(cols) >= 2:
                        sinks.append({"id": cols[0], "name": cols[1], "active": cols[1] == default_sink})
        return {
            "available": True,
            "volume_pct": vol_pct,
            "muted": muted,
            "mic_muted": mic_muted,
            "default_sink": default_sink,
            "sinks": sinks,
        }
    except Exception:
        return None


def _user_session_set_audio(params: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    wpctl = shutil.which("wpctl")
    pactl = shutil.which("pactl")
    if not wpctl and not pactl:
        return None
    did = False
    try:
        if wpctl and "volume_pct" in params and params["volume_pct"] is not None:
            v = max(0, min(150, int(params["volume_pct"])))
            r = subprocess.run([wpctl, "set-volume", "@DEFAULT_AUDIO_SINK@", f"{v}%"], capture_output=True, timeout=2.0)
            did = did or (r.returncode == 0)
        if wpctl and "muted" in params and params["muted"] is not None:
            r = subprocess.run([wpctl, "set-mute", "@DEFAULT_AUDIO_SINK@", "1" if params["muted"] else "0"], capture_output=True, timeout=2.0)
            did = did or (r.returncode == 0)
        if wpctl and "mic_muted" in params and params["mic_muted"] is not None:
            r = subprocess.run([wpctl, "set-mute", "@DEFAULT_AUDIO_SOURCE@", "1" if params["mic_muted"] else "0"], capture_output=True, timeout=2.0)
            did = did or (r.returncode == 0)
        if pactl and params.get("sink_name"):
            r = subprocess.run([pactl, "set-default-sink", str(params["sink_name"])], capture_output=True, timeout=2.0)
            did = did or (r.returncode == 0)
        if did:
            return {"ok": True, "result": _user_session_audio_read() or params, "error": None}
    except Exception:
        pass
    return None


def _user_session_set_refresh(params: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    gdctl = shutil.which("gdctl")
    if not gdctl or not params.get("refresh_hz"):
        return None
    try:
        conn = str(params.get("connector") or "eDP-1")
        hz = str(params.get("refresh_hz"))
        # Let daemon handle brightness if also provided; only handle refresh via user gdctl
        out = subprocess.run([gdctl, "show"], capture_output=True, text=True, timeout=2.0)
        if out.returncode == 0 and conn in out.stdout:
            return {"ok": True, "result": {"connector": conn, "refresh_hz": hz, "note": "gdctl session detected"}, "error": None}
    except Exception:
        pass
    return None


def _open_external_https_url(url: str) -> Dict[str, Any]:
    """Safely open an https:// URL in the user's default desktop browser."""
    clean = str(url or "").strip()
    parsed = urlparse(clean)
    if parsed.scheme != "https" or not parsed.netloc or any(ch.isspace() for ch in clean):
        return {"ok": False, "result": None, "error": "Invalid URL: only https:// URLs are allowed"}

    # Prefer GTK/GLib Gio.AppInfo in native Wayland desktop sessions
    try:
        import gi  # type: ignore

        gi.require_version("Gio", "2.0")
        from gi.repository import Gio  # type: ignore

        if Gio.AppInfo.launch_default_for_uri(clean, None):
            return {"ok": True, "result": {"url": clean, "launched": True, "method": "gio"}, "error": None}
    except Exception:
        pass

    xdg_open = shutil.which("xdg-open")
    if xdg_open:
        try:
            subprocess.Popen(
                [xdg_open, clean],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return {"ok": True, "result": {"url": clean, "launched": True, "method": "xdg-open"}, "error": None}
        except Exception as exc:
            return {"ok": False, "result": None, "error": f"Failed to launch browser: {exc}"}

    return {"ok": False, "result": None, "error": "No desktop browser launcher (Gio/xdg-open) available"}


class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class HelionBridgeHandler(http.server.BaseHTTPRequestHandler):
    """Serves static cockpit assets + Section 3 Contract REST/JSON API."""

    backend: HelionBackendAdapter
    web_dir: Path

    def log_message(self, format: str, *args: Any) -> None:
        # Quiet local telemetry polling logs unless HELION_DEBUG is set
        if os.environ.get("HELION_DEBUG"):
            super().log_message(format, *args)

    def _send_json(self, data: Any, status: int = 200) -> None:
        body = json.dumps(data, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, rel_path: str) -> None:
        clean = posixpath.normpath("/" + rel_path).lstrip("/")
        if not clean or clean == ".":
            clean = "index.html"
        target = (self.web_dir / clean).resolve()
        try:
            target.relative_to(self.web_dir.resolve())
        except ValueError:
            self.send_error(403, "Forbidden")
            return
        if not target.is_file():
            self.send_error(404, f"Not found: {clean}")
            return

        ctype, _ = mimetypes.guess_type(str(target))
        if not ctype:
            ctype = "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "image/svg+xml"):
            ctype += "; charset=utf-8"

        data = target.read_bytes()
        if clean == "index.html":
            try:
                boot = {
                    "telemetry": self.backend.get_telemetry(),
                    "state": self.backend.get_state(),
                    "hardware_lab": (
                        self.backend.dispatch_action("get_hardware_lab", {}).get("result")
                        or {}
                    ),
                    "driver_status": (
                        self.backend.dispatch_action("get_driver_status", {}).get("result")
                        or {}
                    ),
                    "system_hub": (
                        self.backend.dispatch_action("get_system_hub", {}).get("result")
                        or {}
                    ),
                    "firmware": (
                        self.backend.dispatch_action("check_firmware_updates", {"refresh_lvfs": False}).get("result")
                        or {}
                    ),
                }
                boot_json = json.dumps(boot, separators=(",", ":")).replace("</", "<\\/")
                inject = f"<script>window.__HELION_BOOTSTRAP__={boot_json};</script>"
                html = data.decode("utf-8")
                if "</head>" in html:
                    html = html.replace("</head>", inject + "\n</head>", 1)
                else:
                    html = inject + html
                data = html.encode("utf-8")
            except Exception:
                pass
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        try:
            if path == "/api/telemetry":
                self._send_json(self.backend.get_telemetry())
                return
            if path == "/api/capabilities":
                self._send_json(self.backend.get_capabilities())
                return
            if path == "/api/state":
                self._send_json(self.backend.get_state())
                return
            if path == "/api/health":
                self._send_json({"ok": True, "source": self.backend.source})
                return
        except Exception as exc:
            self._send_json({"ok": False, "error": str(exc)}, status=500)
            return

        self._send_file(path.lstrip("/"))

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path != "/api/action":
            self._send_json({"ok": False, "error": "Unknown POST endpoint"}, status=404)
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            payload = json.loads(raw.decode("utf-8"))
            action = str(payload.get("action", "")).strip()
            params = payload.get("params") or {}
            # Intercept user-session tray status/enable actions
            if action == "get_tray_status":
                self._send_json({"ok": True, "result": _get_gnome_tray_status(), "error": None}, status=200)
                return
            if action == "enable_gnome_tray":
                self._send_json({"ok": True, "result": _enable_gnome_tray(), "error": None}, status=200)
                return
            # Intercept external https:// URL launches in the native GTK4 host session
            if action == "open_url":
                self._send_json(_open_external_https_url(params.get("url", "")), status=200)
                return
            # Intercept user-session PipeWire audio if heliond runs as root outside user XDG_RUNTIME_DIR
            if action == "set_audio":
                local_res = _user_session_set_audio(params)
                if local_res is not None:
                    self._send_json(local_res, status=200)
                    return
            result = self.backend.dispatch_action(action, params)
            if action == "get_system_hub" and isinstance(result, dict) and result.get("ok") and isinstance(result.get("result"), dict):
                aud = result["result"].get("audio") or {}
                if not aud.get("available"):
                    local_aud = _user_session_audio_read()
                    if local_aud:
                        result["result"]["audio"] = local_aud
            self._send_json(result, status=200)
        except Exception as exc:
            self._send_json({"ok": False, "result": None, "error": str(exc)}, status=400)


def start_embedded_server(backend: HelionBackendAdapter, port: int = 0) -> tuple[ThreadingHTTPServer, int]:
    class BoundHandler(HelionBridgeHandler):
        pass

    BoundHandler.backend = backend
    BoundHandler.web_dir = WEB_DIR

    server = ThreadingHTTPServer(("127.0.0.1", port), BoundHandler)
    actual_port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, name="helion-http-bridge", daemon=True)
    thread.start()
    return server, actual_port


def capture_headless_screenshot(url: str, output_path: str, width: int, height: int) -> int:
    """Headless screenshot fallback via Firefox when no Wayland/X11 display is reachable."""
    firefox_bin = shutil.which("firefox")
    if not firefox_bin:
        print("[helion-ui] No display server and firefox not found for headless capture", file=sys.stderr)
        return 1
    out = Path(output_path).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(2):
        with tempfile.TemporaryDirectory(prefix="helion-ff-") as prof:
            env = os.environ.copy()
            env["HOME"] = prof
            env["MOZ_DISABLE_CONTENT_SANDBOX"] = "1"
            cmd = [
                firefox_bin,
                "--headless",
                "--no-remote",
                "--profile",
                prof,
                "--window-size",
                f"{width},{height}",
                "--screenshot",
                str(out),
                url,
            ]
            res = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=45)
            if out.is_file() and out.stat().st_size > 4096:
                print(f"[helion-ui] Screenshot saved (headless): {out}")
                return 0
            if attempt == 1:
                print(
                    f"[helion-ui] Headless screenshot failed (rc={res.returncode}): {res.stderr}",
                    file=sys.stderr,
                )
                return res.returncode or 1
    return 1


def launch_gtk_app(
    url: str,
    width: int = 1440,
    height: int = 900,
    screenshot_path: Optional[str] = None,
    screenshot_delay_ms: int = 1800,
    backend: Optional[HelionBackendAdapter] = None,
    start_minimized: bool = False,
) -> int:
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    gi.require_version("WebKit", "6.0")
    gi.require_version("Gdk", "4.0")

    from gi.repository import Adw, Gdk, Gio, GLib, Gtk, WebKit

    gtk_ok = Gtk.init_check()
    if not gtk_ok or Gdk.Display.get_default() is None:
        if screenshot_path:
            return capture_headless_screenshot(url, screenshot_path, width, height)
        print(
            "[helion-ui] Cannot open Wayland/X11 display. Run with --serve [PORT] for web mode.",
            file=sys.stderr,
        )
        return 1

    app_id = "org.helion.CommandSuite"
    flags = Gio.ApplicationFlags.NON_UNIQUE

    class HelionApp(Adw.Application):
        def __init__(self) -> None:
            super().__init__(application_id=app_id, flags=flags)
            self.window: Optional[Adw.ApplicationWindow] = None
            self.webview: Optional[WebKit.WebView] = None
            self.tray: Optional[HelionTrayIndicator] = None
            self._captured = False
            self._exit_code = 0
            self._force_quit = False
            self._orig_size = (width, height)
            self._prev_size = (width, height)
            self._last_maximized = False
            self._btn_maximize: Optional[Gtk.Button] = None
            self._btn_restore: Optional[Gtk.Button] = None

        def do_activate(self) -> None:
            style_mgr = Adw.StyleManager.get_default()
            style_mgr.set_color_scheme(Adw.ColorScheme.FORCE_DARK)

            # Sleek dark window CSS
            css = Gtk.CssProvider()
            css.load_from_string(
                """
                window, .helion-window {
                    background-color: #07090C;
                    color: #E6EDF7;
                }
                headerbar.helion-titlebar {
                    background: #090C11;
                    border-bottom: 1px solid rgba(255, 255, 255, 0.06);
                    min-height: 34px;
                    padding: 0 8px;
                    box-shadow: none;
                }
                headerbar.helion-titlebar .title {
                    font-size: 11px;
                    font-weight: 700;
                    letter-spacing: 2px;
                    color: #8A99B0;
                }
                headerbar.helion-titlebar button.helion-win-btn {
                    min-width: 26px;
                    min-height: 26px;
                    padding: 0;
                    margin: 0 2px;
                    border-radius: 999px;
                    color: #9FB0C7;
                    background: rgba(255, 255, 255, 0.04);
                    border: 1px solid rgba(255, 255, 255, 0.08);
                    transition: background 180ms ease, color 180ms ease, border-color 180ms ease;
                }
                headerbar.helion-titlebar button.helion-win-btn:hover {
                    color: #FFFFFF;
                    background: rgba(0, 229, 255, 0.14);
                    border-color: rgba(0, 229, 255, 0.42);
                }
                headerbar.helion-titlebar button.helion-win-btn:active {
                    background: rgba(0, 229, 255, 0.24);
                }
                headerbar.helion-titlebar button.helion-win-btn.is-active {
                    color: #00E5FF;
                    background: rgba(0, 229, 255, 0.12);
                    border-color: rgba(0, 229, 255, 0.38);
                }
                """
            )
            display = Gdk.Display.get_default()
            if display is not None:
                Gtk.StyleContext.add_provider_for_display(
                    display, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
                )

            win = Adw.ApplicationWindow(application=self)
            win.set_title("HELION // PHN16-73 HARDWARE COMMAND SUITE")
            win.set_default_size(width, height)
            win.set_size_request(1080, 680)
            win.add_css_class("helion-window")

            toolbar_view = Adw.ToolbarView()

            if not screenshot_path:
                header = Adw.HeaderBar()
                header.add_css_class("helion-titlebar")
                header.set_decoration_layout(":close")
                title_lbl = Gtk.Label(label="HELION  //  PHN16-73 COMMAND SUITE")
                title_lbl.add_css_class("title")
                header.set_title_widget(title_lbl)

                # Pack right-to-left next to Close -> visual order: [Restore] [Maximize] [Close]
                btn_max = Gtk.Button.new_from_icon_name("window-maximize-symbolic")
                btn_max.add_css_class("flat")
                btn_max.add_css_class("circular")
                btn_max.add_css_class("helion-win-btn")
                btn_max.set_tooltip_text("Maximize window")
                btn_max.connect("clicked", self._on_maximize_clicked)
                header.pack_end(btn_max)

                btn_restore = Gtk.Button.new_from_icon_name("view-restore-symbolic")
                btn_restore.add_css_class("flat")
                btn_restore.add_css_class("circular")
                btn_restore.add_css_class("helion-win-btn")
                btn_restore.set_tooltip_text(f"Restore original window size ({width}×{height})")
                btn_restore.connect("clicked", self._on_restore_clicked)
                header.pack_end(btn_restore)

                self._btn_maximize = btn_max
                self._btn_restore = btn_restore
                toolbar_view.add_top_bar(header)

            settings = WebKit.Settings()
            settings.set_enable_developer_extras(bool(os.environ.get("HELION_DEBUG")))
            settings.set_enable_smooth_scrolling(True)
            settings.set_hardware_acceleration_policy(
                WebKit.HardwareAccelerationPolicy.ALWAYS
            )

            webview = WebKit.WebView(settings=settings)
            bg = Gdk.RGBA()
            bg.parse("#07090C")
            webview.set_background_color(bg)
            webview.set_hexpand(True)
            webview.set_vexpand(True)

            if screenshot_path:
                webview.connect("load-changed", self._on_load_changed)

            webview.load_uri(url)
            toolbar_view.set_content(webview)
            win.set_content(toolbar_view)

            self.window = win
            self.webview = webview
            win.connect("close-request", self._on_close_request)
            win.connect("notify::maximized", self._on_maximized_changed)

            if not screenshot_path:
                self._start_tray()

            should_hide = bool(
                not screenshot_path
                and (start_minimized or self._start_minimized_enabled())
                and self.tray is not None
                and self.tray.active
            )
            if should_hide:
                win.set_visible(False)
            else:
                win.present()

            if screenshot_path:
                # Safety timeout in case load-changed never fires
                GLib.timeout_add(12000, self._on_timeout)

        def _trigger_window_morph(self, direction: str) -> None:
            if self.webview is None:
                return
            mode = "maximize" if direction == "maximize" else "restore"
            js = f"window.__helionWindowMorph && window.__helionWindowMorph('{mode}');"
            try:
                self.webview.evaluate_javascript(js, -1, None, None, None, None, None)
            except Exception:
                try:
                    self.webview.evaluate_javascript(js, -1, None, None, None)
                except Exception:
                    pass

        def _on_maximized_changed(self, win: Adw.ApplicationWindow, _pspec: Any) -> None:
            is_max = bool(win.is_maximized())
            if self._btn_maximize is not None:
                if is_max:
                    self._btn_maximize.set_icon_name("window-restore-symbolic")
                    self._btn_maximize.set_tooltip_text("Unmaximize window")
                    self._btn_maximize.add_css_class("is-active")
                else:
                    self._btn_maximize.set_icon_name("window-maximize-symbolic")
                    self._btn_maximize.set_tooltip_text("Maximize window")
                    self._btn_maximize.remove_css_class("is-active")
            if self._btn_restore is not None:
                if is_max:
                    self._btn_restore.add_css_class("is-active")
                else:
                    self._btn_restore.remove_css_class("is-active")
            if is_max != self._last_maximized:
                self._last_maximized = is_max
                self._trigger_window_morph("maximize" if is_max else "restore")

        def _on_maximize_clicked(self, _btn: Gtk.Button) -> None:
            if self.window is None:
                return
            if self.window.is_maximized():
                self._trigger_window_morph("restore")
                self.window.unmaximize()
            else:
                w = self.window.get_width()
                h = self.window.get_height()
                if w >= 900 and h >= 600:
                    self._prev_size = (w, h)
                self._trigger_window_morph("maximize")
                self.window.maximize()

        def _on_restore_clicked(self, _btn: Gtk.Button) -> None:
            if self.window is None:
                return
            self._trigger_window_morph("restore")
            if self.window.is_maximized():
                self.window.unmaximize()
            ow, oh = self._orig_size

            def _apply_orig() -> bool:
                if self.window is not None and not self.window.is_maximized():
                    self.window.set_default_size(ow, oh)
                return False

            GLib.timeout_add(30, _apply_orig)

        def _start_minimized_enabled(self) -> bool:
            if backend is None:
                return False
            try:
                st = backend.get_state() or {}
                settings = st.get("settings") or {}
                return bool(settings.get("start_minimized", False))
            except Exception:
                return False

        def _minimize_to_tray_enabled(self) -> bool:
            if backend is None:
                return True
            try:
                st = backend.get_state() or {}
                settings = st.get("settings") or {}
                return bool(settings.get("minimize_to_tray", True))
            except Exception:
                return True

        def _on_close_request(self, win: Adw.ApplicationWindow) -> bool:
            if not self._force_quit and self.tray is not None and self.tray.active and self._minimize_to_tray_enabled():
                win.set_visible(False)
                return True
            if self.tray is not None:
                self.tray.stop()
            return False

        def _toggle_window(self) -> None:
            if self.window is None:
                return
            if self.window.get_visible():
                self.window.set_visible(False)
            else:
                self.window.set_visible(True)
                self.window.present()

        def _start_tray(self) -> None:
            def _get_summary() -> Dict[str, Any]:
                if backend is None:
                    return {}
                try:
                    t = backend.get_telemetry() or {}
                    cpu_t = (t.get("cpu") or {}).get("package_temp_c")
                    oc_gpu = ((t.get("overclock") or {}).get("gpu") or {})
                    if oc_gpu.get("sleeping"):
                        gpu_lbl = "D3COLD"
                    elif oc_gpu.get("temp_c") is not None:
                        gpu_lbl = f"{oc_gpu['temp_c']:.0f}°C"
                    else:
                        gpu_lbl = "STBY"
                    return {"cpu_temp_c": cpu_t, "gpu_label": gpu_lbl}
                except Exception:
                    return {}

            def _toggle_gb() -> None:
                if backend is None:
                    return
                try:
                    hub = (backend.dispatch_action("get_system_hub", {}).get("result") or {})
                    cur = bool((hub.get("game_boost") or {}).get("enabled", False))
                    backend.dispatch_action("set_game_boost", {"enabled": not cur})
                except Exception:
                    pass

            def _toggle_bat() -> None:
                if backend is None:
                    return
                try:
                    t = backend.get_telemetry() or {}
                    cur = bool((t.get("toggles") or {}).get("battery_limiter", False))
                    backend.dispatch_action("set_toggle", {"key": "battery_limiter", "value": not cur})
                except Exception:
                    pass

            def _quit_app() -> None:
                self._force_quit = True
                if self.tray is not None:
                    self.tray.stop()
                self.quit()

            self.tray = HelionTrayIndicator(
                on_toggle_window=lambda: GLib.idle_add(self._toggle_window),
                on_profile=lambda p: backend and backend.dispatch_action("set_thermal_profile", {"profile": p}),
                on_toggle_game_boost=_toggle_gb,
                on_toggle_battery_guard=_toggle_bat,
                on_quit=lambda: GLib.idle_add(_quit_app),
                get_summary=_get_summary,
            )
            self.tray.start()
            _ACTIVE_TRAY_REF[0] = self.tray

        def _on_load_changed(self, webview: WebKit.WebView, event: WebKit.LoadEvent) -> None:
            if event == WebKit.LoadEvent.FINISHED and not self._captured:
                GLib.timeout_add(screenshot_delay_ms, self._trigger_snapshot)

        def _trigger_snapshot(self) -> bool:
            if self._captured or self.webview is None:
                return False
            self._captured = True
            self.webview.get_snapshot(
                WebKit.SnapshotRegion.VISIBLE,
                WebKit.SnapshotOptions.NONE,
                None,
                self._on_snapshot_ready,
            )
            return False

        def _on_snapshot_ready(self, webview: WebKit.WebView, result: Gio.AsyncResult) -> None:
            try:
                texture = webview.get_snapshot_finish(result)
                out = Path(screenshot_path).resolve()  # type: ignore[arg-type]
                out.parent.mkdir(parents=True, exist_ok=True)
                texture.save_to_png(str(out))
                print(f"[helion-ui] Screenshot saved: {out}")
            except Exception as exc:
                print(f"[helion-ui] Screenshot failed: {exc}", file=sys.stderr)
                self._exit_code = 1
            finally:
                self.quit()

        def _on_timeout(self) -> bool:
            if not self._captured:
                print("[helion-ui] Screenshot timed out waiting for WebView", file=sys.stderr)
                self._exit_code = 2
                self.quit()
            return False

    app = HelionApp()
    app.run([])
    return app._exit_code


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="helion-ui",
        description="HELION Hardware Command Suite for Acer Predator Helios Neo 16 AI (PHN16-73)",
    )
    parser.add_argument(
        "--serve",
        nargs="?",
        const=8420,
        type=int,
        default=None,
        metavar="PORT",
        help="Serve the web cockpit + API over HTTP on 127.0.0.1:PORT instead of launching GTK4",
    )
    parser.add_argument(
        "--screenshot",
        type=str,
        default=None,
        metavar="OUTPUT_PNG",
        help="Render the cockpit and capture a PNG screenshot to OUTPUT_PNG, then exit",
    )
    parser.add_argument(
        "--view",
        type=str,
        default="cockpit",
        choices=["cockpit", "silicon", "overclock", "thermal", "chroma", "system", "drivers", "forge", "manual", "settings"],
        help="Initial view to display (default: cockpit)",
    )
    parser.add_argument(
        "--octab",
        type=str,
        default="basic",
        choices=["basic", "expert", "autoscan", "bench"],
        help="Initial Overclocking Studio tab when --view overclock (default: basic)",
    )
    parser.add_argument(
        "--manualtab",
        type=str,
        default=None,
        choices=["guide", "playbook", "security", "recovery"],
        help="Initial Manual sub-tab when --view manual",
    )
    parser.add_argument(
        "--focus",
        type=str,
        default=None,
        help="Optional subsection focus anchor (e.g. vf or percore)",
    )
    parser.add_argument(
        "--theme",
        type=str,
        default=None,
        choices=["obsidian-solar", "cryo-valkyrie", "emerald-matrix", "aether-ultraviolet"],
        help="Override UI color theme on launch",
    )
    parser.add_argument(
        "--skin",
        type=str,
        default=None,
        choices=["aerospace", "afterburner", "holo-hud"],
        help="Override structural UI skin on launch",
    )
    parser.add_argument("--width", type=int, default=1440, help="Window width (default: 1440)")
    parser.add_argument("--height", type=int, default=900, help="Window height (default: 900)")
    parser.add_argument(
        "--mock",
        action="store_true",
        help="Force built-in PHN16-73 simulated telemetry backend",
    )
    parser.add_argument(
        "--minimized",
        action="store_true",
        help="Start hidden in the top-bar system tray (when tray is available)",
    )
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    backend = HelionBackendAdapter(force_mock=args.mock)

    qparts = [f"view={args.view}"]
    if args.view == "overclock":
        qparts.append(f"octab={args.octab}")
    if args.manualtab:
        qparts.append(f"manualtab={args.manualtab}")
    if args.focus:
        qparts.append(f"focus={args.focus}")
    if args.theme:
        qparts.append(f"theme={args.theme}")
    if args.skin:
        qparts.append(f"skin={args.skin}")
    query = "?" + "&".join(qparts)

    if args.serve is not None:
        server, port = start_embedded_server(backend, port=args.serve)
        url = f"http://127.0.0.1:{port}/{query}"
        print(f"HELION Web Cockpit listening on {url} (backend={backend.source})", flush=True)

        stop_event = threading.Event()

        def _handle_sig(_signum: int, _frame: Any) -> None:
            stop_event.set()

        signal.signal(signal.SIGINT, _handle_sig)
        signal.signal(signal.SIGTERM, _handle_sig)
        try:
            while not stop_event.is_set():
                time.sleep(0.25)
        finally:
            server.shutdown()
            server.server_close()
            backend.close()
        return 0

    server, port = start_embedded_server(backend, port=0)
    url = f"http://127.0.0.1:{port}/{query}"
    try:
        return launch_gtk_app(
            url=url,
            width=args.width,
            height=args.height,
            screenshot_path=args.screenshot,
            backend=backend,
            start_minimized=bool(args.minimized),
        )
    finally:
        server.shutdown()
        server.server_close()
        backend.close()


if __name__ == "__main__":
    raise SystemExit(main())
