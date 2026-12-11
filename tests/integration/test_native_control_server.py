from __future__ import annotations

import asyncio
import hmac
import threading
import time
from dataclasses import dataclass
from typing import Any

import aiohttp
import pytest

from telephone.conformance.native_mock_client import NativeMockClient
from telephone.coordinator.catalog import build_runtime_catalog
from telephone.coordinator.native_control_server import NativeControlServer, NativeControlServerConfig
from telephone.errors import AuthenticationError, RecordingError
from telephone.protocol.messages import SessionStarted
from telephone.protocol.pairing import PairingCredential, PairingManager


@dataclass
class _FakeBackend:
    pairing: PairingManager
    active_session: dict[str, Any] | None = None
    clear_calls: int = 0
    camera_calls: int = 0
    recording_calls: int = 0
    stop_calls: int = 0
    clear_gate: threading.Event | None = None
    fail_finalize: bool = False

    def pair_app(
        self,
        *,
        pairing_session_id: str,
        secret: str,
        client_id: str,
    ) -> PairingCredential:
        return self.pairing.pair(
            pairing_session_id=pairing_session_id,
            secret=secret,
            client_id=client_id,
        )

    def authenticate_app(self, credential: str, *, client_id: str) -> PairingCredential:
        authenticated = self.pairing.authenticate(credential)
        if not hmac.compare_digest(authenticated.client_id, client_id):
            raise AuthenticationError("Missing or invalid app credential.")
        return authenticated

    def runtime_catalog(self, credential: str) -> dict[str, Any]:
        self.pairing.authenticate(credential)
        return build_runtime_catalog(transports=("udp",)).as_dict()

    def start_app_session(self, credential: str, payload: object) -> SessionStarted:
        self.pairing.authenticate(credential)
        assert isinstance(payload, dict)
        started = SessionStarted(
            session_id="session-0123456789abcdef0123456789abcdef",
            request_id=str(payload["request_id"]),
            state="RUNNING",
            environment=str(payload["environment"]),
            robot=str(payload["robot"]),
            mode=str(payload["mode"]),
            transport={"type": "udp", "port": 5555},
        )
        self.active_session = {
            "id": started.session_id,
            "environment": started.environment,
            "robot": started.robot,
            "mode": started.mode,
            "observations": list(payload.get("observations", [])),
            "teleop": {
                "runner": {
                    "safety_state": "READY",
                    "safety_reason": "clutch_released",
                    "packet_age_s": 0.01,
                    "steps": 3,
                    "pose_applied_steps": 1,
                    "last_ee_position": [0.4, 0.0, 0.3],
                    "haptic_mode": "NONE",
                    "haptic_intensity": 0.0,
                }
            },
        }
        return started

    def clear_app_emergency_stop(self, credential: str, *, session_id: str) -> None:
        self.pairing.authenticate(credential)
        if self.active_session is None or self.active_session["id"] != session_id:
            raise AuthenticationError("The requested session is not owned by this app.")
        self.clear_calls += 1
        if self.clear_gate is not None:
            assert self.clear_gate.wait(timeout=2.0)
        runner = self.active_session["teleop"]["runner"]
        runner["safety_state"] = "PAUSED"
        runner["safety_reason"] = "emergency_stop_cleared_release_clutch"

    def configure_app_cameras(
        self,
        credential: str,
        *,
        session_id: str,
        camera_ids: tuple[str, ...],
        adjust_on_pc: bool,
    ) -> dict[str, Any]:
        self.pairing.authenticate(credential)
        if self.active_session is None or self.active_session["id"] != session_id:
            raise AuthenticationError("The requested session is not owned by this app.")
        self.camera_calls += 1
        status = {
            "state": "COMPLETE",
            "camera_ids": list(camera_ids),
            "error": None,
        }
        self.active_session["teleop"]["camera_setup"] = status
        return status

    def execute_app_recording_command(
        self,
        credential: str,
        *,
        session_id: str,
        command: str,
        client_id: str,
        command_seq: int,
    ) -> dict[str, Any]:
        self.pairing.authenticate(credential)
        if self.active_session is None or self.active_session["id"] != session_id:
            raise AuthenticationError("The requested session is not owned by this app.")
        self.recording_calls += 1
        state = "ARMED" if command == "START_EPISODE" else "READY"
        recording = {
            "state": state,
            "frames": 0,
            "completed_episodes": 0,
            "target_episodes": 1,
            "success": False,
            "error": None,
        }
        self.active_session["teleop"]["recording"] = recording
        return {"recording_state": state, **recording, "accepted": True}

    def stop_app_session(self, credential: str, *, session_id: str) -> None:
        self.pairing.authenticate(credential)
        if self.active_session is None or self.active_session["id"] != session_id:
            raise AuthenticationError("The requested session is not owned by this app.")
        self.stop_calls += 1
        self.active_session = None
        if self.fail_finalize:
            raise RecordingError("simulated dataset finalize failure")

    def status(self) -> dict[str, Any]:
        return {"active_session": self.active_session}


def _server() -> tuple[NativeControlServer, PairingManager]:
    pairing = PairingManager()
    server = NativeControlServer(
        backend=_FakeBackend(pairing),
        config=NativeControlServerConfig(
            bind_host="127.0.0.1",
            bind_port=0,
            advertised_host="127.0.0.1",
        ),
    )
    server.start()
    pairing.start(endpoint=server.endpoint)
    return server, pairing


async def _receive_json(websocket: aiohttp.ClientWebSocketResponse) -> dict[str, Any]:
    message = await websocket.receive(timeout=2.0)
    assert message.type is aiohttp.WSMsgType.TEXT
    return message.json()


async def _receive_type(
    websocket: aiohttp.ClientWebSocketResponse,
    message_type: str,
) -> dict[str, Any]:
    for _ in range(20):
        payload = await _receive_json(websocket)
        if payload.get("type") == message_type:
            return payload
    raise AssertionError(f"Did not receive {message_type}.")


def _wait_for_metrics(
    server: NativeControlServer,
    predicate: Any,
    *,
    timeout_s: float = 2.0,
) -> Any:
    """Return metrics once the server thread has caught up with the client side.

    Closing a websocket on the client returns before the server handler has run
    its disconnect cleanup, so metrics read immediately afterwards can still show
    the previous connection.
    """
    deadline = time.monotonic() + timeout_s
    metrics = server.metrics()
    while not predicate(metrics) and time.monotonic() < deadline:
        time.sleep(0.01)
        metrics = server.metrics()
    return metrics


def test_pinned_wss_pair_catalog_reconnect_and_single_client_policy() -> None:
    server, pairing = _server()
    qr = server.pairing_qr(pairing.current_offer())
    client_id = "galaxy-client-0123456789abcdef"

    async def scenario() -> None:
        fingerprint = aiohttp.Fingerprint(bytes.fromhex(qr.certificate_sha256))
        async with aiohttp.ClientSession() as client:
            async with client.ws_connect(qr.endpoint, ssl=fingerprint) as websocket:
                with pytest.raises(aiohttp.WSServerHandshakeError) as second:
                    await client.ws_connect(qr.endpoint, ssl=fingerprint)
                assert second.value.status == 409

                await websocket.send_json(
                    {
                        "type": "native_pairing_request",
                        "protocol_version": 1,
                        "request_id": "request-pair-001",
                        "pairing_session_id": qr.pairing_session_id,
                        "secret": qr.secret,
                        "client_id": client_id,
                    }
                )
                accepted = await _receive_json(websocket)
                status = await _receive_json(websocket)
                assert accepted["type"] == "native_pairing_accepted"
                assert status["type"] == "native_app_status"
                credential = accepted["credential"]

                await websocket.send_json(
                    {
                        "type": "native_catalog_request",
                        "protocol_version": 1,
                        "request_id": "request-catalog-001",
                    }
                )
                catalog = await _receive_json(websocket)
                assert catalog["catalog"]["capabilities"]["transports"] == ["udp"]

                await websocket.send_json(
                    {
                        "type": "start_session",
                        "protocol_version": 1,
                        "session_config_version": 1,
                        "request_id": "request-session-001",
                        "environment": "LiftCube-v0",
                        "robot": "Franka-v0",
                        "mode": "teleop",
                        "haptics_enabled": True,
                        "observations": ["state"],
                    }
                )
                started = await _receive_json(websocket)
                running = await _receive_json(websocket)
                assert started["type"] == "native_session_started"
                assert started["transport"] == {
                    "type": "udp",
                    "host": "127.0.0.1",
                    "port": 5555,
                    "packet_timeout_ms": 200,
                    "recommended_rate_hz": 50,
                    "burst_rate_hz": 100,
                }
                assert running["session_state"] == "RUNNING"
                assert running["teleop"]["safety_state"] == "READY"

                command = {
                    "type": "native_control_command",
                    "protocol_version": 1,
                    "request_id": "request-clear-estop-001",
                    "client_id": client_id,
                    "command_seq": 0,
                    "session_id": started["session_id"],
                    "command": "CLEAR_EMERGENCY_STOP",
                    "payload": {},
                }
                await websocket.send_json(command)
                accepted_command = await _receive_type(websocket, "native_command_ack")
                assert accepted_command["status"] == "ACCEPTED"
                executed = await _receive_type(websocket, "native_command_ack")
                assert executed["status"] == "EXECUTED"
                assert executed["duplicate"] is False

                await websocket.send_json(command)
                duplicate = await _receive_type(websocket, "native_command_ack")
                assert duplicate["status"] == "EXECUTED"
                assert duplicate["duplicate"] is True
                assert server.backend.clear_calls == 1

            async with client.ws_connect(qr.endpoint, ssl=fingerprint) as websocket:
                await websocket.send_json(
                    {
                        "type": "native_pairing_request",
                        "protocol_version": 1,
                        "request_id": "request-pair-replay",
                        "pairing_session_id": qr.pairing_session_id,
                        "secret": qr.secret,
                        "client_id": client_id,
                    }
                )
                replayed = await _receive_json(websocket)
                assert replayed["error"]["code"] == "PAIRING_REJECTED"

            async with client.ws_connect(qr.endpoint, ssl=fingerprint) as websocket:
                await websocket.send_json(
                    {
                        "type": "native_authentication_request",
                        "protocol_version": 1,
                        "request_id": "request-auth-001",
                        "client_id": client_id,
                        "credential": credential,
                    }
                )
                authenticated = await _receive_json(websocket)
                status = await _receive_json(websocket)
                assert authenticated["type"] == "native_authentication_accepted"
                assert status["session_state"] == "RUNNING"

    try:
        asyncio.run(scenario())
        metrics = _wait_for_metrics(server, lambda current: not current.authenticated)
        assert metrics.rejected_connections == 1
        assert metrics.authenticated is False
    finally:
        server.stop()


def test_invalid_pin_and_credentials_are_rejected_without_secret_leak() -> None:
    server, pairing = _server()
    qr = server.pairing_qr(pairing.current_offer())

    async def scenario() -> None:
        async with aiohttp.ClientSession() as client:
            with pytest.raises(aiohttp.ServerFingerprintMismatch):
                await client.ws_connect(qr.endpoint, ssl=aiohttp.Fingerprint(b"\x00" * 32))

            fingerprint = aiohttp.Fingerprint(bytes.fromhex(qr.certificate_sha256))
            with pytest.raises(aiohttp.WSServerHandshakeError) as browser_origin:
                await client.ws_connect(
                    qr.endpoint,
                    ssl=fingerprint,
                    headers={"Origin": "https://untrusted.example"},
                )
            assert browser_origin.value.status == 403
            with pytest.raises(aiohttp.WSServerHandshakeError) as credential_in_url:
                await client.ws_connect(qr.endpoint + "?credential=forbidden", ssl=fingerprint)
            assert credential_in_url.value.status == 400

            async with client.ws_connect(qr.endpoint, ssl=fingerprint) as websocket:
                await websocket.send_json(
                    {
                        "type": "native_pairing_request",
                        "protocol_version": 1,
                        "request_id": "request-pair-invalid",
                        "pairing_session_id": qr.pairing_session_id,
                        "secret": "x" * 48,
                        "client_id": "galaxy-client-0123456789abcdef",
                    }
                )
                rejected = await _receive_json(websocket)
                assert rejected["error"]["code"] == "PAIRING_REJECTED"
                assert qr.secret not in str(rejected)
                closed = await websocket.receive(timeout=2.0)
                assert closed.type in {aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED}

            async with client.ws_connect(qr.endpoint, ssl=fingerprint) as websocket:
                await websocket.send_json(
                    {
                        "type": "native_authentication_request",
                        "protocol_version": 1,
                        "request_id": "request-auth-invalid",
                        "client_id": "galaxy-client-0123456789abcdef",
                        "credential": "x" * 64,
                    }
                )
                rejected = await _receive_json(websocket)
                assert rejected["type"] == "native_authentication_rejected"
                assert rejected["error"]["recoverable"] is False

    try:
        asyncio.run(scenario())
        assert server.metrics().authentication_failures == 2
    finally:
        server.stop()


def test_shutdown_closes_an_open_unauthenticated_socket_within_bound() -> None:
    server, pairing = _server()
    qr = server.pairing_qr(pairing.current_offer())

    async def scenario() -> None:
        fingerprint = aiohttp.Fingerprint(bytes.fromhex(qr.certificate_sha256))
        async with aiohttp.ClientSession() as client:
            websocket = await client.ws_connect(qr.endpoint, ssl=fingerprint)
            started = time.monotonic()
            await asyncio.to_thread(server.stop)
            assert time.monotonic() - started < 3.0
            message = await websocket.receive(timeout=2.0)
            assert message.type in {aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED}

    try:
        asyncio.run(scenario())
        assert not server.running
    finally:
        server.stop()


def test_camera_record_and_finalize_commands_are_deduplicated_and_authoritative() -> None:
    server, pairing = _server()
    client = NativeMockClient(server.pairing_qr(pairing.current_offer()).to_uri())

    async def scenario() -> None:
        try:
            await client.pair()
            await client.get_catalog()
            started = await client.start_session(
                {
                    "type": "start_session",
                    "protocol_version": 1,
                    "session_config_version": 1,
                    "request_id": "request-record-session-001",
                    "environment": "LiftCube-v0",
                    "robot": "Franka-v0",
                    "mode": "record",
                    "haptics_enabled": False,
                    "observations": ["state", "front"],
                    "task": "Lift the cube",
                    "episodes": 1,
                    "dataset_profile": "default",
                    "dataset_name": "native_fake_record",
                }
            )
            assert started["state"] == "PREPARING"

            configure = client.build_command(
                "CONFIGURE_CAMERAS",
                payload={"camera_ids": ["front"], "adjust_on_pc": False},
            )
            configured = await client.send_command(configure)
            assert configured["status"] == "EXECUTED"
            assert configured["detail"]["camera_setup_state"] == "COMPLETE"
            duplicate = await client.send_command(configure)
            assert duplicate["status"] == "EXECUTED"
            assert duplicate["duplicate"] is True
            assert server.backend.camera_calls == 1

            armed = await client.send_command(client.build_command("START_EPISODE"))
            assert armed["status"] == "EXECUTED"
            assert armed["detail"]["recording_state"] == "ARMED"

            stopped = await client.send_command(client.build_command("STOP_SESSION"))
            assert stopped["status"] == "EXECUTED"
            assert stopped["detail"]["finalization_state"] == "SUCCEEDED"
            final = await client.wait_for_status(
                lambda item: item["finalization"]["state"] == "SUCCEEDED"
            )
            assert final["session_id"] == started["session_id"]
            assert final["session_state"] == "STOPPED"
            assert final["camera_setup"]["state"] == "COMPLETE"
            assert server.backend.recording_calls == 1
            assert server.backend.stop_calls == 1
        finally:
            await client.close()

    try:
        asyncio.run(scenario())
    finally:
        server.stop()


def test_pending_command_survives_reconnect_and_finalize_failure_never_reports_success() -> None:
    server, pairing = _server()
    backend = server.backend
    assert isinstance(backend, _FakeBackend)
    backend.clear_gate = threading.Event()
    backend.fail_finalize = True
    client = NativeMockClient(server.pairing_qr(pairing.current_offer()).to_uri())

    async def scenario() -> None:
        try:
            await client.pair()
            await client.get_catalog()
            started = await client.start_session(
                {
                    "type": "start_session",
                    "protocol_version": 1,
                    "session_config_version": 1,
                    "request_id": "request-finalize-failure-001",
                    "environment": "LiftCube-v0",
                    "robot": "Franka-v0",
                    "mode": "record",
                    "haptics_enabled": False,
                    "observations": ["state"],
                    "task": "Lift the cube",
                    "episodes": 1,
                    "dataset_profile": "default",
                    "dataset_name": "native_finalize_failure",
                }
            )

            clear = client.build_command("CLEAR_EMERGENCY_STOP")
            accepted = await client.send_command_once(clear)
            assert accepted["status"] == "ACCEPTED"
            await client.reconnect()

            async def release_execution() -> None:
                await asyncio.sleep(0.05)
                assert backend.clear_gate is not None
                backend.clear_gate.set()

            release = asyncio.create_task(release_execution())
            replayed = await client.send_command(clear)
            await release
            assert replayed["status"] == "EXECUTED"
            assert replayed["duplicate"] is False
            assert backend.clear_calls == 1

            failed = await client.send_command(client.build_command("STOP_SESSION"))
            assert failed["status"] == "FAILED"
            assert failed["detail"]["finalization_state"] == "FAILED"
            assert failed["error"]["code"] == "DATASET_FINALIZE_FAILED"
            final = await client.wait_for_status(
                lambda status: status["finalization"]["state"] == "FAILED"
            )
            assert final["session_id"] == started["session_id"]
            assert final["session_state"] == "ERROR"
            assert final["finalization"]["state"] != "SUCCEEDED"
            assert final["error"] is not None
        finally:
            if backend.clear_gate is not None:
                backend.clear_gate.set()
            await client.close()

    try:
        asyncio.run(scenario())
    finally:
        server.stop()
