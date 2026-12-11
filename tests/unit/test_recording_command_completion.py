from __future__ import annotations

import time
from types import SimpleNamespace

import numpy as np

from telephone.control.disturbance import DisturbanceEstimate
from telephone.datasets.recorder import RecordingStep
from telephone.errors import RecordingError
from telephone.haptics.state import ContactForces
from telephone.protocol.snapshot import TeleopEvent, TeleopSnapshot, TrackingState
from telephone.teleop.runner import TeleopRunner, TeleopRunnerConfig


class _Environment:
    def step(self, action):
        return {}, 0.0, False, False, {}

    def zero_action(self):
        return np.zeros(7, dtype=np.float32)

    def get_ee_pose(self):
        return {
            "position": np.zeros(3, dtype=np.float32),
            "quaternion_xyzw": np.array([0.0, 0.0, 0.0, 1.0], dtype=np.float32),
        }

    def get_contact_forces(self) -> ContactForces:
        return ContactForces()

    def get_disturbance(self) -> DisturbanceEstimate:
        return DisturbanceEstimate.unavailable()

    def render(self):
        return None

    def prepare_for_thread_transfer(self) -> None:
        return None

    def release_thread_resources(self) -> None:
        return None


class _Session:
    session_id = "session-record-command-0123456789abcdef"

    def __init__(self) -> None:
        now = time.monotonic_ns()
        self._snapshot = TeleopSnapshot(
            packet_seq=1,
            pose_seq=1,
            received_timestamp_ns=now,
            source_timestamp_ns=now,
            session_id=self.session_id,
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

    def stop(self) -> None:
        return None

    def latest_command(self):
        return self._snapshot

    def next_feedback_sequence(self) -> int:
        return 0

    def send_haptic(self, state) -> None:
        return None

    def is_timed_out(self) -> bool:
        return False

    def clear_emergency_stop(self) -> None:
        return None

    def raise_worker_error(self) -> None:
        return None


class _CommandRecorder:
    def __init__(self) -> None:
        self.state = "READY"
        self.calls: list[str] = []
        self.closed = False

    def metrics(self):
        return SimpleNamespace(
            state=SimpleNamespace(value=self.state),
            episode_index=0,
            target_episodes=2,
            completed_episodes=0,
            frames=0,
            segment_index=-1,
            success=False,
            failure=None,
        )

    def process(self, *args, **kwargs) -> RecordingStep:
        return RecordingStep(stepped=False)

    def begin_episode(self) -> None:
        self.calls.append("START_EPISODE")
        if self.state != "READY":
            raise RecordingError(f"Cannot start from {self.state}.")
        self.state = "ARMED"

    def finish_episode(self) -> None:
        self.calls.append("FINISH_EPISODE")
        raise RecordingError("An empty episode cannot enter review.")

    def save_episode(self) -> None:
        self.calls.append("SAVE_EPISODE")

    def retry_episode(self) -> None:
        self.calls.append("RETRY_EPISODE")

    def discard_episode(self) -> None:
        self.calls.append("DISCARD_EPISODE")

    def close(self) -> None:
        self.closed = True


def test_reliable_recording_command_completes_after_runtime_execution() -> None:
    recorder = _CommandRecorder()
    runner = TeleopRunner(
        environment=_Environment(),
        session=_Session(),
        recorder=recorder,
        config=TeleopRunnerConfig(control_rate_hz=30.0),
    )
    runner.start()
    try:
        started = runner.execute_recording_command(
            "START_EPISODE",
            client_id="native-client",
            command_seq=3,
        )
        rejected = runner.execute_recording_command(
            "FINISH_EPISODE",
            client_id="native-client",
            command_seq=4,
        )

        assert started.accepted is True
        assert started.state == "ARMED"
        assert rejected.accepted is False
        assert rejected.state == "ARMED"
        assert rejected.error == "An empty episode cannot enter review."
        assert recorder.calls == ["START_EPISODE", "FINISH_EPISODE"]
    finally:
        runner.stop()
    assert recorder.closed is True
