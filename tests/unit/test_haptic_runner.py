from __future__ import annotations

import time
from types import SimpleNamespace

import numpy as np
import pytest

from telephone.control.disturbance import DisturbanceEstimate
from telephone.datasets.recorder import RecordingStep
from telephone.errors import RecordingError, TransportError
from telephone.haptics.detector import ContactDetectorConfig, RobotContactDetector
from telephone.haptics.mapper import HapticMapper, HapticMapperConfig
from telephone.haptics.state import ContactForces
from telephone.protocol.haptic import HapticState
from telephone.protocol.snapshot import TeleopEvent, TeleopSnapshot, TrackingState
from telephone.teleop.runner import TeleopRunner, TeleopRunnerConfig

SESSION_ID = "session-haptic-runner-0123456789abcdef"


class ContactEnvironment:
    def __init__(self) -> None:
        self.steps = 0

    def step(self, action):
        self.steps += 1
        return {}, 0.0, False, False, {}

    def zero_action(self):
        return np.zeros(7, dtype=np.float32)

    def get_ee_pose(self):
        return {
            "position": np.zeros(3, dtype=np.float32),
            "quaternion_xyzw": np.array([0.0, 0.0, 0.0, 1.0], dtype=np.float32),
        }

    def get_contact_forces(self) -> ContactForces:
        return ContactForces(body_force_n=20.0)

    def get_disturbance(self) -> DisturbanceEstimate:
        return DisturbanceEstimate(force_n=20.0, valid=True, reason="ok")

    def render(self):
        return None

    def prepare_for_thread_transfer(self) -> None:
        return None

    def release_thread_resources(self) -> None:
        return None


class CapturingSession:
    session_id = SESSION_ID

    def __init__(self) -> None:
        self.feedback: list[HapticState] = []
        self._next_feedback_sequence = 0
        self._snapshot = TeleopSnapshot(
            packet_seq=1,
            pose_seq=1,
            received_timestamp_ns=time.monotonic_ns(),
            source_timestamp_ns=time.monotonic_ns(),
            session_id=SESSION_ID,
            session_active=True,
            clutch=False,
            emergency_stop=False,
            position_m=np.zeros(3),
            orientation_xyzw=np.array([0.0, 0.0, 0.0, 1.0]),
            gripper=0.0,
            tracking_state=TrackingState.TRACKING,
            event=TeleopEvent.POSE,
        )

    def start(self) -> None:
        return None

    def latest_command(self) -> TeleopSnapshot:
        return self._snapshot

    def send_haptic(self, state: HapticState) -> None:
        self.feedback.append(state)

    def next_feedback_sequence(self) -> int:
        sequence = self._next_feedback_sequence
        self._next_feedback_sequence += 1
        return sequence

    def is_timed_out(self) -> bool:
        return False

    def stop(self) -> None:
        return None

    def clear_emergency_stop(self) -> None:
        return None

    def raise_worker_error(self) -> None:
        return None


def test_runner_publishes_contact_haptic_and_final_none() -> None:
    environment = ContactEnvironment()
    session = CapturingSession()
    runner = TeleopRunner(
        environment=environment,
        session=session,
        haptics_enabled=True,
        contact_detector=RobotContactDetector(
            ContactDetectorConfig(body_on_debounce_s=0.0, body_off_debounce_s=0.0)
        ),
        haptic_mapper=HapticMapper(HapticMapperConfig(heartbeat_s=0.05, ttl_ms=150)),
        config=TeleopRunnerConfig(control_rate_hz=100.0),
    )
    runner.start()
    deadline = time.monotonic() + 1.0
    while not any(state.mode == "BODY_COLLISION" for state in session.feedback):
        if time.monotonic() >= deadline:
            raise AssertionError(f"No collision feedback: {runner.metrics()}")
        time.sleep(0.005)
    runner.stop()

    collision = next(state for state in session.feedback if state.mode == "BODY_COLLISION")
    assert 0.0 < collision.intensity <= 1.0
    assert session.feedback[-1].mode == "NONE"
    assert session.feedback[-1].intensity == 0.0
    assert [state.feedback_seq for state in session.feedback] == list(range(len(session.feedback)))


class FailingRecorder:
    def __init__(self, *, slow: bool = False, fail_on_close: bool = False) -> None:
        self.calls = 0
        self.failed_message: str | None = None
        self.closed = False
        self.slow = slow
        self.fail_on_close = fail_on_close

    def process(self, *args, **kwargs):
        self.calls += 1
        if self.slow:
            time.sleep(0.04)
            return RecordingStep(stepped=True)
        raise RecordingError("simulated writer failure")

    def metrics(self):
        return SimpleNamespace(
            state=SimpleNamespace(value="FAILED" if self.failed_message else "ARMED"),
            episode_index=0,
            target_episodes=1,
            completed_episodes=0,
            frames=self.calls,
            segment_index=0,
            success=False,
            failure=self.failed_message,
        )

    def fail_episode(self, message: str) -> None:
        self.failed_message = message

    def close(self) -> None:
        self.closed = True
        if self.fail_on_close:
            raise RecordingError("simulated dataset finalize failure")


def test_recording_error_does_not_stop_runner_worker() -> None:
    recorder = FailingRecorder()
    runner = TeleopRunner(
        environment=ContactEnvironment(),
        session=CapturingSession(),
        recorder=recorder,
        config=TeleopRunnerConfig(control_rate_hz=30.0),
    )
    runner.start()
    deadline = time.monotonic() + 1.0
    while recorder.calls < 1:
        if time.monotonic() >= deadline:
            raise AssertionError("Recorder was not called")
        time.sleep(0.005)
    time.sleep(0.05)
    assert runner.running
    assert runner.metrics().recording_error == "simulated writer failure"
    runner.stop()


def test_runner_stop_propagates_dataset_finalize_failure() -> None:
    recorder = FailingRecorder(fail_on_close=True)
    runner = TeleopRunner(
        environment=ContactEnvironment(),
        session=CapturingSession(),
        recorder=recorder,
        config=TeleopRunnerConfig(control_rate_hz=30.0),
    )
    runner.start()
    deadline = time.monotonic() + 1.0
    while recorder.calls < 1:
        if time.monotonic() >= deadline:
            raise AssertionError("Recorder was not called")
        time.sleep(0.005)

    with pytest.raises(TransportError, match="resource cleanup failed") as captured:
        runner.stop()

    assert recorder.closed is True
    assert isinstance(captured.value.__cause__, RecordingError)
    assert captured.value.__cause__.message == "simulated dataset finalize failure"
    assert runner.metrics().exit_reason == "resource_cleanup_error"


def test_recording_aborts_after_sustained_30_hz_overruns() -> None:
    recorder = FailingRecorder(slow=True)
    runner = TeleopRunner(
        environment=ContactEnvironment(),
        session=CapturingSession(),
        recorder=recorder,
        config=TeleopRunnerConfig(
            control_rate_hz=30.0,
            recording_max_consecutive_overruns=2,
        ),
    )
    runner.start()
    deadline = time.monotonic() + 1.0
    while recorder.failed_message is None:
        if time.monotonic() >= deadline:
            raise AssertionError("Sustained recording overruns were not rejected")
        time.sleep(0.005)
    assert "could not sustain 30 Hz" in recorder.failed_message
    assert runner.running
    runner.stop()
