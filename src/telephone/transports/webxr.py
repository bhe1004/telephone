"""Authenticated WebXR browser transport normalized to ``TeleopSnapshot``."""

from __future__ import annotations

import asyncio
import hmac
import json
import math
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from importlib import resources
from threading import Event, RLock, Thread
from typing import Any

import numpy as np
from aiohttp import WSMsgType, web

from telephone.datasets.commands import RecordingCommand, RecordingCommandRequest
from telephone.errors import ProtocolError, TransportError
from telephone.protocol.camera import CameraConfigurationRequest, parse_camera_configuration
from telephone.protocol.haptic import HapticState
from telephone.protocol.snapshot import TeleopEvent, TeleopSnapshot, TrackingState
from telephone.utils.thread_safe_latest import ThreadSafeLatest


@dataclass(frozen=True)
class WebXRSessionConfig:
    bind_host: str = "127.0.0.1"
    bind_port: int = 0
    packet_timeout_s: float = 0.2
    max_message_bytes: int = 4096
    heartbeat_s: float = 10.0

    def __post_init__(self) -> None:
        if not self.bind_host:
            raise ValueError("bind_host must be non-empty.")
        if isinstance(self.bind_port, bool) or not 0 <= self.bind_port <= 65535:
            raise ValueError("bind_port must be within [0, 65535].")
        if self.packet_timeout_s <= 0 or self.heartbeat_s <= 0:
            raise ValueError("WebXR timeout values must be positive.")
        if self.max_message_bytes < 512:
            raise ValueError("max_message_bytes must be at least 512.")


@dataclass(frozen=True)
class SettingsRequest:
    """A phone request to change or reset this robot's motion settings."""

    seq: int
    motion: dict[str, float]
    reset: bool = False


@dataclass(frozen=True)
class WebXRSessionMetrics:
    connected: bool
    messages_received: int
    snapshots_published: int
    malformed_messages: int
    feedback_sent: int
    packet_age_s: float | None


class WebXRTeleopSession:
    """One authenticated browser connection feeding the common teleop runner."""

    def __init__(
        self,
        *,
        session_id: str,
        access_token: str,
        recording_enabled: bool = False,
        config: WebXRSessionConfig | None = None,
        clock_ns: Callable[[], int] = time.monotonic_ns,
        arm: str | None = None,
    ) -> None:
        if not session_id or not access_token:
            raise ValueError("session_id and access_token must be non-empty.")
        self.session_id = session_id
        self.arm = arm
        self._access_token = access_token
        # A bimanual session serves one phone per arm from a single server: the
        # first arm's session runs it (the host) and the others attach as peers.
        self._host: WebXRTeleopSession | None = None
        self._peers: list[WebXRTeleopSession] = []
        self.recording_enabled = bool(recording_enabled)
        self.config = WebXRSessionConfig() if config is None else config
        self._clock_ns = clock_ns
        self._latest = ThreadSafeLatest[TeleopSnapshot]()
        self._lock = RLock()
        self._ready = Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._runner: web.AppRunner | None = None
        self._thread: Thread | None = None
        self._websocket: web.WebSocketResponse | None = None
        self._startup_error: BaseException | None = None
        self._worker_error: BaseException | None = None
        self._bound_port: int | None = None
        self._last_received_ns: int | None = None
        self._packet_seq = -1
        self._pose_seq = 0
        self._last_position = np.zeros(3, dtype=np.float64)
        self._last_orientation = np.array([0.0, 0.0, 0.0, 1.0], dtype=np.float64)
        self._last_clutch = False
        self._gripper = 0.0
        self._emergency_stop_latched = False
        self._last_feedback_seq = -1
        self._messages_received = 0
        self._snapshots_published = 0
        self._malformed_messages = 0
        self._feedback_sent = 0
        self._recording_commands: deque[RecordingCommandRequest] = deque()
        self._last_recording_command: dict[str, tuple[int, RecordingCommand]] = {}
        self._stop_requested = False
        self._latest_recording_status: dict[str, Any] | None = None
        self._camera_configurations: deque[CameraConfigurationRequest] = deque()
        self._latest_camera_setup_status: dict[str, Any] | None = None
        self._latest_teleop_status: dict[str, Any] | None = None
        self._settings_requests: deque[SettingsRequest] = deque()
        self._latest_settings_status: dict[str, Any] | None = None
        self._session_info: dict[str, Any] | None = None

    def attach_peer(self, peer: WebXRTeleopSession) -> None:
        """Serve ``peer``'s phone from this session's server, told apart by its token."""
        if peer is self or peer._host is not None or peer._peers:
            raise ValueError("A peer must be a fresh session of its own.")
        if any(hmac.compare_digest(peer._access_token, item._access_token) for item in self._sessions()):
            raise ValueError("Each phone needs its own access token.")
        with self._lock:
            if self._thread is not None:
                raise TransportError("Attach every phone before starting the WebXR server.")
            peer._host = self
            self._peers.append(peer)

    def _sessions(self) -> tuple[WebXRTeleopSession, ...]:
        return (self, *self._peers)

    def _event_loop(self) -> asyncio.AbstractEventLoop | None:
        return self._host._loop if self._host is not None else self._loop

    @property
    def running(self) -> bool:
        if self._host is not None:
            return self._host.running
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    @property
    def bound_address(self) -> tuple[str, int]:
        if self._host is not None:
            return self._host.bound_address
        with self._lock:
            if self._bound_port is None:
                raise TransportError("WebXR session has not started.")
            return self.config.bind_host, self._bound_port

    @property
    def authorized_local_url(self) -> str:
        host, port = self.bound_address
        display_host = "127.0.0.1" if host == "0.0.0.0" else host
        record = "&record=1" if self.recording_enabled else ""
        return f"http://{display_host}:{port}/?token={self._access_token}{record}"

    def authorized_url(self, base_url: str) -> str:
        separator = "&" if "?" in base_url else "?"
        record = "&record=1" if self.recording_enabled else ""
        return f"{base_url}{separator}token={self._access_token}{record}"

    def start(self) -> None:
        if self._host is not None:
            return  # the host's server carries this phone
        with self._lock:
            if self._thread is not None:
                return
            self._ready.clear()
            self._startup_error = None
            self._worker_error = None
            thread = Thread(target=self._run_server, name="telephone-webxr-server", daemon=True)
            self._thread = thread
            thread.start()
        if not self._ready.wait(timeout=3.0):
            self.stop()
            raise TransportError("Timed out while starting the WebXR server.")
        with self._lock:
            error = self._startup_error
        if error is not None:
            self.stop()
            raise TransportError("Could not start the WebXR server.") from error

    def stop(self) -> None:
        if self._host is not None:
            return  # stopped with the host's server
        with self._lock:
            loop = self._loop
            thread = self._thread
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(loop.stop)
        if thread is not None:
            thread.join(timeout=3.0)
            if thread.is_alive():
                raise TransportError("WebXR server did not stop within 3 seconds.")
        with self._lock:
            self._thread = None
            self._loop = None
            self._runner = None
        for session in self._sessions():
            session._clear_connection_state()

    def _clear_connection_state(self) -> None:
        with self._lock:
            self._websocket = None
            self._bound_port = None
            self._last_received_ns = None
            self._latest.clear()
            self._emergency_stop_latched = False
            self._last_feedback_seq = -1
            self._recording_commands.clear()
            self._last_recording_command.clear()
            self._stop_requested = False
            self._latest_recording_status = None
            self._camera_configurations.clear()
            self._latest_camera_setup_status = None
            self._settings_requests.clear()
            self._latest_settings_status = None

    def latest_command(self) -> TeleopSnapshot | None:
        return self._latest.snapshot().value

    def is_timed_out(self) -> bool:
        with self._lock:
            last_received_ns = self._last_received_ns
            connected = self._websocket is not None
        if last_received_ns is None or not connected:
            return True
        return (self._clock_ns() - last_received_ns) / 1e9 > self.config.packet_timeout_s

    def packet_age_s(self) -> float | None:
        with self._lock:
            last_received_ns = self._last_received_ns
        if last_received_ns is None:
            return None
        return max(0.0, (self._clock_ns() - last_received_ns) / 1e9)

    def send_haptic(self, state: HapticState) -> None:
        if state.session_id != self.session_id:
            raise TransportError("Haptic feedback belongs to a different session.")
        with self._lock:
            if state.feedback_seq <= self._last_feedback_seq:
                raise TransportError("Haptic feedback sequence must increase monotonically.")
            self._last_feedback_seq = state.feedback_seq
            loop = self._event_loop()
        payload = state.as_payload()
        payload["type"] = "haptic_state"
        if loop is not None and loop.is_running():
            asyncio.run_coroutine_threadsafe(self._send_feedback(payload), loop)

    def send_recording_status(self, payload: dict[str, Any]) -> None:
        if not self.recording_enabled:
            return
        with self._lock:
            self._latest_recording_status = dict(payload)
            loop = self._event_loop()
        if loop is not None and loop.is_running():
            asyncio.run_coroutine_threadsafe(self._send_feedback(payload), loop)

    def send_teleop_status(self, payload: dict[str, Any]) -> None:
        """Forward the runner's safety state and reason so the phone can show it."""
        with self._lock:
            self._latest_teleop_status = dict(payload)
            loop = self._event_loop()
        if loop is not None and loop.is_running():
            asyncio.run_coroutine_threadsafe(self._send_feedback(dict(payload)), loop)

    def send_settings_status(self, payload: dict[str, Any]) -> None:
        """Send the phone its settings screen; a reconnecting phone gets it again."""
        with self._lock:
            # A replay must not re-acknowledge an old request or repeat its error.
            self._latest_settings_status = {**payload, "ack_seq": None, "error": None}
            loop = self._event_loop()
        if loop is not None and loop.is_running():
            asyncio.run_coroutine_threadsafe(self._send_feedback(dict(payload)), loop)

    def send_session_info(self, payload: dict[str, Any]) -> None:
        """What the phone's start screen names: task, robot and mode."""
        message = {**payload, "type": "session_info"}
        with self._lock:
            self._session_info = message
            loop = self._event_loop()
        if loop is not None and loop.is_running():
            asyncio.run_coroutine_threadsafe(self._send_feedback(dict(message)), loop)

    def drain_settings_requests(self) -> tuple[SettingsRequest, ...]:
        with self._lock:
            requests = tuple(self._settings_requests)
            self._settings_requests.clear()
        return requests

    def drain_recording_commands(self) -> tuple[RecordingCommandRequest, ...]:
        with self._lock:
            commands = tuple(self._recording_commands)
            self._recording_commands.clear()
        return commands

    def drain_camera_configurations(self) -> tuple[CameraConfigurationRequest, ...]:
        with self._lock:
            configurations = tuple(self._camera_configurations)
            self._camera_configurations.clear()
        return configurations

    @property
    def stop_requested(self) -> bool:
        """True once the phone asks the PC to end and finalize the session."""
        with self._lock:
            return self._stop_requested

    def send_camera_setup_status(
        self,
        state: str,
        *,
        camera_ids: tuple[str, ...] = (),
        error: str | None = None,
    ) -> None:
        payload = {
            "type": "camera_setup_status",
            "state": state,
            "camera_ids": list(camera_ids),
            "error": error,
        }
        with self._lock:
            self._latest_camera_setup_status = payload
            loop = self._event_loop()
        if loop is not None and loop.is_running():
            asyncio.run_coroutine_threadsafe(self._send_feedback(payload), loop)

    def next_feedback_sequence(self) -> int:
        with self._lock:
            return self._last_feedback_seq + 1

    def clear_emergency_stop(self) -> None:
        with self._lock:
            self._emergency_stop_latched = False
            latest = self._latest.snapshot().value
            if latest is not None:
                self._latest.publish(replace(latest, emergency_stop=False))

    def raise_worker_error(self) -> None:
        with self._lock:
            error = self._worker_error
        if error is not None:
            raise TransportError("WebXR server worker failed.") from error

    def metrics(self) -> WebXRSessionMetrics:
        with self._lock:
            return WebXRSessionMetrics(
                connected=self._websocket is not None,
                messages_received=self._messages_received,
                snapshots_published=self._snapshots_published,
                malformed_messages=self._malformed_messages,
                feedback_sent=self._feedback_sent,
                packet_age_s=self.packet_age_s(),
            )

    def ingest_message(self, payload: object) -> None:
        """Validate one browser message and publish a normalized latest snapshot."""
        with self._lock:
            self._messages_received += 1
        if isinstance(payload, dict) and payload.get("type") == "webxr_recording":
            try:
                self._ingest_recording_command(payload)
            except (ProtocolError, ValueError, TypeError):
                with self._lock:
                    self._malformed_messages += 1
            return
        if isinstance(payload, dict) and payload.get("type") == "webxr_camera_config":
            try:
                configuration = parse_camera_configuration(payload)
            except (ProtocolError, ValueError, TypeError):
                with self._lock:
                    self._malformed_messages += 1
            else:
                with self._lock:
                    self._camera_configurations.append(configuration)
            return
        if isinstance(payload, dict) and payload.get("type") == "webxr_settings":
            try:
                request = self._parse_settings_request(payload)
            except (ProtocolError, ValueError, TypeError):
                with self._lock:
                    self._malformed_messages += 1
            else:
                with self._lock:
                    self._settings_requests.append(request)
            return
        if isinstance(payload, dict) and payload.get("type") == "webxr_stop_session":
            try:
                self._ingest_stop_session(payload)
            except (ProtocolError, ValueError, TypeError):
                with self._lock:
                    self._malformed_messages += 1
            return
        try:
            snapshot = self._snapshot_from_payload(payload)
        except (ProtocolError, ValueError, TypeError):
            with self._lock:
                self._malformed_messages += 1
            return
        self._publish(snapshot)

    def _ingest_recording_command(self, payload: dict[str, Any]) -> None:
        if not self.recording_enabled:
            raise ProtocolError("This WebXR session is not in Record mode.")
        allowed = {"type", "protocol_version", "command", "command_seq", "command_client_id"}
        if set(payload) - allowed:
            raise ProtocolError("WebXR recording command contains unknown fields.")
        if payload.get("protocol_version") != 1:
            raise ProtocolError("Unsupported WebXR recording protocol version.")
        sequence = payload.get("command_seq")
        if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 0:
            raise ProtocolError("command_seq must be a non-negative integer.")
        client_id = payload.get("command_client_id")
        if (
            not isinstance(client_id, str)
            or not 8 <= len(client_id) <= 128
            or not all(character.isalnum() or character in "-_" for character in client_id)
        ):
            raise ProtocolError("command_client_id must be an 8-128 character identifier.")
        try:
            command = RecordingCommand(payload.get("command"))
        except ValueError as error:
            raise ProtocolError("Unsupported WebXR recording command.") from error
        with self._lock:
            previous = self._last_recording_command.get(client_id)
            if previous is not None and sequence < previous[0]:
                return
            duplicate = previous is not None and sequence == previous[0]
            if duplicate and command is not previous[1]:
                raise ProtocolError("A recording command sequence cannot be reused for another command.")
            if not duplicate:
                self._last_recording_command[client_id] = (sequence, command)
            self._recording_commands.append(
                RecordingCommandRequest(
                    command=command,
                    client_id=client_id,
                    command_seq=sequence,
                    duplicate=duplicate,
                )
            )

    @staticmethod
    def _parse_settings_request(payload: dict[str, Any]) -> SettingsRequest:
        """Check the message's shape; the values themselves are judged by the PC's limits."""
        allowed = {"type", "protocol_version", "settings_seq", "motion", "reset"}
        if set(payload) - allowed:
            raise ProtocolError("WebXR settings message contains unknown fields.")
        if payload.get("protocol_version") != 1:
            raise ProtocolError("Unsupported WebXR settings protocol version.")
        sequence = payload.get("settings_seq")
        if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 0:
            raise ProtocolError("settings_seq must be a non-negative integer.")
        reset = payload.get("reset", False)
        if not isinstance(reset, bool):
            raise ProtocolError("reset must be a boolean.")
        motion = payload.get("motion", {})
        if not isinstance(motion, dict) or len(motion) > 16:
            raise ProtocolError("motion must be an object of settings.")
        values: dict[str, float] = {}
        for name, value in motion.items():
            if not isinstance(name, str) or isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ProtocolError("motion settings must map names to numbers.")
            if not math.isfinite(value):
                raise ProtocolError("motion settings must be finite.")
            values[name] = float(value)
        if reset == bool(values):
            raise ProtocolError("Send either motion settings or reset, not both or neither.")
        return SettingsRequest(seq=sequence, motion=values, reset=reset)

    def _ingest_stop_session(self, payload: dict[str, Any]) -> None:
        allowed = {"type", "protocol_version"}
        if set(payload) - allowed:
            raise ProtocolError("WebXR stop-session contains unknown fields.")
        if payload.get("protocol_version") != 1:
            raise ProtocolError("Unsupported WebXR stop-session protocol version.")
        with self._lock:
            self._stop_requested = True

    def _snapshot_from_payload(self, payload: object) -> TeleopSnapshot:
        if not isinstance(payload, dict):
            raise ProtocolError("WebXR control message must be an object.")
        allowed = {
            "type",
            "protocol_version",
            "source_timestamp_ns",
            "position_m",
            "orientation_xyzw",
            "tracking",
            "clutch",
            "gripper",
            "emergency_stop",
            "event",
        }
        if set(payload) - allowed:
            raise ProtocolError("WebXR control message contains unknown fields.")
        if payload.get("type") != "webxr_control" or payload.get("protocol_version") != 1:
            raise ProtocolError("Unsupported WebXR control message type or version.")
        tracking = payload.get("tracking")
        clutch = payload.get("clutch")
        emergency_stop = payload.get("emergency_stop", False)
        if not isinstance(tracking, bool) or not isinstance(clutch, bool):
            raise ProtocolError("tracking and clutch must be booleans.")
        if not isinstance(emergency_stop, bool):
            raise ProtocolError("emergency_stop must be a boolean.")
        gripper = payload.get("gripper", self._gripper)
        if isinstance(gripper, bool) or not isinstance(gripper, (int, float)):
            raise ProtocolError("gripper must be numeric.")
        gripper = float(gripper)
        if not math.isfinite(gripper) or not 0.0 <= gripper <= 1.0:
            raise ProtocolError("gripper must be within [0, 1].")
        source_timestamp_ns = payload.get("source_timestamp_ns")
        if (
            isinstance(source_timestamp_ns, bool)
            or not isinstance(source_timestamp_ns, int)
            or source_timestamp_ns < 0
        ):
            raise ProtocolError("source_timestamp_ns must be non-negative integer nanoseconds.")

        event_text = payload.get("event", "POSE")
        try:
            event = TeleopEvent(event_text)
        except ValueError as error:
            raise ProtocolError("Unsupported WebXR event.") from error
        if event in {TeleopEvent.SESSION_STARTED, TeleopEvent.SESSION_STOPPED}:
            raise ProtocolError("Browser clients cannot own session lifecycle events.")

        with self._lock:
            position = self._last_position.copy()
            orientation = self._last_orientation.copy()
            if tracking:
                position = self._vector(payload.get("position_m"), 3, "position_m")
                orientation = self._vector(payload.get("orientation_xyzw"), 4, "orientation_xyzw")
                norm = float(np.linalg.norm(orientation))
                if not 0.9 <= norm <= 1.1:
                    raise ProtocolError("orientation_xyzw must be a unit quaternion.")
                orientation /= norm
                self._last_position = position.copy()
                self._last_orientation = orientation.copy()
                self._pose_seq += 1
            elif event not in {TeleopEvent.TRACKING_LOST, TeleopEvent.APP_BACKGROUND}:
                event = TeleopEvent.TRACKING_LOST
            if not tracking:
                clutch = False
            if emergency_stop or event is TeleopEvent.EMERGENCY_STOP:
                self._emergency_stop_latched = True
                event = TeleopEvent.EMERGENCY_STOP
                clutch = False
            if self._emergency_stop_latched:
                emergency_stop = True
            if tracking and event is TeleopEvent.POSE:
                if clutch and not self._last_clutch:
                    event = TeleopEvent.CLUTCH_PRESSED
                elif not clutch and self._last_clutch:
                    event = TeleopEvent.CLUTCH_RELEASED
            self._last_clutch = clutch
            self._gripper = gripper
            self._packet_seq += 1
            packet_seq = self._packet_seq
            pose_seq = self._pose_seq

        return TeleopSnapshot(
            packet_seq=packet_seq,
            pose_seq=pose_seq,
            received_timestamp_ns=self._clock_ns(),
            source_timestamp_ns=source_timestamp_ns,
            session_id=self.session_id,
            session_active=True,
            clutch=clutch,
            emergency_stop=emergency_stop,
            position_m=position,
            orientation_xyzw=orientation,
            gripper=gripper,
            tracking_state=TrackingState.TRACKING if tracking else TrackingState.PAUSED,
            event=event,
        )

    @staticmethod
    def _vector(value: object, length: int, name: str) -> np.ndarray:
        if not isinstance(value, list) or len(value) != length:
            raise ProtocolError(f"{name} must be an array of length {length}.")
        if any(isinstance(item, bool) or not isinstance(item, (int, float)) for item in value):
            raise ProtocolError(f"{name} must contain numbers.")
        result = np.asarray(value, dtype=np.float64)
        if not np.all(np.isfinite(result)):
            raise ProtocolError(f"{name} must contain finite values.")
        return result

    def _publish(self, snapshot: TeleopSnapshot) -> None:
        with self._lock:
            self._last_received_ns = snapshot.received_timestamp_ns
            self._snapshots_published += 1
        self._latest.publish(snapshot)

    def _publish_session_started(self) -> None:
        with self._lock:
            self._packet_seq += 1
            snapshot = TeleopSnapshot(
                packet_seq=self._packet_seq,
                pose_seq=self._pose_seq,
                received_timestamp_ns=self._clock_ns(),
                source_timestamp_ns=self._clock_ns(),
                session_id=self.session_id,
                session_active=True,
                clutch=False,
                emergency_stop=self._emergency_stop_latched,
                position_m=self._last_position,
                orientation_xyzw=self._last_orientation,
                gripper=self._gripper,
                tracking_state=TrackingState.PAUSED,
                event=TeleopEvent.SESSION_STARTED,
            )
        self._publish(snapshot)

    def _publish_disconnected(self) -> None:
        with self._lock:
            self._packet_seq += 1
            self._last_clutch = False
            snapshot = TeleopSnapshot(
                packet_seq=self._packet_seq,
                pose_seq=self._pose_seq,
                received_timestamp_ns=self._clock_ns(),
                source_timestamp_ns=None,
                session_id=self.session_id,
                session_active=False,
                clutch=False,
                emergency_stop=self._emergency_stop_latched,
                position_m=self._last_position,
                orientation_xyzw=self._last_orientation,
                gripper=self._gripper,
                tracking_state=TrackingState.STOPPED,
                event=TeleopEvent.SESSION_STOPPED,
            )
        self._publish(snapshot)

    def _run_server(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        with self._lock:
            self._loop = loop
        try:
            loop.run_until_complete(self._start_async())
            self._ready.set()
            loop.run_forever()
        except BaseException as error:
            with self._lock:
                if self._bound_port is None:
                    self._startup_error = error
                else:
                    self._worker_error = error
            self._ready.set()
        finally:
            if self._runner is not None:
                loop.run_until_complete(self._runner.cleanup())
            loop.close()

    async def _start_async(self) -> None:
        app = web.Application(client_max_size=self.config.max_message_bytes)
        app.router.add_get("/", self._handle_index)
        app.router.add_get("/ws", self._handle_websocket)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, self.config.bind_host, self.config.bind_port)
        await site.start()
        server = site._server  # aiohttp exposes the bound sockets on its running site.
        if server is None or not server.sockets:
            await runner.cleanup()
            raise RuntimeError("WebXR server did not expose a listening socket.")
        with self._lock:
            self._runner = runner
            self._bound_port = int(server.sockets[0].getsockname()[1])

    async def _handle_index(self, request: web.Request) -> web.StreamResponse:
        if self._session_for(request) is None:
            raise web.HTTPForbidden(text="Invalid or missing Telephone QR token.")
        page = (
            resources.files("telephone.transports.static").joinpath("webxr.html").read_text(encoding="utf-8")
        )
        return web.Response(text=page, content_type="text/html")

    async def _handle_websocket(self, request: web.Request) -> web.StreamResponse:
        session = self._session_for(request)
        if session is None:
            raise web.HTTPForbidden(text="Invalid or missing Telephone QR token.")
        return await session._serve_websocket(request)

    async def _serve_websocket(self, request: web.Request) -> web.StreamResponse:
        with self._lock:
            if self._websocket is not None:
                raise web.HTTPConflict(text="A phone is already connected to this session.")
        ws = web.WebSocketResponse(
            max_msg_size=self.config.max_message_bytes,
            heartbeat=self.config.heartbeat_s,
        )
        await ws.prepare(request)
        with self._lock:
            self._websocket = ws
            recording_status = self._latest_recording_status
            camera_setup_status = self._latest_camera_setup_status
            teleop_status = self._latest_teleop_status
            settings_status = self._latest_settings_status
            session_info = self._session_info
        self._publish_session_started()
        if session_info is not None:
            await ws.send_json(session_info)
        if settings_status is not None:
            await ws.send_json(settings_status)
        if recording_status is not None:
            await ws.send_json(recording_status)
        if camera_setup_status is not None:
            await ws.send_json(camera_setup_status)
        if teleop_status is not None:
            await ws.send_json(teleop_status)
        try:
            async for message in ws:
                if message.type is not WSMsgType.TEXT:
                    continue
                try:
                    payload = json.loads(message.data)
                except json.JSONDecodeError:
                    with self._lock:
                        self._messages_received += 1
                        self._malformed_messages += 1
                    continue
                self.ingest_message(payload)
        finally:
            with self._lock:
                if self._websocket is ws:
                    self._websocket = None
            self._publish_disconnected()
        return ws

    def _session_for(self, request: web.Request) -> WebXRTeleopSession | None:
        """The session whose phone holds this request's token, if any."""
        token = request.query.get("token", "")
        found = None
        for session in self._sessions():
            # Compare against every token so timing does not reveal which matched.
            if hmac.compare_digest(token, session._access_token):
                found = session
        return found

    async def _send_feedback(self, payload: dict[str, Any]) -> None:
        with self._lock:
            websocket = self._websocket
        if websocket is None or websocket.closed:
            return
        try:
            await websocket.send_json(payload)
        except (ConnectionError, RuntimeError):
            return
        with self._lock:
            self._feedback_sent += 1

    def __enter__(self) -> WebXRTeleopSession:
        self.start()
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.stop()
