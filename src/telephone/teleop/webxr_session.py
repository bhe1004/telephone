"""Coordinator-owned WebXR teleoperation runtime composition."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from threading import Event, RLock, Thread, current_thread
from typing import Any

from telephone.datasets.recorder import ActiveTimeRecorder
from telephone.envs.base.environment import TelephoneEnvironment
from telephone.errors import TransportError
from telephone.haptics.mapper import HapticMapper, HapticMapperConfig
from telephone.protocol.camera import CameraConfigurationRequest
from telephone.teleop.action_adapter import PhoneActionAdapter, PhoneActionConfig
from telephone.teleop.camera_setup import CameraPreview, CameraSetupController
from telephone.teleop.force_plot import ForcePlot, ForcePlotConfig
from telephone.teleop.multi_arm import MultiArmActionAdapter, MultiArmTeleopSession
from telephone.teleop.operator_settings import OperatorSettings, settings_status_payload
from telephone.teleop.runner import TeleopRunner, TeleopRunnerConfig
from telephone.transports.webxr import WebXRSessionConfig, WebXRTeleopSession


@dataclass(frozen=True)
class WebXRTeleopRuntimeConfig:
    session: WebXRSessionConfig = WebXRSessionConfig()
    runner: TeleopRunnerConfig = TeleopRunnerConfig()
    action: PhoneActionConfig = PhoneActionConfig()
    haptic: HapticMapperConfig = HapticMapperConfig()


class _AnyStop:
    """Event-like view that is set once any of its checks is true."""

    def __init__(self, *checks: Callable[[], bool]) -> None:
        self._checks = checks

    def is_set(self) -> bool:
        return any(check() for check in self._checks)


@dataclass
class _MainThreadCameraSetup:
    camera_ids: tuple[str, ...]
    done: Event = field(default_factory=Event)
    completed: bool = False
    error: BaseException | None = None


class WebXRTeleopRuntime:
    def __init__(
        self,
        *,
        environment: TelephoneEnvironment,
        session_id: str,
        access_token: str,
        haptics_enabled: bool = False,
        recorder: ActiveTimeRecorder | None = None,
        recorder_factory: Callable[[], ActiveTimeRecorder | None] | None = None,
        require_camera_configuration: bool = False,
        camera_preview_enabled: bool = False,
        force_plot_enabled: bool = False,
        gui_on_main_thread: bool = False,
        camera_setup_factory: Callable[[TelephoneEnvironment], CameraSetupController] = (
            CameraSetupController
        ),
        camera_preview_factory: Callable[[TelephoneEnvironment], CameraPreview] = (
            CameraPreview
        ),
        config: WebXRTeleopRuntimeConfig | None = None,
        operator_settings: OperatorSettings | None = None,
        session_info: Mapping[str, Any] | None = None,
        arm_tokens: Mapping[str, str] | None = None,
    ) -> None:
        """``arm_tokens`` gives each arm of a bimanual robot its own phone and QR token.

        Without it one phone drives the robot through ``access_token``.
        """
        if recorder is not None and recorder_factory is not None:
            raise ValueError("Provide recorder or recorder_factory, not both.")
        self.config = WebXRTeleopRuntimeConfig() if config is None else config
        self.environment = environment
        self.operator_settings = operator_settings
        self._session_info = None if session_info is None else dict(session_info)
        self.haptics_enabled = bool(haptics_enabled)
        self._recorder = recorder
        self._recorder_factory = recorder_factory
        self._require_camera_configuration = bool(require_camera_configuration)
        self._camera_preview_enabled = bool(camera_preview_enabled)
        self._force_plot = (
            ForcePlot(ForcePlotConfig(level_edges_n=self.config.haptic.quantizer.level_edges_n))
            if force_plot_enabled
            else None
        )
        self._gui_on_main_thread = bool(gui_on_main_thread)
        self._camera_setup_factory = camera_setup_factory
        self._camera_preview_factory = camera_preview_factory
        recording_enabled = recorder is not None or recorder_factory is not None
        self.arms: tuple[str, ...] = ()
        if arm_tokens is not None and len(arm_tokens) > 1:
            self.arms = tuple(arm_tokens)
            self.session: WebXRTeleopSession | MultiArmTeleopSession = MultiArmTeleopSession(
                {
                    arm: WebXRTeleopSession(
                        session_id=session_id,
                        access_token=token,
                        recording_enabled=recording_enabled,
                        config=self.config.session,
                        arm=arm,
                    )
                    for arm, token in arm_tokens.items()
                }
            )
        else:
            self.session = WebXRTeleopSession(
                session_id=session_id,
                access_token=access_token,
                recording_enabled=recording_enabled,
                config=self.config.session,
            )
        self.runner: TeleopRunner | None = None
        self._preview: CameraPreview | None = None
        self._main_thread_setup: _MainThreadCameraSetup | None = None
        self._lifecycle_thread: Thread | None = None
        self._stop_event = Event()
        self._lock = RLock()
        self._bootstrap_error: BaseException | None = None
        if not self._require_camera_configuration:
            self.runner = self._create_runner(recorder)

    def _create_runner(self, recorder: ActiveTimeRecorder | None) -> TeleopRunner:
        return TeleopRunner(
            environment=self.environment,
            session=self.session,
            adapter=(
                MultiArmActionAdapter(self.arms, self.config.action)
                if self.arms
                else PhoneActionAdapter(self.config.action)
            ),
            config=self.config.runner,
            haptics_enabled=self.haptics_enabled,
            haptic_mapper=HapticMapper(self.config.haptic),
            recorder=recorder,
            operator_settings=self.operator_settings,
        )

    def _announce_session(self) -> None:
        """Give the phone its start-screen labels and the settings it may change."""
        if self._session_info is not None:
            self.session.send_session_info(self._session_info)
        if self.operator_settings is not None:
            self.session.send_settings_status(
                settings_status_payload(self.operator_settings, locked=False)
            )

    def start(self) -> None:
        if not self._require_camera_configuration:
            assert self.runner is not None
            self.runner.start()
            self._announce_session()
            # Nothing to configure: let the phone's Start button go straight to AR.
            self.session.send_camera_setup_status(
                "COMPLETE", camera_ids=tuple(self.environment.camera_ids())
            )
            return
        with self._lock:
            if self._lifecycle_thread is not None:
                return
            self._stop_event.clear()
            self._bootstrap_error = None
            self.session.start()
            self._announce_session()
            self.session.send_camera_setup_status("WAITING")
            thread = Thread(
                target=self._bootstrap_after_camera_configuration,
                name="telephone-webxr-camera-bootstrap",
                daemon=True,
            )
            self._lifecycle_thread = thread
            thread.start()

    def _bootstrap_after_camera_configuration(self) -> None:
        try:
            while not self._stop_event.wait(0.05):
                self.session.raise_worker_error()
                configurations = self.session.drain_camera_configurations()
                if not configurations:
                    continue
                configuration = configurations[-1]
                try:
                    started = self._configure_cameras_and_start(configuration)
                except Exception as error:
                    self.session.send_camera_setup_status(
                        "ERROR",
                        camera_ids=configuration.camera_ids,
                        error=str(error),
                    )
                    continue
                if started:
                    return
        except BaseException as error:
            with self._lock:
                self._bootstrap_error = error
            try:
                self.session.send_camera_setup_status("ERROR", error=str(error))
            except Exception:
                pass

    def _setup_stop_signal(self) -> _AnyStop:
        """Stop camera setup on a runtime stop or on the phone's End-session tap.

        The setup window blocks the CLI loop that would otherwise notice the
        phone's request, so the window itself has to watch for it.
        """
        return _AnyStop(self._stop_event.is_set, lambda: self.session.stop_requested)

    def _configure_cameras_and_start(self, configuration: CameraConfigurationRequest) -> bool:
        self.session.send_camera_setup_status("CONFIGURING", camera_ids=configuration.camera_ids)
        self.environment.configure_cameras(configuration.camera_ids)
        self.environment.reset()
        if configuration.adjust:
            if self._gui_on_main_thread:
                completed = self._wait_for_main_thread_camera_setup(configuration.camera_ids)
            else:
                completed = self._camera_setup_factory(self.environment).run(
                    configuration.camera_ids,
                    stop_event=self._setup_stop_signal(),
                )
            if not completed:
                self.session.send_camera_setup_status("CANCELED", camera_ids=configuration.camera_ids)
                return False
        if self._stop_event.is_set():
            return False
        recorder = self._recorder_factory() if self._recorder_factory is not None else self._recorder
        runner = self._create_runner(recorder)
        try:
            runner.start()
        except Exception:
            if recorder is not None:
                recorder.close()
            raise
        with self._lock:
            self._recorder = recorder
            self.runner = runner
        if self._camera_preview_enabled and configuration.camera_ids:
            preview = self._camera_preview_factory(self.environment)
            preview.start(threaded=not self._gui_on_main_thread)
            with self._lock:
                self._preview = preview
        self.session.send_camera_setup_status("COMPLETE", camera_ids=configuration.camera_ids)
        return True

    def _wait_for_main_thread_camera_setup(self, camera_ids: tuple[str, ...]) -> bool:
        # reset() may have created an offscreen GL context on this lifecycle
        # thread. Release it here before the CLI thread owns camera rendering.
        self.environment.prepare_for_thread_transfer()
        job = _MainThreadCameraSetup(camera_ids=camera_ids)
        with self._lock:
            if self._main_thread_setup is not None:
                raise TransportError("Another camera setup request is already active.")
            self._main_thread_setup = job
        while not job.done.wait(0.05):
            if self._setup_stop_signal().is_set():
                return False
        if job.error is not None:
            raise job.error
        return job.completed

    def process_gui_events(self) -> None:
        """Run pending OpenCV/MuJoCo GUI work on the CLI main thread."""
        if not self._gui_on_main_thread:
            return
        with self._lock:
            job = self._main_thread_setup
            preview = self._preview
        if job is not None and not job.done.is_set():
            try:
                job.completed = self._camera_setup_factory(self.environment).run(
                    job.camera_ids,
                    stop_event=self._setup_stop_signal(),
                )
            except BaseException as error:
                job.error = error
            finally:
                # The runner will create its own offscreen context after this
                # main-thread setup finishes.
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
        self._pump_force_plot()

    def _pump_force_plot(self) -> None:
        plot = self._force_plot
        if plot is None:
            return
        runner = self.runner
        if runner is not None:
            metrics = runner.metrics()
            plot.record(
                metrics.external_force_n,
                status=(
                    f"{self.config.haptic.feedback_mode.value}"
                    f"  L{metrics.haptic_level}"
                    f"  {metrics.disturbance_reason}"
                    f"  -> {metrics.haptic_mode} {metrics.haptic_intensity:.2f}"
                    f"  sent {metrics.haptic_messages_sent}"
                ),
            )
        if not plot.pump():
            self._force_plot = None

    def stop(self) -> None:
        self._stop_event.set()
        if self._force_plot is not None:
            self._force_plot.close()
            self._force_plot = None
        with self._lock:
            preview, self._preview = self._preview, None
            setup_job = self._main_thread_setup
            runner = self.runner
            lifecycle_thread, self._lifecycle_thread = self._lifecycle_thread, None
        if setup_job is not None:
            setup_job.done.set()
        if runner is not None:
            runner.stop()
        else:
            self.session.stop()
        self.environment.close_human_viewer()
        if preview is not None:
            preview.stop()
        if lifecycle_thread is not None and lifecycle_thread is not current_thread():
            lifecycle_thread.join(timeout=3.0)
            if lifecycle_thread.is_alive():
                raise TransportError("WebXR camera setup did not stop within 3 seconds.")

    def clear_emergency_stop(self) -> None:
        if self.runner is None:
            self.session.clear_emergency_stop()
            return
        self.runner.clear_emergency_stop()

    def submit_recording_command(self, command: str) -> None:
        if self.runner is None:
            raise TransportError("Finish camera configuration before recording an episode.")
        self.runner.submit_recording_command(command)

    def raise_worker_error(self) -> None:
        self.session.raise_worker_error()
        with self._lock:
            error = self._bootstrap_error
            runner = self.runner
        if error is not None:
            raise TransportError("WebXR camera configuration failed.") from error
        if runner is not None:
            runner.raise_worker_error()

    def is_running(self) -> bool:
        return self.session.running

    def stop_requested(self) -> bool:
        """True once the phone's End-session button asks the PC to finalize and quit."""
        return self.session.stop_requested

    def phone_urls(self, base_url: str | None = None) -> dict[str, str]:
        """The URL each phone opens, by arm (``arm`` for a single-arm robot).

        ``base_url`` is the public HTTPS address; without it, the local one.
        """
        if isinstance(self.session, MultiArmTeleopSession):
            sessions = dict(self.session.arm_sessions)
        else:
            sessions = {"arm": self.session}
        return {
            arm: session.authorized_local_url if base_url is None else session.authorized_url(base_url)
            for arm, session in sessions.items()
        }

    def transport_descriptor(self) -> dict[str, Any]:
        _, port = self.session.bound_address
        return {"type": "webxr", "port": port}

    def status(self) -> dict[str, Any]:
        webxr = self.session.metrics()
        with self._lock:
            runner = self.runner
            bootstrap_error = self._bootstrap_error
        result: dict[str, Any] = {
            "transport": self.transport_descriptor(),
            "webxr": {
                "connected": webxr.connected,
                "messages_received": webxr.messages_received,
                "snapshots_published": webxr.snapshots_published,
                "malformed_messages": webxr.malformed_messages,
                "feedback_sent": webxr.feedback_sent,
            },
            "camera_setup": {
                "waiting": runner is None and bootstrap_error is None,
                "error": None if bootstrap_error is None else type(bootstrap_error).__name__,
                "camera_ids": list(self.environment.camera_ids()),
            },
        }
        if runner is None:
            result["runner"] = {"running": False}
            return result
        metrics = runner.metrics()
        result["runner"] = {
            "running": metrics.running,
            "steps": metrics.steps,
            "pose_applied_steps": metrics.pose_applied_steps,
            "overruns": metrics.overruns,
            "last_action": metrics.last_action,
            "last_ee_position": metrics.last_ee_position,
            "safety_state": metrics.safety_state,
            "safety_reason": metrics.safety_reason,
            "packet_age_s": metrics.packet_age_s,
            "exit_reason": metrics.exit_reason,
            "worker_error_type": metrics.worker_error_type,
            "haptic_mode": metrics.haptic_mode,
            "haptic_intensity": metrics.haptic_intensity,
            "body_contact_force_n": metrics.body_contact_force_n,
            "grasp_contact_force_n": metrics.grasp_contact_force_n,
            "haptic_messages_sent": metrics.haptic_messages_sent,
        }
        if metrics.recording_state is not None:
            result["recording"] = {
                "state": metrics.recording_state,
                "frames": metrics.recording_frames,
                "completed_episodes": metrics.recording_completed_episodes,
                "target_episodes": metrics.recording_target_episodes,
                "segment_index": metrics.recording_segment_index,
                "success": metrics.recording_success,
                "error": metrics.recording_error,
            }
        return result
