from __future__ import annotations

import time

import numpy as np
import pytest

from telephone.datasets.recorder import ActiveTimeRecorder, RecordingState
from telephone.errors import RecordingIntegrityError
from telephone.protocol.snapshot import TeleopEvent, TeleopSnapshot, TrackingState

SESSION_ID = "session-recording-0123456789abcdef"


class MemoryWriter:
    root = "memory"

    def __init__(self) -> None:
        self.frames: list[dict] = []
        self.saved: list[list[dict]] = []
        self.active = False
        self.abort_count = 0
        self.finished_metadata: list[dict] = []

    @property
    def episodes_written(self) -> int:
        return len(self.saved)

    def start_episode(self, task, metadata) -> None:
        assert not self.active
        self.active = True
        self.frames = []

    def add_frame(self, observation, action, **kwargs) -> None:
        assert self.active
        self.frames.append({"observation": observation, "action": action.copy(), **kwargs})

    def finish_episode(self, metadata) -> None:
        assert self.active
        self.saved.append(list(self.frames))
        self.finished_metadata.append(dict(metadata))
        self.frames = []
        self.active = False

    def abort_episode(self) -> None:
        if self.active:
            self.abort_count += 1
        self.frames = []
        self.active = False

    def close(self) -> None:
        self.abort_episode()


class RecordingEnvironment:
    def __init__(self) -> None:
        self.steps = 0
        self.state = np.zeros(22, dtype=np.float32)
        self.fingerprint = np.zeros(4, dtype=np.float64)

    def reset(self, *, seed=None, options=None):
        self.steps = 0
        self.state[:] = 0.0
        self.fingerprint[:] = 0.0
        return self.observe(), {}

    def settle(self):
        return self.observe()

    def observe(self):
        return {"observation.state": self.state.copy()}

    def canonicalize_action(self, action):
        value = np.asarray(action, dtype=np.float32).copy()
        value[:3] = np.clip(value[:3], -0.05, 0.05)
        value[6] = np.clip(value[6], 0.0, 1.0)
        return value

    def step(self, action):
        self.steps += 1
        action = self.canonicalize_action(action)
        gripper = float(self.state[-1])
        delta = float(np.clip(action[6] - gripper, -0.4, 0.4))
        self.state[-1] = np.float32(gripper + delta)
        self.state[0] += action[0]
        self.fingerprint[0] = self.state[0]
        self.fingerprint[1] = self.state[-1]
        observation = self.observe()
        return observation, 0.0, False, False, {"success": False}

    def zero_action(self):
        action = np.zeros(7, dtype=np.float32)
        action[6] = self.state[-1]
        return action

    def get_episode_metadata(self):
        return {"environment": "Fake-v0", "robot": "Fake-v0"}

    def get_state_fingerprint(self):
        return self.fingerprint.copy()

    def is_success(self):
        return False

    def get_task_state(self):
        return {"success": False}


def _snapshot(*, clutch: bool, packet_seq: int) -> TeleopSnapshot:
    now = time.monotonic_ns()
    return TeleopSnapshot(
        packet_seq=packet_seq,
        pose_seq=packet_seq,
        received_timestamp_ns=now,
        source_timestamp_ns=now,
        session_id=SESSION_ID,
        session_active=True,
        clutch=clutch,
        emergency_stop=False,
        position_m=np.zeros(3),
        orientation_xyzw=np.array([0.0, 0.0, 0.0, 1.0]),
        gripper=0.0,
        tracking_state=TrackingState.TRACKING,
        event=TeleopEvent.CLUTCH_PRESSED if clutch else TeleopEvent.CLUTCH_RELEASED,
    )


def _recorder() -> tuple[ActiveTimeRecorder, RecordingEnvironment, MemoryWriter]:
    environment = RecordingEnvironment()
    writer = MemoryWriter()
    recorder = ActiveTimeRecorder(
        environment=environment,
        writer=writer,
        task="lift the cube",
        target_episodes=2,
        base_seed=100,
    )
    recorder.begin_episode()
    return recorder, environment, writer


def test_only_active_clutch_segments_advance_physics_and_frames() -> None:
    recorder, environment, writer = _recorder()
    action = np.array([0.01, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0], dtype=np.float32)

    paused = recorder.process(
        _snapshot(clutch=False, packet_seq=1),
        action,
        control_active=False,
        control_timestamp_ns=1,
    )
    first = recorder.process(
        _snapshot(clutch=True, packet_seq=2),
        action,
        control_active=True,
        control_timestamp_ns=2,
    )
    released = recorder.process(
        _snapshot(clutch=False, packet_seq=3),
        action,
        control_active=False,
        control_timestamp_ns=3,
    )
    second = recorder.process(
        _snapshot(clutch=True, packet_seq=4),
        action,
        control_active=True,
        control_timestamp_ns=4,
    )

    assert not paused.stepped and not released.stepped
    assert first.stepped and second.stepped
    assert environment.steps == 2
    assert [frame["segment_index"] for frame in writer.frames] == [0, 1]
    assert [frame["control_timestamp_ns"] for frame in writer.frames] == [2, 4]
    recorder.finish_episode()
    recorder.save_episode()
    assert recorder.state is RecordingState.READY
    assert len(writer.saved[0]) == 2


def test_gripper_button_records_zero_arm_actions_until_target_is_reached() -> None:
    recorder, environment, writer = _recorder()
    gripper_action = np.array([0.04, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0], dtype=np.float32)

    results = []
    for index in range(8):
        results.append(
            recorder.process(
                _snapshot(clutch=False, packet_seq=index + 1),
                gripper_action,
                control_active=False,
                control_timestamp_ns=index,
            )
        )
        if not results[-1].stepped:
            break

    assert environment.steps == 3
    assert len(writer.frames) == 3
    assert all(np.allclose(frame["action"][:6], 0.0) for frame in writer.frames)
    assert all(frame["action"][6] == pytest.approx(1.0) for frame in writer.frames)
    assert not results[-1].stepped
    recorder.finish_episode()
    recorder.save_episode()
    assert writer.finished_metadata[0]["segments"] == 1


def test_gripper_operation_started_during_hold_finishes_after_release() -> None:
    recorder, environment, writer = _recorder()
    close = np.array([0.01, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0], dtype=np.float32)

    first = recorder.process(
        _snapshot(clutch=True, packet_seq=1),
        close,
        control_active=True,
        control_timestamp_ns=1,
    )
    assert first.stepped
    assert environment.state[-1] == pytest.approx(0.4)

    for sequence in range(2, 8):
        result = recorder.process(
            _snapshot(clutch=False, packet_seq=sequence),
            close,
            control_active=False,
            control_timestamp_ns=sequence,
        )
        if not result.stepped:
            break

    assert environment.state[-1] == pytest.approx(1.0)
    assert environment.steps == 3
    assert len(writer.frames) == 3
    assert all(np.allclose(frame["action"][:6], 0.0) for frame in writer.frames[1:])


def test_unsafe_control_state_cancels_gripper_operation_and_freezes_physics() -> None:
    recorder, environment, writer = _recorder()
    close = np.array([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0], dtype=np.float32)
    recorder.process(
        _snapshot(clutch=False, packet_seq=1),
        close,
        control_active=False,
        control_safe=True,
        control_timestamp_ns=1,
    )
    assert environment.state[-1] == pytest.approx(0.4)

    stopped = recorder.process(
        _snapshot(clutch=False, packet_seq=2),
        close,
        control_active=False,
        control_safe=False,
        control_timestamp_ns=2,
    )
    resumed = recorder.process(
        _snapshot(clutch=False, packet_seq=3),
        close,
        control_active=False,
        control_safe=True,
        control_timestamp_ns=3,
    )

    assert not stopped.stepped
    assert not resumed.stepped
    assert environment.steps == 1
    assert len(writer.frames) == 1


def test_record_mode_rejects_non_binary_gripper_target() -> None:
    recorder, _, writer = _recorder()
    analog = np.array([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.5], dtype=np.float32)

    with pytest.raises(RecordingIntegrityError, match="binary gripper targets"):
        recorder.process(
            _snapshot(clutch=False, packet_seq=1),
            analog,
            control_active=False,
            control_timestamp_ns=1,
        )

    assert recorder.state is RecordingState.FAILED
    assert writer.abort_count == 1


def test_paused_physical_mutation_aborts_episode_instead_of_stitching_hidden_transition() -> None:
    recorder, environment, writer = _recorder()
    action = np.zeros(7, dtype=np.float32)
    recorder.process(
        _snapshot(clutch=False, packet_seq=1),
        action,
        control_active=False,
        control_timestamp_ns=1,
    )
    environment.fingerprint[2] = 1.0

    with pytest.raises(RecordingIntegrityError, match="changed while recording physics was paused"):
        recorder.process(
            _snapshot(clutch=True, packet_seq=2),
            action,
            control_active=True,
            control_timestamp_ns=2,
        )

    assert recorder.state is RecordingState.FAILED
    assert writer.abort_count == 1


def test_bimanual_recorder_captures_either_gripper_and_either_clutch() -> None:
    from telephone.environment import make
    from telephone.teleop.multi_arm import MultiArmSnapshot

    environment = make(environment="LiftCube-v0", robot="OpenArm-v0", observations=["state"])
    writer = MemoryWriter()
    recorder = ActiveTimeRecorder(
        environment=environment, writer=writer, task="Lift the cube.", target_episodes=1
    )
    try:
        recorder.begin_episode()
        idle = {"left": _snapshot(packet_seq=1, clutch=False), "right": _snapshot(packet_seq=1, clutch=False)}
        hold = environment.zero_action()
        hold[list(environment.action_spec.gripper_indices)] = 0.0

        # Nothing held and both grippers still: physics stays paused.
        step = recorder.process(
            MultiArmSnapshot(arms=idle, timed_out={"left": False, "right": False}),
            hold,
            control_active=False,
            control_timestamp_ns=time.monotonic_ns(),
        )
        assert not step.stepped

        # Closing only the right gripper is recorded, with the left one unchanged.
        close_right = hold.copy()
        close_right[environment.action_spec.gripper_indices[1]] = 1.0
        step = recorder.process(
            MultiArmSnapshot(arms=idle, timed_out={"left": False, "right": False}),
            close_right,
            control_active=False,
            control_timestamp_ns=time.monotonic_ns(),
        )
        assert step.stepped
        recorded = writer.frames[-1]["action"]
        assert recorded[environment.action_spec.gripper_indices[0]] == 0.0
        assert recorded[environment.action_spec.gripper_indices[1]] == 1.0

        # Holding only the left clutch is active time too.
        left_clutch = {
            "left": _snapshot(packet_seq=2, clutch=True),
            "right": _snapshot(packet_seq=2, clutch=False),
        }
        frames = len(writer.frames)
        step = recorder.process(
            MultiArmSnapshot(arms=left_clutch, timed_out={"left": False, "right": False}),
            close_right,
            control_active=True,
            control_timestamp_ns=time.monotonic_ns(),
        )
        assert step.stepped and len(writer.frames) == frames + 1
    finally:
        recorder.close()
        environment.close()
