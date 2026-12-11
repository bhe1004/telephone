"""Paced bridge between a latest-value teleop session and an environment."""

from __future__ import annotations

import copy
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from queue import SimpleQueue
from threading import Event, RLock, Thread, current_thread
from typing import Any, Protocol

import numpy as np

from telephone.control.disturbance import DisturbanceEstimate
from telephone.datasets.commands import (
    RecordingCommand,
    RecordingCommandCompletion,
    RecordingCommandRequest,
    RecordingCommandResult,
)
from telephone.datasets.recorder import ActiveTimeRecorder, RecordingState
from telephone.errors import RecordingError, TransportError
from telephone.haptics.detector import RobotContactDetector
from telephone.haptics.mapper import HapticCommand, HapticMapper
from telephone.haptics.state import ContactForces, RobotContactState
from telephone.protocol.haptic import HapticState
from telephone.protocol.snapshot import TrackingState
from telephone.teleop.action_adapter import PhoneActionAdapter
from telephone.teleop.operator_settings import (
    OperatorSettings,
    OperatorSettingsError,
    settings_status_payload,
)
from telephone.teleop.safety import SafetyState
from telephone.transports.base import TeleopSession


class RunnerEnvironment(Protocol):
    def step(self, action: Any) -> tuple[dict, float, bool, bool, dict[str, Any]]: ...

    def zero_action(self): ...

    def get_ee_pose(self): ...

    def get_contact_forces(self) -> ContactForces: ...

    def get_disturbance(self) -> DisturbanceEstimate: ...

    def render(self): ...

    def prepare_for_thread_transfer(self) -> None: ...

    def release_thread_resources(self) -> None: ...


@dataclass(frozen=True)
class TeleopRunnerConfig:
    control_rate_hz: float = 30.0
    recording_max_consecutive_overruns: int = 5

    def __post_init__(self) -> None:
        if self.control_rate_hz <= 0:
            raise ValueError("control_rate_hz must be positive.")
        if (
            isinstance(self.recording_max_consecutive_overruns, bool)
            or not isinstance(self.recording_max_consecutive_overruns, int)
            or self.recording_max_consecutive_overruns <= 0
        ):
            raise ValueError("recording_max_consecutive_overruns must be a positive integer.")


@dataclass(frozen=True)
class TeleopRunnerMetrics:
    running: bool
    steps: int
    pose_applied_steps: int
    overruns: int
    last_step_duration_s: float | None
    last_action: tuple[float, ...] | None
    last_ee_position: tuple[float, ...] | None
    safety_state: str
    safety_reason: str
    packet_age_s: float | None
    exit_reason: str | None
    worker_error_type: str | None
    haptic_mode: str
    haptic_intensity: float
    body_contact_force_n: float
    grasp_contact_force_n: float
    external_force_n: float
    disturbance_reason: str
    haptic_level: int
    haptic_messages_sent: int
    recording_state: str | None
    recording_frames: int
    recording_completed_episodes: int
    recording_target_episodes: int
    recording_segment_index: int
    recording_success: bool
    recording_error: str | None


@dataclass
class _ArmChannel:
    """What one phone owns: its arm's adapter, contact detection, haptics and status.

    A single-arm session has one channel with ``arm=None``; a session with one
    phone per arm has a channel per arm.
    """

    arm: str | None
    session: Any
    adapter: Any
    contact_detector: RobotContactDetector
    haptic_mapper: HapticMapper
    gripper_index: int
    haptic_feedback_allowed: bool = False
    last_teleop_status: tuple[str, str] | None = None

    def reset(self) -> None:
        self.contact_detector.reset()
        self.haptic_mapper.reset()
        self.haptic_feedback_allowed = False
        self.last_teleop_status = None

    def snapshot(self, snapshot: Any) -> Any:
        if self.arm is None or snapshot is None:
            return snapshot
        return snapshot.arms.get(self.arm)


class TeleopRunner:
    def __init__(
        self,
        *,
        environment: RunnerEnvironment,
        session: TeleopSession,
        adapter: PhoneActionAdapter | None = None,
        config: TeleopRunnerConfig | None = None,
        haptics_enabled: bool = False,
        contact_detector: RobotContactDetector | None = None,
        haptic_mapper: HapticMapper | None = None,
        recorder: ActiveTimeRecorder | None = None,
        operator_settings: OperatorSettings | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.environment = environment
        self.session = session
        self.adapter = PhoneActionAdapter() if adapter is None else adapter
        self.config = TeleopRunnerConfig() if config is None else config
        self.haptics_enabled = bool(haptics_enabled)
        self.contact_detector = RobotContactDetector() if contact_detector is None else contact_detector
        self.haptic_mapper = HapticMapper() if haptic_mapper is None else haptic_mapper
        self.recorder = recorder
        self.operator_settings = operator_settings
        if self.recorder is not None and self.config.control_rate_hz != 30.0:
            raise ValueError("Record mode requires a 30 Hz runner.")
        self._clock = clock
        self._lock = RLock()
        self._stop_event = Event()
        self._thread: Thread | None = None
        self._worker_error: BaseException | None = None
        self._steps = 0
        self._pose_applied_steps = 0
        self._overruns = 0
        self._last_step_duration_s: float | None = None
        self._last_action: tuple[float, ...] | None = None
        self._last_ee_position: tuple[float, ...] | None = None
        self._exit_reason: str | None = None
        self._haptic_feedback_allowed = False
        self._haptic_mode = "NONE"
        self._haptic_intensity = 0.0
        self._body_contact_force_n = 0.0
        self._grasp_contact_force_n = 0.0
        self._external_force_n = 0.0
        self._disturbance_reason = "unavailable"
        self._haptic_messages_sent = 0
        self._recording_commands: SimpleQueue[RecordingCommandRequest] = SimpleQueue()
        self._recording_error: str | None = None
        self._last_recording_status: tuple[Any, ...] | None = None
        self._recording_command_results: dict[tuple[str, int], tuple[bool, str | None]] = {}
        self._recording_consecutive_overruns = 0
        self._settings_requests: deque[Any] = deque()
        self._settings_locked: bool | None = None
        self._channels = self._build_channels()

    def _build_channels(self) -> tuple[_ArmChannel, ...]:
        arm_sessions = getattr(self.session, "arm_sessions", None)
        if arm_sessions is None:
            return (
                _ArmChannel(
                    arm=None,
                    session=self.session,
                    adapter=self.adapter,
                    contact_detector=self.contact_detector,
                    haptic_mapper=self.haptic_mapper,
                    gripper_index=6,
                ),
            )
        adapters = getattr(self.adapter, "adapters", None)
        if adapters is None or tuple(adapters) != tuple(arm_sessions):
            raise ValueError("A session with one phone per arm needs a matching multi-arm adapter.")
        action_spec = self.environment.action_spec
        channels = []
        for index, (arm, session) in enumerate(arm_sessions.items()):
            first = index == 0
            channels.append(
                _ArmChannel(
                    arm=arm,
                    session=session,
                    adapter=adapters[arm],
                    # The first arm keeps the instances the caller passed in, which
                    # the metrics report; the others get copies of their settings.
                    contact_detector=(
                        self.contact_detector if first else copy.deepcopy(self.contact_detector)
                    ),
                    haptic_mapper=self.haptic_mapper if first else copy.deepcopy(self.haptic_mapper),
                    gripper_index=action_spec.gripper_indices[action_spec.arms.index(arm)],
                )
            )
        return tuple(channels)

    def _reset_channels(self) -> None:
        for channel in self._channels:
            channel.reset()

    @property
    def running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        with self._lock:
            if self._thread is not None:
                return
            self.environment.prepare_for_thread_transfer()
            self.session.start()
            if self.operator_settings is not None:
                # The phone may have changed settings before this runner existed.
                self._apply_action_config(self.operator_settings.config)
            self.adapter.reset(self.environment)
            self._reset_channels()
            self._haptic_feedback_allowed = False
            self._haptic_mode = "NONE"
            self._haptic_intensity = 0.0
            self._body_contact_force_n = 0.0
            self._grasp_contact_force_n = 0.0
            self._external_force_n = 0.0
            self._disturbance_reason = "unavailable"
            self._haptic_messages_sent = 0
            self._recording_error = None
            self._last_recording_status = None
            self._recording_command_results.clear()
            self._recording_consecutive_overruns = 0
            self._settings_requests.clear()
            self._settings_locked = None
            self._stop_event.clear()
            self._worker_error = None
            self._exit_reason = None
            thread = Thread(target=self._run, name="telephone-teleop-runner", daemon=True)
            self._thread = thread
            thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        session_error: BaseException | None = None
        try:
            self._send_final_none()
            self.session.stop()
        except BaseException as error:
            session_error = error
        with self._lock:
            thread = self._thread
            self._thread = None
        if thread is not None and thread is not current_thread():
            thread.join(timeout=3.0)
            if thread.is_alive():
                raise TransportError("Teleoperation runner did not stop within 3 seconds.")
        elif thread is None and self.recorder is not None:
            self.recorder.close()
        with self._lock:
            worker_error = self._worker_error
            exit_reason = self._exit_reason
        if worker_error is not None:
            if exit_reason == "resource_cleanup_error":
                message = "Teleoperation runner resource cleanup failed."
            else:
                message = "Teleoperation runner worker failed."
            if session_error is not None:
                message = message.removesuffix(".") + "; session cleanup also failed."
            raise TransportError(message) from worker_error
        if session_error is not None:
            raise TransportError("Teleoperation session cleanup failed.") from session_error

    def clear_emergency_stop(self) -> None:
        self.session.clear_emergency_stop()
        self.adapter.clear_emergency_stop()

    def submit_recording_command(self, command: RecordingCommand | str) -> None:
        if self.recorder is None:
            raise RecordingError("The active session is not in Record mode.")
        self._recording_commands.put(RecordingCommandRequest(command=RecordingCommand(command)))

    def execute_recording_command(
        self,
        command: RecordingCommand | str,
        *,
        client_id: str,
        command_seq: int,
        timeout_s: float = 5.0,
    ) -> RecordingCommandResult:
        if self.recorder is None:
            raise RecordingError("The active session is not in Record mode.")
        if not self.running:
            raise RecordingError("The recording runtime is not running.")
        completion = RecordingCommandCompletion()
        self._recording_commands.put(
            RecordingCommandRequest(
                command=RecordingCommand(command),
                client_id=client_id,
                command_seq=command_seq,
                completion=completion,
            )
        )
        return completion.wait(timeout_s)

    def raise_worker_error(self) -> None:
        self.session.raise_worker_error()
        with self._lock:
            error = self._worker_error
        if error is not None:
            raise TransportError("Teleoperation runner worker failed.") from error

    def metrics(self) -> TeleopRunnerMetrics:
        packet_age = getattr(self.session, "packet_age_s", lambda: None)()
        recording = None if self.recorder is None else self.recorder.metrics()
        with self._lock:
            return TeleopRunnerMetrics(
                running=self._thread is not None and self._thread.is_alive(),
                steps=self._steps,
                pose_applied_steps=self._pose_applied_steps,
                overruns=self._overruns,
                last_step_duration_s=self._last_step_duration_s,
                last_action=self._last_action,
                last_ee_position=self._last_ee_position,
                safety_state=self.adapter.state.value,
                safety_reason=self.adapter.reason,
                packet_age_s=packet_age,
                exit_reason=self._exit_reason,
                worker_error_type=(None if self._worker_error is None else type(self._worker_error).__name__),
                haptic_mode=self._haptic_mode,
                haptic_intensity=self._haptic_intensity,
                body_contact_force_n=self._body_contact_force_n,
                grasp_contact_force_n=self._grasp_contact_force_n,
                external_force_n=self._external_force_n,
                disturbance_reason=self._disturbance_reason,
                haptic_level=self.haptic_mapper.disturbance_level,
                haptic_messages_sent=self._haptic_messages_sent,
                recording_state=None if recording is None else recording.state.value,
                recording_frames=0 if recording is None else recording.frames,
                recording_completed_episodes=(
                    0 if recording is None else recording.completed_episodes
                ),
                recording_target_episodes=0 if recording is None else recording.target_episodes,
                recording_segment_index=-1 if recording is None else recording.segment_index,
                recording_success=False if recording is None else recording.success,
                recording_error=self._recording_error,
            )

    def _run(self) -> None:
        period = 1.0 / self.config.control_rate_hz
        deadline = self._clock()
        try:
            while not self._stop_event.is_set():
                started = self._clock()
                self.session.raise_worker_error()
                self._ingest_transport_recording_commands()
                self._apply_recording_commands()
                self._apply_settings_requests()
                snapshot = self.session.latest_command()
                action = self.adapter.action(
                    snapshot,
                    self.environment,
                    timed_out=self.session.is_timed_out(),
                    dt_s=period,
                )
                step_info: Mapping[str, Any] = {}
                if self.recorder is None:
                    _, _, terminated, truncated, step_info = self.environment.step(action)
                    physics_advanced = True
                else:
                    try:
                        recording_step = self.recorder.process(
                            snapshot,
                            action,
                            control_active=self.adapter.state is SafetyState.CONTROLLING,
                            control_safe=self.adapter.state
                            in {SafetyState.READY, SafetyState.CONTROLLING},
                            control_timestamp_ns=time.monotonic_ns(),
                        )
                    except RecordingError as error:
                        self._recording_error = error.message
                        terminated = False
                        truncated = False
                        physics_advanced = False
                    else:
                        terminated = recording_step.terminated
                        truncated = recording_step.truncated
                        physics_advanced = recording_step.stepped
                        step_info = recording_step.info
                    self._publish_recording_status()
                if physics_advanced:
                    annotate_step = getattr(self.adapter, "annotate_step_info", None)
                    if annotate_step is not None:
                        annotate_step(step_info)
                    else:
                        self.adapter.annotate_controller_warning(step_info.get("controller_warning"))
                self._publish_teleop_status()
                if self.haptics_enabled and physics_advanced:
                    self._update_haptics(snapshot, action, now=self._clock())
                elif self.haptics_enabled:
                    self._suspend_haptics(now=self._clock())
                self.environment.render()
                ee_pose = self.environment.get_ee_pose()
                finished = self._clock()
                step_duration = finished - started
                if self.recorder is not None and physics_advanced:
                    if step_duration > period:
                        self._recording_consecutive_overruns += 1
                    else:
                        self._recording_consecutive_overruns = 0
                    if (
                        self._recording_consecutive_overruns
                        >= self.config.recording_max_consecutive_overruns
                    ):
                        self._recording_error = (
                            "Recording could not sustain 30 Hz for "
                            f"{self._recording_consecutive_overruns} consecutive frames "
                            f"(last frame {step_duration * 1000.0:.1f} ms). "
                            "Use hardware-accelerated MuJoCo rendering or reduce scene render cost."
                        )
                        try:
                            self.recorder.fail_episode(self._recording_error)
                        except RecordingError as error:
                            self._recording_error = error.message
                        self._publish_recording_status(force=True)
                        physics_advanced = False
                        self._recording_consecutive_overruns = 0
                elif self.recorder is not None:
                    self._recording_consecutive_overruns = 0
                with self._lock:
                    self._steps += 1
                    if self.adapter.last_decision is not None and self.adapter.last_decision.pose_applied:
                        self._pose_applied_steps += 1
                    self._last_step_duration_s = step_duration
                    if physics_advanced:
                        self._last_action = tuple(
                            float(value) for value in np.asarray(action).reshape(-1)
                        )
                    self._last_ee_position = tuple(
                        float(value) for value in np.asarray(ee_pose["position"]).reshape(-1)
                    )
                if terminated or truncated:
                    with self._lock:
                        self._exit_reason = (
                            "environment_terminated" if terminated else "environment_truncated"
                        )
                    return
                deadline += period
                remaining = deadline - self._clock()
                if remaining > 0:
                    self._stop_event.wait(remaining)
                else:
                    with self._lock:
                        self._overruns += 1
                    deadline = self._clock()
        except BaseException as error:
            with self._lock:
                self._worker_error = error
                self._exit_reason = "worker_error"
            self._stop_event.set()
        finally:
            self._fail_pending_recording_commands("Recording runtime stopped before execution.")
            cleanup_error: BaseException | None = None
            try:
                if self.recorder is not None:
                    self.recorder.close()
            except BaseException as error:
                cleanup_error = error
            try:
                self.environment.release_thread_resources()
            except BaseException as error:
                if cleanup_error is None:
                    cleanup_error = error
            if cleanup_error is not None:
                with self._lock:
                    if self._worker_error is None:
                        self._worker_error = cleanup_error
                        self._exit_reason = "resource_cleanup_error"
            with self._lock:
                if self._exit_reason is None:
                    self._exit_reason = "stopped"

    def _publish_teleop_status(self) -> None:
        """Tell each phone that wants it when its arm's safety state or reason changes."""
        for channel in self._channels:
            send = getattr(channel.session, "send_teleop_status", None)
            if send is None:
                continue
            current = (channel.adapter.state.value, channel.adapter.reason)
            if current == channel.last_teleop_status:
                continue
            channel.last_teleop_status = current
            send({"type": "teleop_status", "safety_state": current[0], "safety_reason": current[1]})

    def _episode_in_progress(self) -> bool:
        if self.recorder is None:
            return False
        state = self.recorder.metrics().state
        return getattr(state, "value", state) in {
            RecordingState.ARMED.value,
            RecordingState.CAPTURING.value,
            RecordingState.PAUSED.value,
        }

    def _apply_action_config(self, config: Any) -> None:
        self.adapter.reconfigure(config)
        if self.recorder is not None:
            # Episodes copy this when they begin, so the next one records the new values.
            self.recorder.session_metadata["adapter"] = config.as_metadata()

    def _apply_settings_requests(self) -> None:
        """Apply the phone's settings between clutch presses, never mid-episode."""
        settings = self.operator_settings
        if settings is None:
            return
        drain = getattr(self.session, "drain_settings_requests", None)
        if drain is not None:
            self._settings_requests.extend(drain())
        locked = self._episode_in_progress()
        if self._settings_requests and not locked and self.adapter.state is SafetyState.CONTROLLING:
            return  # wait for the clutch release rather than jump mid-motion
        while self._settings_requests:
            request = self._settings_requests.popleft()
            error: OperatorSettingsError | None = None
            if locked:
                error = OperatorSettingsError(
                    "episode_active", "Settings can change after the episode ends."
                )
            else:
                try:
                    config = settings.reset() if request.reset else settings.apply_phone(request.motion)
                except OperatorSettingsError as refused:
                    error = refused
                else:
                    self._apply_action_config(config)
            self._publish_settings_status(locked=locked, ack_seq=request.seq, error=error)
        if locked != self._settings_locked:
            self._publish_settings_status(locked=locked)

    def _publish_settings_status(
        self,
        *,
        locked: bool,
        ack_seq: int | None = None,
        error: OperatorSettingsError | None = None,
    ) -> None:
        self._settings_locked = locked
        send = getattr(self.session, "send_settings_status", None)
        if send is None or self.operator_settings is None:
            return
        send(settings_status_payload(self.operator_settings, locked=locked, ack_seq=ack_seq, error=error))

    def _ingest_transport_recording_commands(self) -> None:
        drain = getattr(self.session, "drain_recording_commands", None)
        if drain is None:
            return
        for command in drain():
            if isinstance(command, RecordingCommandRequest):
                self._recording_commands.put(command)
            else:
                self._recording_commands.put(
                    RecordingCommandRequest(command=RecordingCommand(command))
                )

    def _apply_recording_commands(self) -> None:
        if self.recorder is None:
            return
        while not self._recording_commands.empty():
            request = self._recording_commands.get()
            command = request.command
            accepted = True
            unexpected_error: BaseException | None = None
            command_key = (
                None
                if request.client_id is None or request.command_seq is None
                else (request.client_id, request.command_seq)
            )
            try:
                if request.duplicate:
                    if command_key is not None and command_key in self._recording_command_results:
                        accepted, self._recording_error = self._recording_command_results[command_key]
                else:
                    if command is RecordingCommand.START_EPISODE:
                        self.recorder.begin_episode()
                        self.adapter.reset(self.environment)
                        self._reset_channels()
                    elif command is RecordingCommand.FINISH_EPISODE:
                        self.recorder.finish_episode()
                    elif command is RecordingCommand.SAVE_EPISODE:
                        self.recorder.save_episode()
                    elif command is RecordingCommand.RETRY_EPISODE:
                        self.recorder.retry_episode()
                        self.adapter.reset(self.environment)
                        self._reset_channels()
                    elif command is RecordingCommand.DISCARD_EPISODE:
                        self.recorder.discard_episode()
                    self._recording_error = None
            except RecordingError as error:
                accepted = False
                self._recording_error = error.message
            except BaseException as error:
                accepted = False
                unexpected_error = error
                self._recording_error = str(error) or type(error).__name__
            if not request.duplicate and command_key is not None:
                self._recording_command_results[command_key] = (
                    accepted,
                    self._recording_error,
                )
            self._publish_recording_status(
                force=True,
                command_request=request,
                command_accepted=accepted,
            )
            if request.completion is not None:
                recording = self.recorder.metrics()
                request.completion.resolve(
                    RecordingCommandResult(
                        command=command,
                        accepted=accepted,
                        state=recording.state.value,
                        frames=recording.frames,
                        completed_episodes=recording.completed_episodes,
                        target_episodes=recording.target_episodes,
                        success=recording.success,
                        error=self._recording_error,
                    )
                )
            if unexpected_error is not None:
                raise unexpected_error

    def _fail_pending_recording_commands(self, message: str) -> None:
        while not self._recording_commands.empty():
            request = self._recording_commands.get()
            if request.completion is None:
                continue
            recording = None if self.recorder is None else self.recorder.metrics()
            request.completion.resolve(
                RecordingCommandResult(
                    command=request.command,
                    accepted=False,
                    state="FAILED" if recording is None else recording.state.value,
                    frames=0 if recording is None else recording.frames,
                    completed_episodes=(
                        0 if recording is None else recording.completed_episodes
                    ),
                    target_episodes=(0 if recording is None else recording.target_episodes),
                    success=False if recording is None else recording.success,
                    error=message,
                )
            )

    def _publish_recording_status(
        self,
        *,
        force: bool = False,
        command_request: RecordingCommandRequest | None = None,
        command_accepted: bool | None = None,
    ) -> None:
        if self.recorder is None:
            return
        recording = self.recorder.metrics()
        status = (
            recording.state.value,
            recording.episode_index,
            recording.completed_episodes,
            recording.frames,
            recording.segment_index,
            recording.success,
            self._recording_error,
        )
        if not force and status == self._last_recording_status:
            return
        self._last_recording_status = status
        send = getattr(self.session, "send_recording_status", None)
        if send is not None:
            payload = {
                "type": "recording_status",
                "state": recording.state.value,
                "episode_index": recording.episode_index,
                "completed_episodes": recording.completed_episodes,
                "target_episodes": recording.target_episodes,
                "frames": recording.frames,
                "segment_index": recording.segment_index,
                "success": recording.success,
                "error": self._recording_error,
            }
            if command_request is not None and command_request.client_id is not None:
                payload["command_ack"] = {
                    "command": command_request.command.value,
                    "command_client_id": command_request.client_id,
                    "command_seq": command_request.command_seq,
                    "accepted": bool(command_accepted),
                }
            send(payload)

    def _send_final_none(self) -> None:
        for channel in self._channels:
            session_id = getattr(channel.session, "session_id", None)
            if not isinstance(session_id, str):
                continue
            state = HapticState(
                session_id=session_id,
                feedback_seq=channel.session.next_feedback_sequence(),
                source_timestamp_ns=time.monotonic_ns(),
                mode="NONE",
                intensity=0.0,
                ttl_ms=100,
            )
            channel.session.send_haptic(state)

    def _suspend_haptics(self, *, now: float) -> None:
        for channel in self._channels:
            if not channel.haptic_feedback_allowed and self._haptic_mode == "NONE":
                continue
            channel.contact_detector.reset()
            command = channel.haptic_mapper.update(
                RobotContactState(body_collision=False, grasp_hold=False),
                now=now,
            )
            channel.haptic_feedback_allowed = False
            self._body_contact_force_n = 0.0
            self._grasp_contact_force_n = 0.0
            self._external_force_n = 0.0
            self._disturbance_reason = "unavailable"
            self._send_haptic_command(channel, command)
        self._haptic_feedback_allowed = any(item.haptic_feedback_allowed for item in self._channels)

    def _update_haptics(self, snapshot: Any, action: Any, *, now: float) -> None:
        values = np.asarray(action).reshape(-1)
        for channel in self._channels:
            self._update_channel_haptics(channel, channel.snapshot(snapshot), values, now=now)
        self._haptic_feedback_allowed = any(item.haptic_feedback_allowed for item in self._channels)

    def _update_channel_haptics(
        self, channel: _ArmChannel, snapshot: Any, action: np.ndarray, *, now: float
    ) -> None:
        feedback_allowed = bool(
            snapshot is not None
            and snapshot.session_active
            and snapshot.tracking_state is TrackingState.TRACKING
            and not channel.session.is_timed_out()
        )
        command: HapticCommand | None
        if not feedback_allowed:
            if not channel.haptic_feedback_allowed:
                return
            channel.contact_detector.reset()
            contact = RobotContactState(body_collision=False, grasp_hold=False)
            disturbance = DisturbanceEstimate.unavailable()
            command = channel.haptic_mapper.update(contact, now=now, disturbance=disturbance)
        else:
            if channel.arm is None:
                forces = self.environment.get_contact_forces()
                disturbance = self.environment.get_disturbance()
            else:
                forces = self.environment.get_contact_forces(channel.arm)
                disturbance = self.environment.get_disturbance(channel.arm)
            contact = channel.contact_detector.update(
                forces,
                gripper_command=float(action[channel.gripper_index]),
                now=now,
            )
            command = channel.haptic_mapper.update(contact, now=now, disturbance=disturbance)
        channel.haptic_feedback_allowed = feedback_allowed
        with self._lock:
            self._body_contact_force_n = contact.body_force_n
            self._grasp_contact_force_n = contact.grasp_force_n
            self._external_force_n = disturbance.force_n
            self._disturbance_reason = disturbance.reason
        self._send_haptic_command(channel, command)

    def _send_haptic_command(self, channel: _ArmChannel, command: HapticCommand | None) -> None:
        if command is None:
            return
        state = HapticState(
            session_id=channel.session.session_id,
            feedback_seq=channel.session.next_feedback_sequence(),
            source_timestamp_ns=time.monotonic_ns(),
            mode=command.mode,
            intensity=command.intensity,
            ttl_ms=command.ttl_ms,
        )
        channel.session.send_haptic(state)
        with self._lock:
            self._haptic_mode = command.mode
            self._haptic_intensity = command.intensity
            self._haptic_messages_sent += 1

    def __enter__(self) -> TeleopRunner:
        self.start()
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.stop()
