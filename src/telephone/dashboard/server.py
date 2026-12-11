"""Small localhost HTTP server used by the coordinator and dashboard command."""

from __future__ import annotations

import hmac
import json
import secrets
from collections.abc import Callable
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import RLock, Thread
from typing import Any

from telephone.errors import ConfigurationError, LifecycleError, NetworkError
from telephone.logging_config import get_logger
from telephone.resources import read_text

LOGGER = get_logger(__name__)
StatusProvider = Callable[[], dict[str, Any]]
SettingsProvider = Callable[[], dict[str, Any]]
SettingsUpdater = Callable[[object], dict[str, Any]]


class _ThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _handler_type(
    index_html: str,
    status_provider: StatusProvider,
    settings_provider: SettingsProvider | None,
    settings_updater: SettingsUpdater | None,
    admin_token: str,
):
    class DashboardHandler(BaseHTTPRequestHandler):
        server_version = "TelephoneDashboard/0.1"

        def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            path = self.path.partition("?")[0]
            if path == "/":
                self._send(HTTPStatus.OK, index_html.encode("utf-8"), "text/html; charset=utf-8")
                return
            if path == "/api/status":
                payload = json.dumps(status_provider(), sort_keys=True).encode("utf-8")
                self._send(HTTPStatus.OK, payload, "application/json")
                return
            if path == "/api/settings" and settings_provider is not None:
                payload = json.dumps(settings_provider(), sort_keys=True).encode("utf-8")
                self._send(HTTPStatus.OK, payload, "application/json")
                return
            if path == "/healthz":
                self._send(HTTPStatus.OK, b"ok\n", "text/plain; charset=utf-8")
                return
            self._send(HTTPStatus.NOT_FOUND, b"not found\n", "text/plain; charset=utf-8")

        def do_PUT(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            path = self.path.partition("?")[0]
            if path != "/api/settings" or settings_updater is None:
                self._send(HTTPStatus.NOT_FOUND, b"not found\n", "text/plain; charset=utf-8")
                return
            supplied = self.headers.get("X-Telephone-CSRF", "")
            if not hmac.compare_digest(supplied, admin_token):
                self._send(HTTPStatus.FORBIDDEN, b"forbidden\n", "text/plain; charset=utf-8")
                return
            content_type = self.headers.get_content_type()
            content_length = self.headers.get("Content-Length")
            if content_type != "application/json" or content_length is None:
                self._send(HTTPStatus.BAD_REQUEST, b"JSON required\n", "text/plain; charset=utf-8")
                return
            try:
                length = int(content_length)
            except ValueError:
                length = -1
            if not 0 <= length <= 64 * 1024:
                self._send(HTTPStatus.BAD_REQUEST, b"invalid length\n", "text/plain; charset=utf-8")
                return
            try:
                request = json.loads(self.rfile.read(length))
                result = settings_updater(request)
            except (json.JSONDecodeError, ConfigurationError) as error:
                message = (
                    error.message if isinstance(error, ConfigurationError) else "Invalid settings JSON."
                )
                payload = json.dumps({"error": message[:512]}).encode("utf-8")
                self._send(HTTPStatus.BAD_REQUEST, payload, "application/json")
                return
            payload = json.dumps(result, sort_keys=True).encode("utf-8")
            self._send(HTTPStatus.OK, payload, "application/json")

        def _send(self, status: HTTPStatus, payload: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'unsafe-inline'")
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: object) -> None:
            LOGGER.debug("dashboard: " + format, *args)

    return DashboardHandler


class DashboardServer:
    def __init__(
        self,
        host: str,
        port: int,
        status_provider: StatusProvider,
        *,
        settings_provider: SettingsProvider | None = None,
        settings_updater: SettingsUpdater | None = None,
    ):
        if (settings_provider is None) != (settings_updater is None):
            raise ValueError("Dashboard settings provider and updater must be configured together.")
        self.host = host
        self.port = port
        self._status_provider = status_provider
        self._settings_provider = settings_provider
        self._settings_updater = settings_updater
        self._admin_token: str | None = None
        self._lock = RLock()
        self._server: _ThreadingHTTPServer | None = None
        self._thread: Thread | None = None

    @property
    def running(self) -> bool:
        with self._lock:
            return self._server is not None

    @property
    def bound_port(self) -> int:
        with self._lock:
            if self._server is None:
                raise LifecycleError("Dashboard has not been started.")
            return int(self._server.server_address[1])

    @property
    def url(self) -> str:
        host = "127.0.0.1" if self.host == "localhost" else self.host
        return f"http://{host}:{self.bound_port}/"

    def start(self) -> None:
        with self._lock:
            if self._server is not None:
                return
            admin_token = secrets.token_urlsafe(32)
            index_html = read_text("telephone.dashboard.static", "index.html").replace(
                "__TELEPHONE_CSRF_TOKEN__",
                admin_token,
            )
            handler = _handler_type(
                index_html,
                self._status_provider,
                self._settings_provider,
                self._settings_updater,
                admin_token,
            )
            try:
                server = _ThreadingHTTPServer((self.host, self.port), handler)
            except OSError as error:
                raise NetworkError(
                    f"Could not start the localhost dashboard on {self.host}:{self.port}.",
                    hint=(
                        "Close the process using that port or change dashboard.port in the PC configuration."
                    ),
                ) from error
            thread = Thread(target=server.serve_forever, name="telephone-dashboard", daemon=True)
            self._server = server
            self._thread = thread
            self._admin_token = admin_token
            thread.start()

    def stop(self) -> None:
        with self._lock:
            server = self._server
            thread = self._thread
            self._server = None
            self._thread = None
            self._admin_token = None
        if server is None:
            return
        server.shutdown()
        server.server_close()
        if thread is not None:
            thread.join(timeout=3.0)
            if thread.is_alive():
                raise LifecycleError("Dashboard worker did not stop within 3 seconds.")

    def __enter__(self) -> DashboardServer:
        self.start()
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.stop()
