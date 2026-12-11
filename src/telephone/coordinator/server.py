"""Top-level coordinator lifecycle without environment/session implementation details."""

from __future__ import annotations

from collections.abc import Callable
from enum import Enum
from threading import Event, RLock
from typing import Any

from telephone.config import (
    RuntimeConfig,
    apply_dashboard_settings,
    dashboard_settings,
    save_config,
)
from telephone.coordinator.catalog import build_runtime_catalog
from telephone.coordinator.control_plane import CoordinatorControlPlane
from telephone.coordinator.native_control_server import (
    NativeControlServer,
    NativeControlServerConfig,
)
from telephone.coordinator.session_manager import SessionManager
from telephone.dashboard.server import DashboardServer
from telephone.errors import LifecycleError
from telephone.protocol.constants import HAPTIC_MODES
from telephone.protocol.messages import ControlEvent, SessionStarted
from telephone.protocol.pairing import PairingCredential, PairingOffer
from telephone.teleop.operator_settings import (
    PHONE_MOTION_LIMITS,
    RobotProfileStore,
    resolve_action_config,
)
from telephone.teleop.runner import TeleopRunnerConfig
from telephone.teleop.session import UdpTeleopRuntime, UdpTeleopRuntimeConfig
from telephone.transports.network import select_advertised_host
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
        native_control_enabled: bool = True,
    ):
        self.config = config
        self.sessions = SessionManager()
        # Per-robot motion settings, shared by the phone, the dashboard and every session.
        self.robot_profiles = RobotProfileStore.in_directory(config.paths.config_dir)
        transports = ("udp",) if catalog_transports is None else catalog_transports
        self.catalog = build_runtime_catalog(
            dataset_profiles=config.dataset_profile_ids,
            transports=transports,
            haptic_modes=HAPTIC_MODES,
        )
        def create_udp_session_runtime(*, environment, session_id, credential, config):
            from telephone.datasets.factory import create_session_recorder

            action_config = resolve_action_config(
                base=UdpTeleopRuntimeConfig().action,
                shared=self.config.teleop_motion,
                profile=self.robot_profiles.motion(config.robot),
                run=self.config.teleop_motion_run,
            )
            recorder = create_session_recorder(
                environment=environment,
                session_config=config,
                dataset_root=self.config.dataset_root_for(config.dataset_profile),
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
                require_camera_configuration=bool(environment.camera_ids()),
                camera_preview_enabled=True,
                gui_on_main_thread=True,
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
            environment_controller=config.teleop_controller,
        )
        self._lock = RLock()
        self._stop_event = Event()
        self._state = CoordinatorState.STOPPED
        self._saved_config = config
        self.dashboard = DashboardServer(
            host=config.dashboard_host,
            port=config.dashboard_port,
            status_provider=self.status,
            settings_provider=self._dashboard_settings,
            settings_updater=self._save_dashboard_settings,
        )
        self.native_control: NativeControlServer | None = None
        if native_control_enabled and "udp" in transports:
            advertised_host = select_advertised_host(config.native_control_advertised_host)
            self.native_control = NativeControlServer(
                backend=self,
                config=NativeControlServerConfig(
                    bind_host=config.native_control_bind_host,
                    bind_port=config.native_control_bind_port,
                    advertised_host=advertised_host,
                    udp_packet_timeout_ms=max(1, round(config.udp_packet_timeout_s * 1000)),
                ),
            )

    @property
    def state(self) -> CoordinatorState:
        with self._lock:
            return self._state

    def status(self) -> dict[str, Any]:
        control_plane = self.control_plane.status()
        native_metrics = None if self.native_control is None else self.native_control.metrics()
        return {
            "version": __version__,
            "state": self.state.value,
            **control_plane,
            "capabilities": {
                "pairing": True,
                "teleoperation": True,
                "recording": True,
                "native_control": self.native_control is not None,
            },
            "native_control": (
                None
                if native_metrics is None
                else {
                    "running": self.native_control.running,
                    "connected": native_metrics.connected,
                    "authenticated": native_metrics.authenticated,
                    "messages_received": native_metrics.messages_received,
                    "messages_sent": native_metrics.messages_sent,
                    "rejected_connections": native_metrics.rejected_connections,
                    "malformed_messages": native_metrics.malformed_messages,
                    "authentication_failures": native_metrics.authentication_failures,
                }
            ),
        }

    def _robot_profile_settings(self) -> dict[str, Any]:
        return {
            "robot_profiles": self.robot_profiles.profiles(),
            "robot_profile_robots": [
                {"id": item.id, "label": item.label} for item in self.catalog.robots
            ],
            "phone_motion_limits": {name: list(bounds) for name, bounds in PHONE_MOTION_LIMITS.items()},
        }

    def _dashboard_settings(self) -> dict[str, Any]:
        with self._lock:
            settings = dashboard_settings(self._saved_config)
            restart_required = self._saved_config != self.config
        return {**settings, **self._robot_profile_settings(), "restart_required": restart_required}

    def _save_dashboard_settings(self, payload: object) -> dict[str, Any]:
        with self._lock:
            profiles = None
            if isinstance(payload, dict) and "robot_profiles" in payload:
                payload = dict(payload)
                profiles = payload.pop("robot_profiles")
            updated = apply_dashboard_settings(self._saved_config, payload)
            if profiles is not None:
                # Profiles apply to the next session without a restart.
                self.robot_profiles.replace_all(profiles)
            save_config(updated)
            self._saved_config = updated
        return {
            **dashboard_settings(updated),
            **self._robot_profile_settings(),
            "restart_required": updated != self.config,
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
            if self.native_control is not None:
                self.native_control.start()
            endpoint = (
                "inprocess://telephone"
                if self.native_control is None
                else self.native_control.endpoint
            )
            self.control_plane.start(endpoint=endpoint)
        except Exception:
            self.control_plane.stop()
            if self.native_control is not None:
                self.native_control.stop()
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
        cleanup_error: Exception | None = None
        if self.native_control is not None:
            try:
                self.native_control.stop()
            except Exception as error:
                cleanup_error = error
        try:
            self.control_plane.stop()
        except Exception as error:  # continue closing the dashboard
            if cleanup_error is None:
                cleanup_error = error
        try:
            self.dashboard.stop()
        except Exception as error:  # cleanup must complete state transition
            if cleanup_error is None:
                cleanup_error = error
        finally:
            with self._lock:
                self._state = CoordinatorState.STOPPED
        if cleanup_error is not None:
            raise cleanup_error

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

    def authenticate_app(self, credential: str, *, client_id: str) -> PairingCredential:
        return self.control_plane.authenticate_app(credential, client_id=client_id)

    def native_pairing_uri(self) -> str:
        if self.native_control is None:
            raise LifecycleError("Native app control is disabled for this coordinator.")
        return self.native_control.pairing_qr(self.pairing_offer()).to_uri()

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

    def configure_app_cameras(
        self,
        credential: str,
        *,
        session_id: str,
        camera_ids: tuple[str, ...],
        adjust_on_pc: bool,
    ) -> dict[str, Any]:
        return self.control_plane.configure_cameras(
            credential,
            session_id=session_id,
            camera_ids=camera_ids,
            adjust_on_pc=adjust_on_pc,
        )

    def execute_app_recording_command(
        self,
        credential: str,
        *,
        session_id: str,
        command: str,
        client_id: str,
        command_seq: int,
    ) -> dict[str, Any]:
        return self.control_plane.execute_recording_command(
            credential,
            session_id=session_id,
            command=command,
            client_id=client_id,
            command_seq=command_seq,
        )

    def process_gui_events(self) -> None:
        self.control_plane.process_gui_events()

    def control_events(self, credential: str, *, after_sequence: int = -1) -> tuple[ControlEvent, ...]:
        return self.control_plane.events(credential, after_sequence=after_sequence)

    def __enter__(self) -> Coordinator:
        self.start()
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.stop()
