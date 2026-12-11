"""Pinned-WSS native app control server."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from threading import Event, RLock, Thread
from typing import Any, Protocol

from aiohttp import WSMsgType, web

from telephone.coordinator.session_config import SessionMode
from telephone.errors import (
    AuthenticationError,
    LifecycleError,
    PairingError,
    ProtocolError,
    RecordingError,
    RequestValidationError,
    TelephoneError,
    TransportError,
)
from telephone.logging_config import get_logger
from telephone.protocol.constants import PROTOCOL_VERSION
from telephone.protocol.messages import SessionStarted
from telephone.protocol.native_commands import (
    CommandDisposition,
    NativeCommandLedger,
    NativeCommandRequest,
)
from telephone.protocol.native_control import (
    NativePairingQr,
    validate_client_id,
    validate_request_id,
)
from telephone.protocol.pairing import PairingCredential, PairingOffer
from telephone.transports.network import format_endpoint_host
from telephone.transports.tls_identity import EphemeralTlsIdentity

LOGGER = get_logger(__name__)


class NativeControlBackend(Protocol):
    def pair_app(
        self,
        *,
        pairing_session_id: str,
        secret: str,
        client_id: str,
    ) -> PairingCredential: ...

    def authenticate_app(self, credential: str, *, client_id: str) -> PairingCredential: ...

    def runtime_catalog(self, credential: str) -> dict[str, Any]: ...

    def start_app_session(self, credential: str, payload: object) -> SessionStarted: ...

    def clear_app_emergency_stop(self, credential: str, *, session_id: str) -> None: ...

    def configure_app_cameras(
        self,
        credential: str,
        *,
        session_id: str,
        camera_ids: tuple[str, ...],
        adjust_on_pc: bool,
    ) -> dict[str, Any]: ...

    def execute_app_recording_command(
        self,
        credential: str,
        *,
        session_id: str,
        command: str,
        client_id: str,
        command_seq: int,
    ) -> dict[str, Any]: ...

    def stop_app_session(self, credential: str, *, session_id: str) -> None: ...

    def status(self) -> dict[str, Any]: ...


@dataclass(frozen=True)
class NativeControlServerConfig:
    bind_host: str = "0.0.0.0"
    bind_port: int = 0
    advertised_host: str = "127.0.0.1"
    authentication_timeout_s: float = 5.0
    max_message_bytes: int = 64 * 1024
    udp_packet_timeout_ms: int = 200
    status_poll_interval_s: float = 0.1

    def __post_init__(self) -> None:
        if not self.bind_host:
            raise ValueError("Native control bind_host must be non-empty.")
        if isinstance(self.bind_port, bool) or not 0 <= self.bind_port <= 65535:
            raise ValueError("Native control bind_port must be within [0, 65535].")
        if self.advertised_host in {"", "0.0.0.0", "::", "localhost"}:
            raise ValueError("Native control advertised_host must be routable.")
        if self.authentication_timeout_s <= 0:
            raise ValueError("Native control authentication timeout must be positive.")
        if self.max_message_bytes < 4096:
            raise ValueError("Native control max_message_bytes must be at least 4096.")
        if not 1 <= self.udp_packet_timeout_ms <= 10000:
            raise ValueError("Native UDP packet timeout must be within [1, 10000] ms.")
        if not 0.02 <= self.status_poll_interval_s <= 5.0:
            raise ValueError("Native status poll interval must be within [0.02, 5.0] seconds.")


@dataclass(frozen=True)
class NativeControlMetrics:
    connected: bool
    authenticated: bool
    messages_received: int
    messages_sent: int
    rejected_connections: int
    malformed_messages: int
    authentication_failures: int


@dataclass
class _ConnectionIdentity:
    credential: str | None = None
    client_id: str | None = None
    pairing_session_id: str | None = None
    status_ready: bool = False
    last_status_signature: str | None = None

    @property
    def authenticated(self) -> bool:
        return self.credential is not None and self.client_id is not None


class NativeControlServer:
    def __init__(
        self,
        *,
        backend: NativeControlBackend,
        config: NativeControlServerConfig | None = None,
        clock_ns=time.monotonic_ns,
    ) -> None:
        self.backend = backend
        self.config = NativeControlServerConfig() if config is None else config
        self._clock_ns = clock_ns
        self._lock = RLock()
        self._ready = Event()
        self._thread: Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._runner: web.AppRunner | None = None
        self._send_lock: asyncio.Lock | None = None
        self._command_execution_lock: asyncio.Lock | None = None
        self._command_tasks: set[asyncio.Task[None]] = set()
        self._websocket: web.WebSocketResponse | None = None
        self._identity: _ConnectionIdentity | None = None
        self._tls: EphemeralTlsIdentity | None = None
        self._bound_port: int | None = None
        self._startup_error: BaseException | None = None
        self._worker_error: BaseException | None = None
        self._status_sequence = 0
        self._messages_received = 0
        self._messages_sent = 0
        self._rejected_connections = 0
        self._malformed_messages = 0
        self._authentication_failures = 0
        self._command_ledger = NativeCommandLedger()
        self._last_active_status: dict[str, Any] | None = None
        self._finalization_state = "NOT_REQUESTED"
        self._finalization_error: str | None = None
        self._finalization_session_id: str | None = None

    @property
    def running(self) -> bool:
        with self._lock:
            return self._thread is not None

    @property
    def bound_address(self) -> tuple[str, int]:
        with self._lock:
            if self._bound_port is None:
                raise TransportError("Native control server has not started.")
            return self.config.bind_host, self._bound_port

    @property
    def endpoint(self) -> str:
        _, port = self.bound_address
        host = format_endpoint_host(self.config.advertised_host)
        return f"wss://{host}:{port}/v1/control"

    @property
    def certificate_sha256(self) -> str:
        with self._lock:
            if self._tls is None:
                raise TransportError("Native control TLS identity is not available.")
            return self._tls.certificate_sha256

    def pairing_qr(self, offer: PairingOffer) -> NativePairingQr:
        return NativePairingQr.from_offer(
            offer,
            endpoint=self.endpoint,
            certificate_sha256=self.certificate_sha256,
        )

    def start(self) -> None:
        with self._lock:
            if self._thread is not None:
                return
            self._command_ledger = NativeCommandLedger()
            self._last_active_status = None
            self._finalization_state = "NOT_REQUESTED"
            self._finalization_error = None
            self._finalization_session_id = None
            self._status_sequence = 0
            self._tls = EphemeralTlsIdentity.create(self.config.advertised_host)
            self._startup_error = None
            self._worker_error = None
            self._ready.clear()
            thread = Thread(target=self._run_server, name="telephone-native-control", daemon=True)
            self._thread = thread
            thread.start()
        if not self._ready.wait(timeout=3.0):
            self.stop()
            raise TransportError("Timed out while starting the native control server.")
        with self._lock:
            error = self._startup_error
        if error is not None:
            self.stop()
            raise TransportError("Could not start the native control server.") from error

    def stop(self) -> None:
        with self._lock:
            loop = self._loop
            thread = self._thread
        if loop is not None and loop.is_running():
            future = asyncio.run_coroutine_threadsafe(self._shutdown_async(), loop)
            try:
                future.result(timeout=3.0)
            except Exception as error:
                LOGGER.warning("Native control graceful shutdown failed: %s", error)
            loop.call_soon_threadsafe(loop.stop)
        if thread is not None:
            thread.join(timeout=3.0)
            if thread.is_alive():
                raise TransportError("Native control server did not stop within 3 seconds.")
        with self._lock:
            tls = self._tls
            self._thread = None
            self._loop = None
            self._runner = None
            self._send_lock = None
            self._command_execution_lock = None
            self._command_tasks.clear()
            self._websocket = None
            self._identity = None
            self._tls = None
            self._bound_port = None
        if tls is not None:
            tls.close()

    def raise_worker_error(self) -> None:
        with self._lock:
            error = self._worker_error
        if error is not None:
            raise TransportError("Native control server worker failed.") from error

    def metrics(self) -> NativeControlMetrics:
        with self._lock:
            return NativeControlMetrics(
                connected=self._websocket is not None,
                authenticated=self._identity is not None and self._identity.authenticated,
                messages_received=self._messages_received,
                messages_sent=self._messages_sent,
                rejected_connections=self._rejected_connections,
                malformed_messages=self._malformed_messages,
                authentication_failures=self._authentication_failures,
            )

    def _run_server(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        with self._lock:
            self._loop = loop
        try:
            loop.run_until_complete(self._start_async())
        except BaseException as error:
            with self._lock:
                self._startup_error = error
            self._ready.set()
            loop.close()
            return
        self._ready.set()
        try:
            loop.run_forever()
        except BaseException as error:
            with self._lock:
                self._worker_error = error
        finally:
            try:
                loop.run_until_complete(self._shutdown_async())
            except Exception:
                pass
            loop.close()

    async def _start_async(self) -> None:
        self._send_lock = asyncio.Lock()
        self._command_execution_lock = asyncio.Lock()
        app = web.Application(client_max_size=self.config.max_message_bytes)
        app.router.add_get("/v1/control", self._handle_websocket)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        with self._lock:
            tls = self._tls
        if tls is None:
            raise RuntimeError("Native control TLS identity was not created.")
        site = web.TCPSite(
            runner,
            self.config.bind_host,
            self.config.bind_port,
            ssl_context=tls.ssl_context,
        )
        await site.start()
        server = site._server
        if server is None or not server.sockets:
            await runner.cleanup()
            raise RuntimeError("Native control server did not expose a listening socket.")
        with self._lock:
            self._runner = runner
            self._bound_port = int(server.sockets[0].getsockname()[1])

    async def _shutdown_async(self) -> None:
        with self._lock:
            websocket = self._websocket
            runner = self._runner
            self._websocket = None
            self._identity = None
            self._runner = None
        tasks = tuple(self._command_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if websocket is not None and not websocket.closed:
            await websocket.close(code=1001, message=b"Telephone runtime stopping")
        if runner is not None:
            await runner.cleanup()

    async def _handle_websocket(self, request: web.Request) -> web.StreamResponse:
        if request.query_string:
            with self._lock:
                self._rejected_connections += 1
            raise web.HTTPBadRequest(text="Native control credentials never belong in the URL.")
        if request.headers.get("Origin") is not None:
            with self._lock:
                self._rejected_connections += 1
            raise web.HTTPForbidden(text="Native control does not accept browser-origin WebSockets.")
        with self._lock:
            if self._websocket is not None and not self._websocket.closed:
                self._rejected_connections += 1
                raise web.HTTPConflict(text="A native app control client is already connected.")
        websocket = web.WebSocketResponse(
            heartbeat=15.0,
            max_msg_size=self.config.max_message_bytes,
            autoping=True,
        )
        await websocket.prepare(request)
        identity = _ConnectionIdentity()
        status_task = asyncio.create_task(self._status_loop(websocket, identity))
        with self._lock:
            self._websocket = websocket
            self._identity = identity
        try:
            while not websocket.closed:
                timeout = None if identity.authenticated else self.config.authentication_timeout_s
                try:
                    message = await websocket.receive(timeout=timeout)
                except asyncio.TimeoutError:
                    await self._send_error(
                        websocket,
                        request_id=None,
                        code="AUTHENTICATION_TIMEOUT",
                        message="Pairing or reconnect authentication was not received in time.",
                        recoverable=True,
                    )
                    await websocket.close(code=4001, message=b"Authentication timeout")
                    break
                if message.type is WSMsgType.TEXT:
                    await self._handle_text(websocket, identity, message.data)
                    continue
                if message.type in {WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.CLOSING}:
                    break
                if message.type is WSMsgType.ERROR:
                    break
                with self._lock:
                    self._malformed_messages += 1
                await self._send_error(
                    websocket,
                    request_id=None,
                    code="TEXT_MESSAGE_REQUIRED",
                    message="Native control accepts UTF-8 JSON text messages only.",
                    recoverable=True,
                )
        finally:
            status_task.cancel()
            try:
                await status_task
            except asyncio.CancelledError:
                pass
            with self._lock:
                if self._websocket is websocket:
                    self._websocket = None
                    self._identity = None
        return websocket

    async def _handle_text(
        self,
        websocket: web.WebSocketResponse,
        identity: _ConnectionIdentity,
        text: str,
    ) -> None:
        with self._lock:
            self._messages_received += 1
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            await self._malformed(websocket, None, "Native control message must be valid JSON.")
            return
        if not isinstance(payload, dict):
            await self._malformed(websocket, None, "Native control message must be a JSON object.")
            return
        request_id = payload.get("request_id") if isinstance(payload.get("request_id"), str) else None
        message_type = payload.get("type")
        try:
            if not identity.authenticated:
                if message_type == "native_pairing_request":
                    await self._pair(websocket, identity, payload)
                    return
                if message_type == "native_authentication_request":
                    await self._authenticate(websocket, identity, payload)
                    return
                raise AuthenticationError("Pair or authenticate before sending control requests.")
            if message_type == "native_catalog_request":
                await self._catalog(websocket, identity, payload)
                return
            if message_type == "start_session":
                await self._start_session(websocket, identity, payload)
                return
            if message_type == "native_control_command":
                await self._command(websocket, identity, payload)
                return
            raise ProtocolError("Native control message type is unsupported.")
        except RequestValidationError as error:
            await self._send_error(
                websocket,
                request_id=request_id,
                code="INVALID_SESSION_REQUEST",
                message=self._field_error_message(error),
                recoverable=True,
            )
        except PairingError:
            with self._lock:
                self._authentication_failures += 1
            await self._send_error(
                websocket,
                request_id=request_id,
                code="PAIRING_REJECTED",
                message="Pairing credentials were rejected.",
                recoverable=False,
            )
            await websocket.close(code=4003, message=b"Pairing rejected")
        except AuthenticationError:
            with self._lock:
                self._authentication_failures += 1
            if not identity.authenticated and message_type == "native_authentication_request":
                await self._send_json(
                    websocket,
                    {
                        "type": "native_authentication_rejected",
                        "protocol_version": PROTOCOL_VERSION,
                        "request_id": request_id,
                        "error": {
                            "code": "AUTHENTICATION_REJECTED",
                            "message": "App credentials were rejected.",
                            "recoverable": False,
                        },
                    },
                )
                await websocket.close(code=4003, message=b"Authentication rejected")
            else:
                await self._send_error(
                    websocket,
                    request_id=request_id,
                    code="AUTHENTICATION_REJECTED",
                    message="App credentials were rejected.",
                    recoverable=False,
                )
                await websocket.close(code=4003, message=b"Authentication rejected")
        except ProtocolError as error:
            await self._malformed(websocket, request_id, error.message)
        except TelephoneError as error:
            await self._send_error(
                websocket,
                request_id=request_id,
                code=type(error).__name__.removesuffix("Error").upper(),
                message=error.message,
                recoverable=True,
            )
        except Exception:
            LOGGER.exception("Native control request failed unexpectedly.")
            await self._send_error(
                websocket,
                request_id=request_id,
                code="INTERNAL_ERROR",
                message="Telephone could not complete the native control request.",
                recoverable=True,
            )

    async def _pair(
        self,
        websocket: web.WebSocketResponse,
        identity: _ConnectionIdentity,
        payload: dict[str, Any],
    ) -> None:
        self._require_fields(
            payload,
            {
                "type",
                "protocol_version",
                "request_id",
                "pairing_session_id",
                "secret",
                "client_id",
            },
        )
        self._require_protocol(payload)
        request_id = validate_request_id(payload["request_id"])
        client_id = validate_client_id(payload["client_id"])
        pairing_session_id = payload["pairing_session_id"]
        secret = payload["secret"]
        if not isinstance(pairing_session_id, str) or not isinstance(secret, str):
            raise ProtocolError("Pairing session ID and secret must be strings.")
        credential = await asyncio.to_thread(
            self.backend.pair_app,
            pairing_session_id=pairing_session_id,
            secret=secret,
            client_id=client_id,
        )
        identity.credential = credential.token
        identity.client_id = credential.client_id
        identity.pairing_session_id = credential.pairing_session_id
        await self._send_json(
            websocket,
            {
                "type": "native_pairing_accepted",
                "protocol_version": PROTOCOL_VERSION,
                "request_id": request_id,
                "pairing_session_id": credential.pairing_session_id,
                "client_id": credential.client_id,
                "credential": credential.token,
                "expires_at": credential.expires_at,
            },
        )
        await self._send_status(websocket, identity=identity, force=True)
        identity.status_ready = True

    async def _authenticate(
        self,
        websocket: web.WebSocketResponse,
        identity: _ConnectionIdentity,
        payload: dict[str, Any],
    ) -> None:
        self._require_fields(
            payload,
            {"type", "protocol_version", "request_id", "client_id", "credential"},
        )
        self._require_protocol(payload)
        request_id = validate_request_id(payload["request_id"])
        client_id = validate_client_id(payload["client_id"])
        credential_text = payload["credential"]
        if not isinstance(credential_text, str):
            raise ProtocolError("credential must be a string.")
        credential = await asyncio.to_thread(
            self.backend.authenticate_app,
            credential_text,
            client_id=client_id,
        )
        identity.credential = credential.token
        identity.client_id = credential.client_id
        identity.pairing_session_id = credential.pairing_session_id
        await self._send_json(
            websocket,
            {
                "type": "native_authentication_accepted",
                "protocol_version": PROTOCOL_VERSION,
                "request_id": request_id,
                "client_id": credential.client_id,
                "credential_expires_at": credential.expires_at,
            },
        )
        await self._send_status(websocket, identity=identity, force=True)
        identity.status_ready = True

    async def _command(
        self,
        websocket: web.WebSocketResponse,
        identity: _ConnectionIdentity,
        payload: dict[str, Any],
    ) -> None:
        assert identity.credential is not None
        assert identity.client_id is not None
        assert identity.pairing_session_id is not None
        request = NativeCommandRequest.from_payload(
            payload,
            expected_client_id=identity.client_id,
        )
        inspected = self._command_ledger.inspect(identity.pairing_session_id, request)
        if inspected.disposition is CommandDisposition.DUPLICATE:
            assert inspected.ack is not None
            duplicate_ack = dict(inspected.ack)
            duplicate_ack["duplicate"] = True
            await self._send_json(websocket, duplicate_ack)
            await self._send_status(websocket, identity=identity, force=True)
            return
        if inspected.disposition is CommandDisposition.CONFLICT:
            await self._send_command_ack(
                websocket,
                request,
                status="REJECTED",
                error_code="COMMAND_SEQUENCE_CONFLICT",
                error_message="This command sequence was already used with different content.",
                recoverable=False,
            )
            return
        if inspected.disposition is CommandDisposition.STALE:
            await self._send_command_ack(
                websocket,
                request,
                status="REJECTED",
                error_code="STALE_COMMAND_SEQUENCE",
                error_message="This command sequence is older than the accepted command stream.",
                recoverable=False,
            )
            return

        accepted = self._command_ack(request, status="ACCEPTED")
        self._command_ledger.record(identity.pairing_session_id, request, accepted)
        if request.command == "STOP_SESSION":
            self._finalization_state = "IN_PROGRESS"
            self._finalization_error = None
            self._finalization_session_id = request.session_id
        await self._send_json(websocket, accepted)
        await self._send_status(websocket, identity=identity, force=True)
        task = asyncio.create_task(
            self._execute_command(
                pairing_session_id=identity.pairing_session_id,
                credential=identity.credential,
                client_id=identity.client_id,
                request=request,
            )
        )
        self._command_tasks.add(task)
        task.add_done_callback(self._command_tasks.discard)

    async def _execute_command(
        self,
        *,
        pairing_session_id: str,
        credential: str,
        client_id: str,
        request: NativeCommandRequest,
    ) -> None:
        execution_lock = self._command_execution_lock
        if execution_lock is None:
            return
        async with execution_lock:
            try:
                ack = await self._execute_command_once(
                    credential=credential,
                    client_id=client_id,
                    request=request,
                )
            except asyncio.CancelledError:
                raise
            except (AuthenticationError, PairingError):
                ack = self._command_ack(
                    request,
                    status="REJECTED",
                    error_code="SESSION_NOT_OWNED",
                    error_message="The active session does not belong to this app.",
                    recoverable=False,
                )
            except (LifecycleError, RequestValidationError, RecordingError) as error:
                ack = self._command_ack(
                    request,
                    status="REJECTED",
                    error_code="COMMAND_STATE_REJECTED",
                    error_message=error.message,
                    recoverable=True,
                )
            except TelephoneError as error:
                LOGGER.exception("Native command execution failed: %s", request.command)
                ack = self._command_ack(
                    request,
                    status="FAILED",
                    error_code=type(error).__name__.removesuffix("Error").upper(),
                    error_message=error.message,
                    recoverable=True,
                )
            except Exception:
                LOGGER.exception("Native command execution failed unexpectedly: %s", request.command)
                ack = self._command_ack(
                    request,
                    status="FAILED",
                    error_code="INTERNAL_ERROR",
                    error_message="Telephone could not complete the native command.",
                    recoverable=True,
                )
            self._command_ledger.record(pairing_session_id, request, ack)
            await self._send_command_result_if_connected(
                pairing_session_id=pairing_session_id,
                client_id=client_id,
                ack=ack,
            )

    async def _execute_command_once(
        self,
        *,
        credential: str,
        client_id: str,
        request: NativeCommandRequest,
    ) -> dict[str, Any]:
        if request.command == "CLEAR_EMERGENCY_STOP":
            await asyncio.to_thread(
                self.backend.clear_app_emergency_stop,
                credential,
                session_id=request.session_id,
            )
            return self._command_ack(
                request,
                status="EXECUTED",
                detail={"safety_action": "clear_emergency_stop"},
            )
        if request.command == "CONFIGURE_CAMERAS":
            result = await asyncio.to_thread(
                self.backend.configure_app_cameras,
                credential,
                session_id=request.session_id,
                camera_ids=tuple(request.payload["camera_ids"]),
                adjust_on_pc=request.payload["adjust_on_pc"],
            )
            state = result.get("state")
            if state != "COMPLETE":
                return self._command_ack(
                    request,
                    status="FAILED",
                    detail={"camera_setup_state": state},
                    error_code="CAMERA_SETUP_CANCELED",
                    error_message="PC camera setup was canceled before completion.",
                    recoverable=True,
                )
            return self._command_ack(
                request,
                status="EXECUTED",
                detail={
                    "camera_setup_state": state,
                    "camera_ids": list(result.get("camera_ids", [])),
                },
            )
        if request.command in {
            "START_EPISODE",
            "FINISH_EPISODE",
            "SAVE_EPISODE",
            "RETRY_EPISODE",
            "DISCARD_EPISODE",
        }:
            result = await asyncio.to_thread(
                self.backend.execute_app_recording_command,
                credential,
                session_id=request.session_id,
                command=request.command,
                client_id=client_id,
                command_seq=request.command_seq,
            )
            detail = {
                "recording_state": result.get("recording_state"),
                "frames": result.get("frames", 0),
                "completed_episodes": result.get("completed_episodes", 0),
                "target_episodes": result.get("target_episodes", 0),
            }
            if not result.get("accepted", False):
                return self._command_ack(
                    request,
                    status="REJECTED",
                    detail=detail,
                    error_code="RECORDING_COMMAND_REJECTED",
                    error_message=str(result.get("error") or "Recording command was rejected."),
                    recoverable=True,
                )
            return self._command_ack(request, status="EXECUTED", detail=detail)
        if request.command == "STOP_SESSION":
            try:
                await asyncio.to_thread(
                    self.backend.stop_app_session,
                    credential,
                    session_id=request.session_id,
                )
            except Exception as error:
                message = (
                    error.message
                    if isinstance(error, TelephoneError)
                    else str(error) or type(error).__name__
                )
                self._finalization_state = "FAILED"
                self._finalization_error = message[:512]
                return self._command_ack(
                    request,
                    status="FAILED",
                    detail={"finalization_state": "FAILED"},
                    error_code="DATASET_FINALIZE_FAILED",
                    error_message="Telephone could not finalize the saved dataset.",
                    recoverable=True,
                )
            self._finalization_state = "SUCCEEDED"
            self._finalization_error = None
            return self._command_ack(
                request,
                status="EXECUTED",
                detail={"finalization_state": "SUCCEEDED"},
            )
        raise ProtocolError("Native command is unsupported.")

    async def _send_command_result_if_connected(
        self,
        *,
        pairing_session_id: str,
        client_id: str,
        ack: dict[str, Any],
    ) -> None:
        with self._lock:
            websocket = self._websocket
            identity = self._identity
        if (
            websocket is None
            or websocket.closed
            or identity is None
            or not identity.authenticated
            or identity.pairing_session_id != pairing_session_id
            or identity.client_id != client_id
        ):
            return
        try:
            await self._send_json(websocket, ack)
            await self._send_status(websocket, identity=identity, force=True)
        except Exception:
            return

    async def _send_command_ack(
        self,
        websocket: web.WebSocketResponse,
        request: NativeCommandRequest,
        *,
        status: str,
        error_code: str,
        error_message: str,
        recoverable: bool,
    ) -> None:
        await self._send_json(
            websocket,
            self._command_ack(
                request,
                status=status,
                error_code=error_code,
                error_message=error_message,
                recoverable=recoverable,
            ),
        )

    @staticmethod
    def _command_ack(
        request: NativeCommandRequest,
        *,
        status: str,
        detail: dict[str, Any] | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        recoverable: bool = False,
    ) -> dict[str, Any]:
        error = None
        if error_code is not None and error_message is not None:
            error = {
                "code": error_code,
                "message": error_message[:512],
                "recoverable": recoverable,
            }
        return {
            "type": "native_command_ack",
            "protocol_version": PROTOCOL_VERSION,
            "request_id": request.request_id,
            "client_id": request.client_id,
            "command_seq": request.command_seq,
            "session_id": request.session_id,
            "command": request.command,
            "status": status,
            "duplicate": False,
            "detail": {} if detail is None else detail,
            "error": error,
        }

    async def _catalog(
        self,
        websocket: web.WebSocketResponse,
        identity: _ConnectionIdentity,
        payload: dict[str, Any],
    ) -> None:
        self._require_fields(payload, {"type", "protocol_version", "request_id"})
        self._require_protocol(payload)
        request_id = validate_request_id(payload["request_id"])
        assert identity.credential is not None
        catalog = await asyncio.to_thread(self.backend.runtime_catalog, identity.credential)
        await self._send_json(
            websocket,
            {
                "type": "native_catalog_response",
                "protocol_version": PROTOCOL_VERSION,
                "request_id": request_id,
                "catalog": catalog,
            },
        )

    async def _start_session(
        self,
        websocket: web.WebSocketResponse,
        identity: _ConnectionIdentity,
        payload: dict[str, Any],
    ) -> None:
        assert identity.credential is not None
        started = await asyncio.to_thread(
            self.backend.start_app_session,
            identity.credential,
            payload,
        )
        transport = {} if started.transport is None else dict(started.transport)
        if transport.get("type") != "udp" or not isinstance(transport.get("port"), int):
            raise ProtocolError("Native app session requires an active UDP transport.")
        self._finalization_state = "NOT_REQUESTED"
        self._finalization_error = None
        self._finalization_session_id = None
        self._last_active_status = None
        started_status = await asyncio.to_thread(self.backend.status)
        started_active = started_status.get("active_session")
        observations = (
            started_active.get("observations", [])
            if isinstance(started_active, dict)
            else payload.get("observations", [])
        )
        preparing = isinstance(observations, list) and any(
            item in {"front", "side", "top"} for item in observations
        )
        await self._send_json(
            websocket,
            {
                "type": "native_session_started",
                "protocol_version": PROTOCOL_VERSION,
                "session_config_version": started.session_config_version,
                "session_id": started.session_id,
                "request_id": started.request_id,
                "state": "PREPARING" if preparing else "RUNNING",
                "environment": started.environment,
                "robot": started.robot,
                "mode": started.mode,
                "transport": {
                    "type": "udp",
                    "host": self.config.advertised_host,
                    "port": transport["port"],
                    "packet_timeout_ms": self.config.udp_packet_timeout_ms,
                    "recommended_rate_hz": 50,
                    "burst_rate_hz": 100,
                },
            },
        )
        await self._send_status(websocket, identity=identity, force=True)

    async def _status_loop(
        self,
        websocket: web.WebSocketResponse,
        identity: _ConnectionIdentity,
    ) -> None:
        while not websocket.closed:
            await asyncio.sleep(self.config.status_poll_interval_s)
            if not identity.status_ready:
                continue
            try:
                await self._send_status(websocket, identity=identity)
            except asyncio.CancelledError:
                raise
            except Exception:
                LOGGER.exception("Could not publish native authoritative status.")

    async def _send_status(
        self,
        websocket: web.WebSocketResponse,
        *,
        identity: _ConnectionIdentity,
        force: bool = False,
    ) -> None:
        backend_status = await asyncio.to_thread(self.backend.status)
        active = backend_status.get("active_session")
        if not isinstance(active, dict):
            retained = self._last_active_status
            if (
                retained is not None
                and self._finalization_state != "NOT_REQUESTED"
                and retained.get("session_id") == self._finalization_session_id
            ):
                session_id = retained["session_id"]
                session_state = (
                    "ERROR" if self._finalization_state == "FAILED" else "STOPPED"
                )
                mode = retained["mode"]
                teleop_status = retained["teleop"]
                camera_status = retained["camera_setup"]
                recording = retained["recording"]
                if self._finalization_state == "FAILED" and isinstance(recording, dict):
                    recording = {
                        **recording,
                        "state": "FAILED",
                        "error": self._finalization_error or "Dataset finalization failed.",
                    }
            else:
                session_id = None
                session_state = "IDLE"
                mode = None
                teleop_status = None
                camera_status = {"state": "NOT_REQUIRED", "camera_ids": [], "error": None}
                recording = None
        else:
            session_id = active.get("id")
            mode = active.get("mode")
            observations = active.get("observations", [])
            raw_teleop = active.get("teleop", {})
            raw_recording = (
                raw_teleop.get("recording") if isinstance(raw_teleop, dict) else None
            )
            teleop_status = self._teleop_status(raw_teleop)
            recording = self._recording_status(raw_recording, active)
            camera_status = self._camera_status(raw_teleop, observations)
            if self._finalization_state == "IN_PROGRESS" and (
                session_id == self._finalization_session_id
            ):
                session_state = "FINALIZING"
            else:
                session_state = (
                    "PREPARING"
                    if camera_status["state"] not in {"NOT_REQUIRED", "COMPLETE"}
                    else "RUNNING"
                )
            self._last_active_status = {
                "session_id": session_id,
                "mode": mode,
                "teleop": teleop_status,
                "camera_setup": camera_status,
                "recording": recording,
            }
        stable_payload = {
            "type": "native_app_status",
            "protocol_version": PROTOCOL_VERSION,
            "session_id": session_id,
            "session_state": session_state,
            "mode": mode,
            "teleop": teleop_status,
            "camera_setup": camera_status,
            "recording": recording,
            "finalization": {
                "state": self._finalization_state,
                "error": self._finalization_error,
            },
            "error": (
                None
                if self._finalization_state != "FAILED"
                else "Session stopped with a dataset finalization error."
            ),
        }
        signature = json.dumps(stable_payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
        if not force and signature == identity.last_status_signature:
            return
        with self._lock:
            sequence = self._status_sequence
            self._status_sequence += 1
        payload = dict(stable_payload)
        payload["sequence"] = sequence
        payload["timestamp_ns"] = self._clock_ns()
        await self._send_json(
            websocket,
            payload,
        )
        identity.last_status_signature = signature

    @staticmethod
    def _teleop_status(raw: object) -> dict[str, Any] | None:
        if not isinstance(raw, dict):
            return None
        runner = raw.get("runner")
        if not isinstance(runner, dict):
            return None
        packet_age_s = runner.get("packet_age_s")
        position = runner.get("last_ee_position")
        return {
            "safety_state": runner.get("safety_state", "DISCONNECTED"),
            "safety_reason": runner.get("safety_reason", "no_authenticated_snapshot"),
            "packet_age_ms": (
                None if not isinstance(packet_age_s, (int, float)) else max(0.0, packet_age_s * 1000)
            ),
            "control_steps": int(runner.get("steps", 0)),
            "pose_applied_steps": int(runner.get("pose_applied_steps", 0)),
            "last_ee_position_m": (
                list(position)
                if isinstance(position, (list, tuple)) and len(position) == 3
                else None
            ),
            "haptic_mode": runner.get("haptic_mode", "NONE"),
            "haptic_intensity": float(runner.get("haptic_intensity", 0.0)),
        }

    @staticmethod
    def _recording_status(raw: object, active: dict[str, Any]) -> dict[str, Any] | None:
        if active.get("mode") != SessionMode.RECORD.value:
            return None
        if not isinstance(raw, dict):
            return None
        return {
            "state": raw.get("state", "READY"),
            "frames": int(raw.get("frames", 0)),
            "completed_episodes": int(raw.get("completed_episodes", 0)),
            "target_episodes": int(raw.get("target_episodes", 1)),
            "success": raw.get("success"),
            "error": (
                raw.get("error")[:512]
                if isinstance(raw.get("error"), str) and raw.get("error")
                else None
            ),
        }

    @staticmethod
    def _camera_status(raw_teleop: object, observations: object) -> dict[str, Any]:
        camera_ids = (
            [item for item in observations if item in {"front", "side", "top"}]
            if isinstance(observations, list)
            else []
        )
        raw = raw_teleop.get("camera_setup") if isinstance(raw_teleop, dict) else None
        if not isinstance(raw, dict):
            return {
                "state": "REQUIRED" if camera_ids else "NOT_REQUIRED",
                "camera_ids": camera_ids,
                "error": None,
            }
        state = raw.get("state")
        if state not in {
            "NOT_REQUIRED",
            "REQUIRED",
            "CONFIGURING",
            "COMPLETE",
            "CANCELED",
            "ERROR",
        }:
            state = "REQUIRED" if camera_ids else "NOT_REQUIRED"
        raw_ids = raw.get("camera_ids")
        return {
            "state": state,
            "camera_ids": list(raw_ids) if isinstance(raw_ids, list) else camera_ids,
            "error": (
                raw.get("error")[:512]
                if isinstance(raw.get("error"), str) and raw.get("error")
                else None
            ),
        }

    async def _malformed(
        self,
        websocket: web.WebSocketResponse,
        request_id: str | None,
        message: str,
    ) -> None:
        with self._lock:
            self._malformed_messages += 1
        await self._send_error(
            websocket,
            request_id=request_id,
            code="MALFORMED_MESSAGE",
            message=message,
            recoverable=True,
        )

    async def _send_error(
        self,
        websocket: web.WebSocketResponse,
        *,
        request_id: str | None,
        code: str,
        message: str,
        recoverable: bool,
    ) -> None:
        await self._send_json(
            websocket,
            {
                "type": "native_error_response",
                "protocol_version": PROTOCOL_VERSION,
                "request_id": request_id,
                "error": {
                    "code": code,
                    "message": message,
                    "recoverable": recoverable,
                },
            },
        )

    async def _send_json(self, websocket: web.WebSocketResponse, payload: dict[str, Any]) -> None:
        send_lock = self._send_lock
        if send_lock is None:
            raise TransportError("Native control server send path is not running.")
        async with send_lock:
            await websocket.send_str(json.dumps(payload, separators=(",", ":"), allow_nan=False))
        with self._lock:
            self._messages_sent += 1

    @staticmethod
    def _require_fields(payload: dict[str, Any], expected: set[str]) -> None:
        if set(payload) != expected:
            raise ProtocolError("Native control message fields are missing or unknown.")

    @staticmethod
    def _require_protocol(payload: dict[str, Any]) -> None:
        version = payload.get("protocol_version")
        if isinstance(version, bool) or version != PROTOCOL_VERSION:
            raise ProtocolError(f"Runtime requires protocol version {PROTOCOL_VERSION}.")

    @staticmethod
    def _field_error_message(error: RequestValidationError) -> str:
        fields = ", ".join(str(item.get("field", "$")) for item in error.field_errors)
        return f"START_SESSION is invalid: {fields}."
