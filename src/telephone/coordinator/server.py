"""Top-level coordinator lifecycle without environment/session implementation details."""

from __future__ import annotations

from collections.abc import Callable
from enum import Enum
from threading import Event, RLock
from typing import Any

from telephone.config import RuntimeConfig
from telephone.coordinator.catalog import build_runtime_catalog
from telephone.coordinator.control_plane import CoordinatorControlPlane
from telephone.coordinator.session_manager import SessionManager
from telephone.dashboard.server import DashboardServer
from telephone.errors import LifecycleError
from telephone.protocol.constants import HAPTIC_MODES
from telephone.protocol.messages import ControlEvent, SessionStarted
from telephone.protocol.pairing import PairingCredential, PairingOffer
from telephone.teleop.runner import TeleopRunnerConfig
from telephone.teleop.session import UdpTeleopRuntime, UdpTeleopRuntimeConfig
from telephone.transports.udp import UdpSessionConfig
from telephone.version import __version__


class CoordinatorState(str, Enum):
    STOPPED = "STOPPED"
    STARTING = "STARTING"
    READY = "READY"
    STOPPING = "STOPPING"


class Coordinator:
    def __init__(
        self,
        config: RuntimeConfig,
        *,
        session_runtime_factory: Callable[..., Any] | None = None,
        catalog_transports: tuple[str, ...] | None = None,
        environment_render_mode: str | None = None,
    ):
        self.config = config
        self.sessions = SessionManager()
        transports = ("udp",) if catalog_transports is None else catalog_transports
        self.catalog = build_runtime_catalog(transports=transports, haptic_modes=HAPTIC_MODES)
        def create_udp_session_runtime(*, environment, session_id, credential, config):
            from telephone.datasets.factory import create_session_recorder

            action_config = UdpTeleopRuntimeConfig().action
            recorder = create_session_recorder(
                environment=environment,
                session_config=config,
                dataset_root=self.config.paths.dataset_root,
                transport="udp",
                action_config=action_config,
            )
            udp_runtime_config = UdpTeleopRuntimeConfig(
                session=UdpSessionConfig(
                    bind_host=self.config.udp_bind_host,
                    bind_port=self.config.udp_bind_port,
                    packet_timeout_s=self.config.udp_packet_timeout_s,
                ),
                runner=TeleopRunnerConfig(
                    control_rate_hz=(
                        30.0 if recorder is not None else self.config.teleop_control_rate_hz
                    )
                ),
                action=action_config,
            )
            return UdpTeleopRuntime(
                environment=environment,
                session_id=session_id,
                credential=credential,
                haptics_enabled=config.haptics_enabled,
                recorder=recorder,
                config=udp_runtime_config,
            )

        runtime_factory = (
            create_udp_session_runtime if session_runtime_factory is None else session_runtime_factory
        )

        self.control_plane = CoordinatorControlPlane(
            sessions=self.sessions,
            catalog=self.catalog,
            session_runtime_factory=runtime_factory,
            environment_render_mode=environment_render_mode,
        )
        self._lock = RLock()
        self._stop_event = Event()
        self._state = CoordinatorState.STOPPED
        self.dashboard = DashboardServer(
            host=config.dashboard_host,
            port=config.dashboard_port,
            status_provider=self.status,
        )

    @property
    def state(self) -> CoordinatorState:
        with self._lock:
            return self._state

    def status(self) -> dict[str, Any]:
        control_plane = self.control_plane.status()
        return {
            "version": __version__,
            "state": self.state.value,
            **control_plane,
            "capabilities": {
                "pairing": True,
                "teleoperation": True,
                "recording": True,
            },
        }

    def start(self) -> None:
        with self._lock:
            if self._state is CoordinatorState.READY:
                return
            if self._state is not CoordinatorState.STOPPED:
                raise LifecycleError(f"Cannot start coordinator from {self._state.value}.")
            self._state = CoordinatorState.STARTING
            self._stop_event.clear()
        try:
            self.dashboard.start()
            self.control_plane.start(endpoint="inprocess://telephone")
        except Exception:
            self.control_plane.stop()
            self.dashboard.stop()
            with self._lock:
                self._state = CoordinatorState.STOPPED
            raise
        with self._lock:
            self._state = CoordinatorState.READY

    def request_stop(self) -> None:
        self._stop_event.set()

    def serve_forever(self) -> None:
        self.start()
        try:
            while not self._stop_event.wait(0.5):
                continue
        finally:
            self.stop()

    def stop(self) -> None:
        with self._lock:
            if self._state is CoordinatorState.STOPPED:
                self.sessions.abort_active()
                return
            if self._state is CoordinatorState.STOPPING:
                return
            self._state = CoordinatorState.STOPPING
            self._stop_event.set()
        dashboard_error: Exception | None = None
        try:
            self.control_plane.stop()
        except Exception as error:  # continue closing the dashboard
            dashboard_error = error
        try:
            self.dashboard.stop()
        except Exception as error:  # cleanup must complete state transition
            if dashboard_error is None:
                dashboard_error = error
        finally:
            with self._lock:
                self._state = CoordinatorState.STOPPED
        if dashboard_error is not None:
            raise dashboard_error

    def pairing_offer(self) -> PairingOffer:
        return self.control_plane.pairing_offer()

    def pair_app(
        self,
        *,
        pairing_session_id: str,
        secret: str,
        client_id: str,
    ) -> PairingCredential:
        return self.control_plane.pair_app(
            pairing_session_id=pairing_session_id,
            secret=secret,
            client_id=client_id,
        )

    def runtime_catalog(self, credential: str) -> dict[str, Any]:
        return self.control_plane.get_catalog(credential)

    def start_app_session(self, credential: str, payload: object) -> SessionStarted:
        return self.control_plane.start_session(credential, payload)

    def stop_app_session(self, credential: str, *, session_id: str) -> None:
        self.control_plane.stop_session(credential, session_id=session_id)

    def clear_app_emergency_stop(self, credential: str, *, session_id: str) -> None:
        self.control_plane.clear_emergency_stop(credential, session_id=session_id)

    def app_recording_command(self, credential: str, *, session_id: str, command: str) -> None:
        self.control_plane.recording_command(
            credential,
            session_id=session_id,
            command=command,
        )

    def control_events(self, credential: str, *, after_sequence: int = -1) -> tuple[ControlEvent, ...]:
        return self.control_plane.events(credential, after_sequence=after_sequence)

    def __enter__(self) -> Coordinator:
        self.start()
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.stop()
