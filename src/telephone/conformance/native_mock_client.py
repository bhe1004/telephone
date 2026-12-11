"""External native-app mock that uses only the public WSS and UDP wire contracts."""

from __future__ import annotations

import asyncio
import socket
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import aiohttp

from telephone.errors import AuthenticationError, ProtocolError, TransportError
from telephone.protocol.constants import PROTOCOL_VERSION
from telephone.protocol.haptic import HapticState
from telephone.protocol.native_control import NativePairingQr, validate_client_id
from telephone.protocol.udp import (
    build_control_payload,
    decode_haptic_packet,
    encode_authenticated,
)


class NativeMockClient:
    """A protocol client with no Coordinator or runtime object reference."""

    def __init__(
        self,
        pairing_uri: str,
        *,
        client_id: str = "native-mock-client-0123456789abcdef",
    ) -> None:
        qr = NativePairingQr.from_uri(pairing_uri)
        self._endpoint = qr.endpoint
        self._certificate_sha256 = qr.certificate_sha256
        self._pairing_session_id = qr.pairing_session_id
        self._pairing_expires_at = qr.expires_at
        self._pairing_secret: str | None = qr.secret
        self.client_id = validate_client_id(client_id)
        self.credential: str | None = None
        self.session_id: str | None = None
        self.transport: dict[str, Any] | None = None
        self.latest_status: dict[str, Any] | None = None
        self._http: aiohttp.ClientSession | None = None
        self._websocket: aiohttp.ClientWebSocketResponse | None = None
        self._pending: deque[dict[str, Any]] = deque()
        self._request_sequence = 0
        self._command_sequence = 0

    @property
    def connected(self) -> bool:
        return self._websocket is not None and not self._websocket.closed

    async def connect(self) -> None:
        if self.connected:
            return
        if self._http is None or self._http.closed:
            self._http = aiohttp.ClientSession()
        fingerprint = aiohttp.Fingerprint(bytes.fromhex(self._certificate_sha256))
        try:
            self._websocket = await self._http.ws_connect(
                self._endpoint,
                ssl=fingerprint,
                heartbeat=15.0,
                max_msg_size=64 * 1024,
            )
        except Exception as error:
            raise TransportError("Native mock could not open the pinned WSS endpoint.") from error

    async def pair(self) -> dict[str, Any]:
        if time.time() >= self._pairing_expires_at:
            raise AuthenticationError("The native pairing QR has expired.")
        secret = self._pairing_secret
        if secret is None:
            raise AuthenticationError("The native pairing secret was already consumed.")
        await self.connect()
        request_id = self._request_id("pair")
        await self._send(
            {
                "type": "native_pairing_request",
                "protocol_version": PROTOCOL_VERSION,
                "request_id": request_id,
                "pairing_session_id": self._pairing_session_id,
                "secret": secret,
                "client_id": self.client_id,
            }
        )
        accepted = await self._receive_matching(
            "native_pairing_accepted",
            request_id=request_id,
        )
        credential = accepted.get("credential")
        if not isinstance(credential, str):
            raise ProtocolError("Native pairing response did not include a credential.")
        self.credential = credential
        self._pairing_secret = None
        await self._receive_matching("native_app_status")
        return accepted

    async def authenticate(self) -> dict[str, Any]:
        credential = self._credential()
        await self.connect()
        request_id = self._request_id("authenticate")
        await self._send(
            {
                "type": "native_authentication_request",
                "protocol_version": PROTOCOL_VERSION,
                "request_id": request_id,
                "client_id": self.client_id,
                "credential": credential,
            }
        )
        accepted = await self._receive_matching(
            "native_authentication_accepted",
            request_id=request_id,
        )
        await self._receive_matching("native_app_status")
        return accepted

    async def get_catalog(self) -> dict[str, Any]:
        self._credential()
        request_id = self._request_id("catalog")
        await self._send(
            {
                "type": "native_catalog_request",
                "protocol_version": PROTOCOL_VERSION,
                "request_id": request_id,
            }
        )
        response = await self._receive_matching(
            "native_catalog_response",
            request_id=request_id,
        )
        catalog = response.get("catalog")
        if not isinstance(catalog, dict):
            raise ProtocolError("Native catalog response is malformed.")
        return catalog

    async def start_session(self, request: dict[str, Any]) -> dict[str, Any]:
        self._credential()
        request_id = request.get("request_id")
        if not isinstance(request_id, str):
            raise ProtocolError("START_SESSION requires request_id.")
        await self._send(dict(request))
        started = await self._receive_matching(
            "native_session_started",
            request_id=request_id,
            timeout_s=10.0,
        )
        session_id = started.get("session_id")
        transport = started.get("transport")
        if not isinstance(session_id, str) or not isinstance(transport, dict):
            raise ProtocolError("Native session response is malformed.")
        self.session_id = session_id
        self.transport = dict(transport)
        await self._receive_matching(
            "native_app_status",
            predicate=lambda item: item.get("session_id") == session_id,
            timeout_s=10.0,
        )
        return started

    def build_command(
        self,
        command: str,
        *,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if self.session_id is None:
            raise ProtocolError("Native mock has no active session.")
        request = {
            "type": "native_control_command",
            "protocol_version": PROTOCOL_VERSION,
            "request_id": self._request_id(command.lower()),
            "client_id": self.client_id,
            "command_seq": self._command_sequence,
            "session_id": self.session_id,
            "command": command,
            "payload": {} if payload is None else dict(payload),
        }
        self._command_sequence += 1
        return request

    async def send_command(self, request: dict[str, Any]) -> dict[str, Any]:
        acknowledgement = await self.send_command_once(request)
        request_id = request["request_id"]
        command_seq = request["command_seq"]
        while acknowledgement.get("status") == "ACCEPTED":
            acknowledgement = await self._receive_matching(
                "native_command_ack",
                request_id=request_id,
                predicate=lambda item: item.get("command_seq") == command_seq,
                timeout_s=10.0,
            )
        return acknowledgement

    async def send_command_once(self, request: dict[str, Any]) -> dict[str, Any]:
        """Send one envelope and return its current (possibly ACCEPTED) acknowledgement."""
        await self._send(dict(request))
        request_id = request.get("request_id")
        command_seq = request.get("command_seq")
        if not isinstance(request_id, str) or not isinstance(command_seq, int):
            raise ProtocolError("Native mock command correlation fields are malformed.")
        return await self._receive_matching(
            "native_command_ack",
            request_id=request_id,
            predicate=lambda item: item.get("command_seq") == command_seq,
            timeout_s=10.0,
        )

    async def wait_for_status(
        self,
        predicate: Callable[[dict[str, Any]], bool],
        *,
        timeout_s: float = 3.0,
    ) -> dict[str, Any]:
        if self.latest_status is not None and predicate(self.latest_status):
            return self.latest_status
        return await self._receive_matching(
            "native_app_status",
            predicate=predicate,
            timeout_s=timeout_s,
        )

    def udp_client(self) -> NativeMockUdpClient:
        credential = self._credential()
        if self.session_id is None or self.transport is None:
            raise ProtocolError("Native mock session has no UDP descriptor.")
        host = self.transport.get("host")
        port = self.transport.get("port")
        if not isinstance(host, str) or isinstance(port, bool) or not isinstance(port, int):
            raise ProtocolError("Native UDP descriptor is malformed.")
        return NativeMockUdpClient(
            destination=(host, port),
            session_id=self.session_id,
            credential=credential,
        )

    async def disconnect(self) -> None:
        websocket = self._websocket
        self._websocket = None
        self._pending.clear()
        self.latest_status = None
        if websocket is not None and not websocket.closed:
            await websocket.close()

    async def reconnect(self) -> dict[str, Any]:
        await self.disconnect()
        await self.connect()
        return await self.authenticate()

    async def close(self) -> None:
        await self.disconnect()
        http = self._http
        self._http = None
        if http is not None and not http.closed:
            await http.close()
        self.credential = None
        self.session_id = None
        self.transport = None

    async def _send(self, payload: dict[str, Any]) -> None:
        websocket = self._websocket
        if websocket is None or websocket.closed:
            raise TransportError("Native mock WSS is not connected.")
        await websocket.send_json(payload)

    async def _receive_matching(
        self,
        message_type: str,
        *,
        request_id: str | None = None,
        predicate: Callable[[dict[str, Any]], bool] | None = None,
        timeout_s: float = 3.0,
    ) -> dict[str, Any]:
        deadline = asyncio.get_running_loop().time() + timeout_s
        while True:
            for _ in range(len(self._pending)):
                candidate = self._pending.popleft()
                if self._matches(candidate, message_type, request_id, predicate):
                    return candidate
                if candidate.get("type") == "native_app_status":
                    self.latest_status = candidate
                    continue
                self._pending.append(candidate)

            websocket = self._websocket
            if websocket is None or websocket.closed:
                raise TransportError("Native mock WSS closed before the expected response.")
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise TimeoutError(f"Timed out waiting for {message_type}.")
            message = await websocket.receive(timeout=remaining)
            if message.type is not aiohttp.WSMsgType.TEXT:
                raise TransportError("Native mock WSS closed before the expected response.")
            payload = message.json()
            if not isinstance(payload, dict):
                raise ProtocolError("Native WSS response must be an object.")
            if payload.get("type") == "native_app_status":
                self.latest_status = payload
            if payload.get("type") in {"native_error_response", "native_authentication_rejected"}:
                error = payload.get("error", {})
                code = error.get("code", "NATIVE_ERROR") if isinstance(error, dict) else "NATIVE_ERROR"
                message_text = (
                    error.get("message", "Native request failed.")
                    if isinstance(error, dict)
                    else "Native request failed."
                )
                raise ProtocolError(f"{code}: {message_text}")
            if self._matches(payload, message_type, request_id, predicate):
                return payload
            if payload.get("type") == "native_app_status":
                continue
            self._pending.append(payload)

    @staticmethod
    def _matches(
        payload: dict[str, Any],
        message_type: str,
        request_id: str | None,
        predicate: Callable[[dict[str, Any]], bool] | None,
    ) -> bool:
        return (
            payload.get("type") == message_type
            and (request_id is None or payload.get("request_id") == request_id)
            and (predicate is None or predicate(payload))
        )

    def _request_id(self, operation: str) -> str:
        request_id = f"native-mock-{operation}-{self._request_sequence}"
        self._request_sequence += 1
        return request_id

    def _credential(self) -> str:
        if self.credential is None:
            raise AuthenticationError("Native mock is not paired.")
        return self.credential


class NativeMockUdpClient:
    def __init__(
        self,
        *,
        destination: tuple[str, int],
        session_id: str,
        credential: str,
    ) -> None:
        addresses = socket.getaddrinfo(
            destination[0],
            destination[1],
            family=socket.AF_INET,
            type=socket.SOCK_DGRAM,
        )
        if not addresses:
            raise TransportError("Native UDP destination could not be resolved.")
        self.destination = (str(addresses[0][4][0]), int(addresses[0][4][1]))
        self.session_id = session_id
        self._credential = credential
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.packet_seq = 0
        self.pose_seq = 0
        self._last_feedback_seq = -1

    def send(
        self,
        *,
        position_m: list[float] | None = None,
        orientation_xyzw: list[float] | None = None,
        gripper: float = 0.0,
        clutch: bool = False,
        emergency_stop: bool = False,
        session_active: bool = True,
        tracking_state: str = "TRACKING",
        event: str = "POSE",
        advance_pose: bool = True,
        source_timestamp_ns: int | None = None,
    ) -> None:
        if advance_pose:
            self.pose_seq += 1
        payload = build_control_payload(
            session_id=self.session_id,
            packet_seq=self.packet_seq,
            pose_seq=self.pose_seq,
            source_timestamp_ns=(
                time.monotonic_ns() if source_timestamp_ns is None else source_timestamp_ns
            ),
            position_m=[0.0, 0.0, 0.0] if position_m is None else position_m,
            orientation_xyzw=(
                [0.0, 0.0, 0.0, 1.0]
                if orientation_xyzw is None
                else orientation_xyzw
            ),
            gripper=gripper,
            session_active=session_active,
            clutch=clutch,
            emergency_stop=emergency_stop,
            tracking_state=tracking_state,
            event=event,
        )
        self._socket.sendto(encode_authenticated(payload, self._credential), self.destination)
        self.packet_seq += 1

    def receive_haptic(self, *, timeout_s: float = 1.0) -> HapticState:
        self._socket.settimeout(timeout_s)
        data, _ = self._socket.recvfrom(4096)
        state = decode_haptic_packet(
            data,
            credential=self._credential,
            expected_session_id=self.session_id,
        )
        if state.feedback_seq <= self._last_feedback_seq:
            raise ProtocolError("Native haptic feedback sequence did not increase.")
        self._last_feedback_seq = state.feedback_seq
        return state

    def close(self) -> None:
        self._socket.close()
        self._credential = ""

    def __enter__(self) -> NativeMockUdpClient:
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()


@dataclass(frozen=True)
class NativeMockUdpPumpMetrics:
    updates_received: int
    datagrams_sent: int
    pending_replacements: int
    pending_depth: int
    max_pending_depth: int


class NativeMockUdpPump:
    """50 Hz latest-state sender matching the native app's outbound queue semantics."""

    def __init__(self, client: NativeMockUdpClient, *, rate_hz: float = 50.0) -> None:
        if not 1.0 <= rate_hz <= 100.0:
            raise ValueError("Native UDP pump rate must be within [1, 100] Hz.")
        self.client = client
        self.rate_hz = float(rate_hz)
        self.position_m = [0.0, 0.0, 0.0]
        self.orientation_xyzw = [0.0, 0.0, 0.0, 1.0]
        self.gripper = 0.0
        self.clutch = False
        self.emergency_stop = False
        self.session_active = True
        self.tracking_state = "TRACKING"
        self._task: asyncio.Task[None] | None = None
        self._wake = asyncio.Event()
        self._pending = False
        self._pending_event = "POSE"
        self._pending_advance_pose = False
        self._updates_received = 0
        self._datagrams_sent = 0
        self._pending_replacements = 0
        self._max_pending_depth = 0

    async def start(self) -> None:
        if self._task is not None:
            return
        self.client.send(
            event="SESSION_STARTED",
            clutch=False,
            position_m=self.position_m,
            orientation_xyzw=self.orientation_xyzw,
        )
        self._datagrams_sent += 1
        self._task = asyncio.create_task(self._run())

    def update(
        self,
        *,
        position_m: list[float] | None = None,
        orientation_xyzw: list[float] | None = None,
        gripper: float | None = None,
        clutch: bool | None = None,
        emergency_stop: bool | None = None,
        session_active: bool | None = None,
        tracking_state: str | None = None,
        event: str = "POSE",
    ) -> None:
        pose_changed = position_m is not None or orientation_xyzw is not None
        if position_m is not None:
            self.position_m = list(position_m)
        if orientation_xyzw is not None:
            self.orientation_xyzw = list(orientation_xyzw)
        if gripper is not None:
            self.gripper = gripper
        if clutch is not None:
            self.clutch = clutch
        if emergency_stop is not None:
            self.emergency_stop = emergency_stop
            if emergency_stop:
                self.clutch = False
        if session_active is not None:
            self.session_active = session_active
        if tracking_state is not None:
            self.tracking_state = tracking_state
        self._updates_received += 1
        if self._pending:
            self._pending_replacements += 1
        self._pending = True
        self._pending_event = event
        self._pending_advance_pose = self._pending_advance_pose or pose_changed
        self._max_pending_depth = 1
        if event in {
            "EMERGENCY_STOP",
            "TRACKING_LOST",
            "APP_BACKGROUND",
            "CLUTCH_RELEASED",
            "SESSION_STOPPED",
        }:
            self._wake.set()

    def metrics(self) -> NativeMockUdpPumpMetrics:
        return NativeMockUdpPumpMetrics(
            updates_received=self._updates_received,
            datagrams_sent=self._datagrams_sent,
            pending_replacements=self._pending_replacements,
            pending_depth=int(self._pending),
            max_pending_depth=self._max_pending_depth,
        )

    async def stop(self) -> None:
        task = self._task
        self._task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def _run(self) -> None:
        period = 1.0 / self.rate_hz
        loop = asyncio.get_running_loop()
        deadline = loop.time()
        while True:
            deadline += period
            timeout = max(0.0, deadline - loop.time())
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=timeout)
                self._wake.clear()
            except asyncio.TimeoutError:
                pass
            event = self._pending_event if self._pending else "POSE"
            advance_pose = self._pending_advance_pose if self._pending else False
            self._pending = False
            self._pending_event = "POSE"
            self._pending_advance_pose = False
            self.client.send(
                position_m=self.position_m,
                orientation_xyzw=self.orientation_xyzw,
                gripper=self.gripper,
                clutch=self.clutch,
                emergency_stop=self.emergency_stop,
                session_active=self.session_active,
                tracking_state=self.tracking_state,
                event=event,
                advance_pose=advance_pose,
            )
            self._datagrams_sent += 1
