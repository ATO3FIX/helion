"""Pure-stdlib HTTP/JSON local server (127.0.0.1) + Unix Domain Socket JSON-RPC daemon."""

from __future__ import annotations

import json
import os
import secrets
import signal
import socket
import socketserver
import sys
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional

from . import __version__
from .controller import HelionController, SYSTEM_SOCKET_PATH, default_user_socket_path
from .sysfs_utils import is_privileged


class _HelionHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        controller: HelionController,
        auth_token: Optional[str] = None,
    ) -> None:
        self.controller = controller
        self.auth_token = auth_token
        super().__init__(server_address, _HelionHTTPHandler)


class _HelionHTTPHandler(BaseHTTPRequestHandler):
    server: _HelionHTTPServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Quiet by default unless HELION_DEBUG=1
        if os.environ.get("HELION_DEBUG"):
            sys.stderr.write(f"[heliond-http] {self.address_string()} - {format % args}\n")

    def _send_json(self, payload: Dict[str, Any], status: int = HTTPStatus.OK) -> None:
        body = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "http://127.0.0.1")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Helion-Token")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()
        self.wfile.write(body)

    def _check_auth(self) -> bool:
        expected = self.server.auth_token
        if not expected:
            return True
        provided = self.headers.get("X-Helion-Token", "")
        if secrets.compare_digest(provided, expected):
            return True
        self._send_json({"ok": False, "error": "Unauthorized: missing or invalid X-Helion-Token"}, HTTPStatus.UNAUTHORIZED)
        return False

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_header("Access-Control-Allow-Origin", "http://127.0.0.1")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Helion-Token")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/api/health":
            self._send_json({"ok": True, "version": __version__, "privileged": is_privileged()})
            return
        if not self._check_auth():
            return
        if path == "/api/telemetry":
            self._send_json(self.server.controller.get_telemetry())
            return
        if path == "/api/capabilities":
            self._send_json(self.server.controller.get_capabilities())
            return
        if path == "/api/state":
            self._send_json(self.server.controller.get_state())
            return
        self._send_json({"ok": False, "error": f"Unknown endpoint: {path}"}, HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if not self._check_auth():
            return
        if path != "/api/action":
            self._send_json({"ok": False, "error": f"Unknown endpoint: {path}"}, HTTPStatus.NOT_FOUND)
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json({"ok": False, "error": "Invalid Content-Length"}, HTTPStatus.BAD_REQUEST)
            return
        if length <= 0 or length > 2 * 1024 * 1024:
            self._send_json({"ok": False, "error": "Request body missing or exceeds 2MB"}, HTTPStatus.BAD_REQUEST)
            return

        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._send_json({"ok": False, "error": f"Malformed JSON: {exc}"}, HTTPStatus.BAD_REQUEST)
            return

        if not isinstance(data, dict) or not data.get("action"):
            self._send_json({"ok": False, "error": "Missing required 'action' field"}, HTTPStatus.BAD_REQUEST)
            return

        result = self.server.controller.dispatch_action(str(data["action"]), data.get("params"))
        status = HTTPStatus.OK if result.get("ok") else HTTPStatus.BAD_REQUEST
        self._send_json(result, status)


class _UnixRPCServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, socket_path: str, controller: HelionController) -> None:
        self.controller = controller
        super().__init__(socket_path, _UnixRPCHandler)


class _UnixRPCHandler(socketserver.StreamRequestHandler):
    server: _UnixRPCServer

    def handle(self) -> None:
        line = self.rfile.readline(2 * 1024 * 1024)
        if not line:
            return
        try:
            req = json.loads(line.decode("utf-8"))
            method = str(req.get("method", ""))
            params = req.get("params") or {}
            ctrl = self.server.controller
            if method == "get_telemetry":
                resp: Dict[str, Any] = {"ok": True, "data": ctrl.get_telemetry()}
            elif method == "get_capabilities":
                resp = {"ok": True, "data": ctrl.get_capabilities()}
            elif method == "get_state":
                resp = {"ok": True, "data": ctrl.get_state()}
            elif method == "dispatch_action":
                resp = ctrl.dispatch_action(str(params.get("action", "")), params.get("params"))
            else:
                resp = {"ok": False, "error": f"Unknown RPC method: {method}"}
        except Exception as exc:
            resp = {"ok": False, "error": str(exc)}

        out = (json.dumps(resp, separators=(",", ":")) + "\n").encode("utf-8")
        try:
            self.wfile.write(out)
            self.wfile.flush()
        except OSError:
            pass


class HelionDaemonServer:
    """Coordinates HTTP/JSON (127.0.0.1) and Unix socket JSON-RPC transports for HelionController."""

    def __init__(
        self,
        controller: Optional[HelionController] = None,
        *,
        host: str = "127.0.0.1",
        port: int = 7854,
        enable_http: bool = True,
        socket_path: Optional[str] = None,
        enable_socket: bool = True,
        require_token: bool = False,
        auth_token: Optional[str] = None,
    ) -> None:
        # Strictly enforce loopback binding for security
        if host not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError(f"heliond HTTP server must bind to loopback only (got {host!r})")
        self.controller = controller or HelionController()
        self._owns_controller = controller is None
        self.host = "127.0.0.1" if host == "localhost" else host
        self.port = int(port)
        self.enable_http = enable_http
        self.enable_socket = enable_socket
        self.socket_path = socket_path or (SYSTEM_SOCKET_PATH if is_privileged() else default_user_socket_path())
        self.auth_token: Optional[str] = auth_token or (secrets.token_urlsafe(24) if require_token else None)

        self._http_server: Optional[_HelionHTTPServer] = None
        self._http_thread: Optional[threading.Thread] = None
        self._unix_server: Optional[_UnixRPCServer] = None
        self._unix_thread: Optional[threading.Thread] = None

    def start(self) -> Dict[str, Any]:
        info: Dict[str, Any] = {"version": __version__, "privileged": is_privileged()}

        if self.enable_socket:
            sp = Path(self.socket_path)
            sp.parent.mkdir(parents=True, exist_ok=True)
            if sp.exists():
                try:
                    sp.unlink()
                except OSError:
                    pass
            self._unix_server = _UnixRPCServer(str(sp), self.controller)
            try:
                # Allow local desktop users to talk to privileged heliond socket (0o666 or group-writable)
                os.chmod(sp, 0o666 if is_privileged() else 0o600)
            except OSError:
                pass
            self._unix_thread = threading.Thread(
                target=self._unix_server.serve_forever,
                name="heliond-unix",
                daemon=True,
            )
            self._unix_thread.start()
            info["socket"] = str(sp)

        if self.enable_http:
            self._http_server = _HelionHTTPServer((self.host, self.port), self.controller, auth_token=self.auth_token)
            actual_port = int(self._http_server.server_address[1])
            self.port = actual_port
            self._http_thread = threading.Thread(
                target=self._http_server.serve_forever,
                name="heliond-http",
                daemon=True,
            )
            self._http_thread.start()
            info["http"] = f"http://{self.host}:{actual_port}"
            if self.auth_token:
                info["auth_token"] = self.auth_token

        return info

    def stop(self) -> None:
        if self._http_server is not None:
            self._http_server.shutdown()
            self._http_server.server_close()
            self._http_server = None
        if self._unix_server is not None:
            self._unix_server.shutdown()
            self._unix_server.server_close()
            self._unix_server = None
            try:
                if os.path.exists(self.socket_path):
                    os.unlink(self.socket_path)
            except OSError:
                pass
        if self._owns_controller:
            self.controller.close()

    def serve_forever(self) -> None:
        info = self.start()
        stop_event = threading.Event()

        def _handle_sig(_signum: int, _frame: Any) -> None:
            stop_event.set()

        signal.signal(signal.SIGTERM, _handle_sig)
        signal.signal(signal.SIGINT, _handle_sig)

        print(f"heliond v{__version__} listening:", flush=True)
        if "http" in info:
            print(f"  HTTP API:    {info['http']}", flush=True)
        if "socket" in info:
            print(f"  Unix Socket: {info['socket']}", flush=True)
        if "auth_token" in info:
            print(f"  Auth Token:  {info['auth_token']}", flush=True)

        try:
            while not stop_event.is_set():
                stop_event.wait(0.5)
        finally:
            self.stop()
