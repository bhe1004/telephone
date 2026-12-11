"""Coordinator-owned UDP teleoperation runtime composition."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from threading import Event, RLock
from typing import Any

from telephone.datasets.recorder import ActiveTimeRecorder
from telephone.envs.base.environment import TelephoneEnvironment
from telephone.errors import ConfigurationError, LifecycleError, TransportError
from telephone.teleop.action_adapter import PhoneActionAdapter, PhoneActionConfig
from telephone.teleop.camera_setup import CameraPreview, CameraSetupController
from telephone.teleop.runner import TeleopRunner, TeleopRunnerConfig
from telephone.transports.udp import UdpSessionConfig, UdpTeleopSession


@dataclass(frozen=True)
class UdpTeleopRuntimeConfig:
    session: UdpSessionConfig = UdpSessionConfig()
    runner: TeleopRunnerConfig = TeleopRunnerConfig()
    action: PhoneActionConfig = PhoneActionConfig()


@dataclass
class _MainThreadCameraSetup:
    camera_ids: tuple[str, ...]
    done: Event = field(default_factory=Event)
    completed: bool = False
    error: BaseException | None = None


class UdpTeleopRuntime:
    def __init__(
        self,
        *,
        environment: TelephoneEnvironment,
        session_id: str,
        credential: str,
        haptics_enabled: bool = False,
        recorder: ActiveTimeRecorder | None = None,
        require_camera_configuration: bool = False,
        camera_preview_enabled: bool = False,
        gui_on_main_thread: bool = False,
        camera_setup_factory: Callable[[TelephoneEnvironment], CameraSetupController] = (
            CameraSetupController
        ),
        camera_preview_factory: Callable[[TelephoneEnvironment], CameraPreview] = CameraPreview,
        config: UdpTeleopRuntimeConfig | None = None,
    ) -> None:
        arms = tuple(getattr(environment, "arm_names", lambda: ())())
        if len(arms) > 1:
            raise ConfigurationError(
                "The native app drives one arm; this robot has "
                f"{len(arms)} ({', '.join(arms)}).",
                hint="Use `telephone webxr --robot ...`, which gives each arm its own phone.",
            )
        self.config = UdpTeleopRuntimeConfig() if config is None else config
        self.environment = environment
        self._require_camera_configuration = bool(require_camera_configuration)
        self._camera_preview_enabled = bool(camera_preview_enabled)
        self._gui_on_main_thread = bool(gui_on_main_thread)
        self._camera_setup_factory = camera_setup_factory
        self._camera_preview_factory = camera_preview_factory
        self._selected_camera_ids = tuple(environment.camera_ids())
        self._camera_state = (
            "REQUIRED" if self._require_camera_configuration else "NOT_REQUIRED"
        )
        self._camera_error: str | None = None
        self._runner_started = False
        self._preview: CameraPreview | None = None
        self._main_thread_setup: _MainThreadCameraSetup | None = None
        self._stop_event = Event()
        self._lock = RLock()
        self.session = UdpTeleopSession(
            session_id=session_id,
            credential=credential,
            config=self.config.session,
        )
        self.runner = TeleopRunner(
            environment=environment,
            session=self.session,
            adapter=PhoneActionAdapter(self.config.action),
            config=self.config.runner,
            haptics_enabled=haptics_enabled,
            recorder=recorder,
        )

    def start(self) -> None:
        self._stop_event.clear()
        if self._require_camera_configuration:
            # ControlPlane reset() may have created a thread-affine EGL context.
            # Release it on this same startup thread before a later WSS command
            # worker owns camera configuration and rendering.
            self.environment.prepare_for_thread_transfer()
            self.session.start()
            return
        self.runner.start()
        with self._lock:
            self._runner_started = True

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            preview, self._preview = self._preview, None
            setup_job = self._main_thread_setup
        if setup_job is not None:
            setup_job.done.set()
        self.runner.stop()
        self.environment.close_human_viewer()
        if preview is not None:
            preview.stop()

    def configure_cameras(
        self,
        camera_ids: tuple[str, ...],
        *,
        adjust_on_pc: bool,
    ) -> dict[str, Any]:
        requested = tuple(camera_ids)
        if not self._require_camera_configuration:
            raise LifecycleError("The active session does not require camera configuration.")
        if requested != self._selected_camera_ids:
            raise LifecycleError(
                "Camera configuration must exactly match the cameras selected for this session."
            )
        with self._lock:
            if self._camera_state == "CONFIGURING":
                raise LifecycleError("Camera configuration is already in progress.")
            if self._camera_state == "COMPLETE":
                raise LifecycleError("Camera configuration is already complete.")
            if self._stop_event.is_set():
                raise LifecycleError("The active session is stopping.")
            self._camera_state = "CONFIGURING"
            self._camera_error = None
        try:
            self.environment.configure_cameras(requested)
            self.environment.reset()
            if adjust_on_pc:
                if self._gui_on_main_thread:
                    completed = self._wait_for_main_thread_camera_setup(requested)
                else:
                    completed = self._camera_setup_factory(self.environment).run(
                        requested,
                        stop_event=self._stop_event,
                    )
                if not completed:
                    self.environment.prepare_for_thread_transfer()
                    with self._lock:
                        self._camera_state = "CANCELED"
                    return self.camera_setup_status()
            if self._stop_event.is_set():
                raise LifecycleError("The active session stopped during camera configuration.")
            self.runner.start()
            with self._lock:
                self._runner_started = True
            if self._camera_preview_enabled and requested:
                preview = self._camera_preview_factory(self.environment)
                preview.start(threaded=not self._gui_on_main_thread)
                with self._lock:
                    self._preview = preview
            with self._lock:
                self._camera_state = "COMPLETE"
            return self.camera_setup_status()
        except BaseException as error:
            try:
                self.environment.prepare_for_thread_transfer()
            except BaseException:
                pass
            with self._lock:
                self._camera_state = "ERROR"
                self._camera_error = str(error) or type(error).__name__
            raise

    def _wait_for_main_thread_camera_setup(self, camera_ids: tuple[str, ...]) -> bool:
        self.environment.prepare_for_thread_transfer()
        job = _MainThreadCameraSetup(camera_ids=camera_ids)
        with self._lock:
            if self._main_thread_setup is not None:
                raise TransportError("Another camera setup request is already active.")
            self._main_thread_setup = job
        while not job.done.wait(0.05):
            if self._stop_event.is_set():
                return False
        if job.error is not None:
            raise job.error
        return job.completed

    def process_gui_events(self) -> None:
        """Run pending camera setup/preview GUI work on the CLI main thread."""
        if not self._gui_on_main_thread:
            return
        with self._lock:
            job = self._main_thread_setup
            preview = self._preview
        if job is not None and not job.done.is_set():
            try:
                job.completed = self._camera_setup_factory(self.environment).run(
                    job.camera_ids,
                    stop_event=self._stop_event,
                )
            except BaseException as error:
                job.error = error
            finally:
                try:
                    self.environment.prepare_for_thread_transfer()
                except BaseException as error:
                    if job.error is None:
                        job.error = error
                finally:
                    job.done.set()
                    with self._lock:
                        if self._main_thread_setup is job:
                            self._main_thread_setup = None
            if job.error is not None:
                raise job.error
            return
        if preview is not None:
            preview.pump()

    def camera_setup_status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "state": self._camera_state,
                "camera_ids": list(self._selected_camera_ids),
                "error": self._camera_error,
            }

    def clear_emergency_stop(self) -> None:
        with self._lock:
            runner_started = self._runner_started
        if runner_started:
            self.runner.clear_emergency_stop()
        else:
            self.session.clear_emergency_stop()

    def submit_recording_command(self, command: str) -> None:
        with self._lock:
            runner_started = self._runner_started
        if not runner_started:
            raise LifecycleError("Finish camera configuration before recording an episode.")
        self.runner.submit_recording_command(command)

    def execute_recording_command(
        self,
        command: str,
        *,
        client_id: str,
        command_seq: int,
    ) -> dict[str, Any]:
        with self._lock:
            runner_started = self._runner_started
        if not runner_started:
            raise LifecycleError("Finish camera configuration before recording an episode.")
        result = self.runner.execute_recording_command(
            command,
            client_id=client_id,
            command_seq=command_seq,
        )
        return {
            "recording_state": result.state,
            "frames": result.frames,
            "completed_episodes": result.completed_episodes,
            "target_episodes": result.target_episodes,
            "success": result.success,
            "error": result.error,
            "accepted": result.accepted,
        }

    def raise_worker_error(self) -> None:
        self.session.raise_worker_error()
        with self._lock:
            runner_started = self._runner_started
        if runner_started:
            self.runner.raise_worker_error()

    def is_running(self) -> bool:
        return self.session.running

    def transport_descriptor(self) -> dict[str, Any]:
        _, port = self.session.bound_address
        return {"type": "udp", "port": port}

    def status(self) -> dict[str, Any]:
        runner = self.runner.metrics()
        udp = self.session.metrics()
        result = {
            "transport": self.transport_descriptor(),
            "camera_setup": self.camera_setup_status(),
            "runner": {
                "running": runner.running,
                "steps": runner.steps,
                "pose_applied_steps": runner.pose_applied_steps,
                "overruns": runner.overruns,
                "last_action": runner.last_action,
                "last_ee_position": runner.last_ee_position,
                "safety_state": runner.safety_state,
                "safety_reason": runner.safety_reason,
                "packet_age_s": runner.packet_age_s,
                "exit_reason": runner.exit_reason,
                "worker_error_type": runner.worker_error_type,
                "haptic_mode": runner.haptic_mode,
                "haptic_intensity": runner.haptic_intensity,
                "body_contact_force_n": runner.body_contact_force_n,
                "grasp_contact_force_n": runner.grasp_contact_force_n,
                "haptic_messages_sent": runner.haptic_messages_sent,
            },
            "udp": {
                "datagrams_received": udp.datagrams_received,
                "snapshots_published": udp.snapshots_published,
                "malformed_packets": udp.malformed_packets,
                "authentication_failures": udp.authentication_failures,
                "stale_packets": udp.stale_packets,
            },
        }
        if runner.recording_state is not None:
            result["recording"] = {
                "state": runner.recording_state,
                "frames": runner.recording_frames,
                "completed_episodes": runner.recording_completed_episodes,
                "target_episodes": runner.recording_target_episodes,
                "segment_index": runner.recording_segment_index,
                "success": runner.recording_success,
                "error": runner.recording_error,
            }
        return result
