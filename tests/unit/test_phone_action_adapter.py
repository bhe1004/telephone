from __future__ import annotations

import numpy as np
import pytest

from telephone.protocol.snapshot import TeleopEvent, TeleopSnapshot, TrackingState
from telephone.teleop.action_adapter import PhoneActionAdapter, PhoneActionConfig
from telephone.teleop.safety import SafetyState

SESSION_ID = "session-0123456789abcdef0123456789abcdef"


def _geometry_config(**overrides) -> PhoneActionConfig:
    """Mapping-only adapter: no smoothing or speed limits, so targets are exact."""
    return PhoneActionConfig(
        phone_to_robot_rotation=np.eye(3),
        filter_enabled=False,
        limit_setpoint_motion=False,
        **overrides,
    )


class FakeEnvironment:
    def __init__(self) -> None:
        self.position = np.array([0.4, 0.0, 0.5], dtype=np.float64)
        self.quaternion = np.array([0.0, 0.0, 0.0, 1.0], dtype=np.float64)
        self.gripper = 0.0

    def zero_action(self) -> np.ndarray:
        return np.array([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, self.gripper], dtype=np.float32)

    def get_ee_pose(self) -> dict[str, np.ndarray]:
        return {"position": self.position.copy(), "quaternion_xyzw": self.quaternion.copy()}


def _snapshot(
    *,
    packet_seq: int,
    pose_seq: int,
    position=(0.0, 0.0, 0.0),
    orientation=(0.0, 0.0, 0.0, 1.0),
    clutch=True,
    emergency_stop=False,
    tracking=TrackingState.TRACKING,
    event=TeleopEvent.POSE,
    gripper=0.0,
) -> TeleopSnapshot:
    return TeleopSnapshot(
        packet_seq=packet_seq,
        pose_seq=pose_seq,
        received_timestamp_ns=packet_seq + 1,
        source_timestamp_ns=None,
        session_id=SESSION_ID,
        session_active=True,
        clutch=clutch,
        emergency_stop=emergency_stop,
        position_m=np.asarray(position),
        orientation_xyzw=np.asarray(orientation),
        gripper=gripper,
        tracking_state=tracking,
        event=event,
    )


def test_clutch_pose_is_cumulative_relative_target_not_per_step_delta() -> None:
    env = FakeEnvironment()
    adapter = PhoneActionAdapter(_geometry_config(translation_scale=2.0))
    adapter.reset(env)

    first = adapter.action(
        _snapshot(packet_seq=0, pose_seq=0, position=(1.0, 0.0, 0.0)), env, timed_out=False
    )
    moved = adapter.action(
        _snapshot(packet_seq=1, pose_seq=1, position=(1.03, 0.0, 0.0)), env, timed_out=False
    )
    duplicate = adapter.action(
        _snapshot(packet_seq=2, pose_seq=1, position=(9.0, 0.0, 0.0)),
        env,
        timed_out=False,
    )

    np.testing.assert_allclose(first[:6], 0.0, atol=1e-7)
    np.testing.assert_allclose(moved[:3], [0.06, 0.0, 0.0], atol=1e-6)
    np.testing.assert_allclose(duplicate[:3], moved[:3], atol=1e-6)
    env.position[0] += 0.04
    remaining = adapter.action(
        _snapshot(packet_seq=3, pose_seq=1, position=(9.0, 0.0, 0.0)),
        env,
        timed_out=False,
    )
    np.testing.assert_allclose(remaining[:3], [0.02, 0.0, 0.0], atol=1e-6)


def test_timeout_tracking_loss_and_estop_require_release_before_reclutch() -> None:
    env = FakeEnvironment()
    adapter = PhoneActionAdapter(PhoneActionConfig(phone_to_robot_rotation=np.eye(3)))
    adapter.reset(env)
    adapter.action(_snapshot(packet_seq=0, pose_seq=0), env, timed_out=False)

    timeout = adapter.action(_snapshot(packet_seq=1, pose_seq=1), env, timed_out=True)
    assert adapter.state is SafetyState.TIMEOUT
    np.testing.assert_allclose(timeout[:6], 0.0)
    adapter.action(_snapshot(packet_seq=2, pose_seq=2), env, timed_out=False)
    assert adapter.state is SafetyState.PAUSED
    adapter.action(_snapshot(packet_seq=3, pose_seq=3, clutch=False), env, timed_out=False)
    assert adapter.state is SafetyState.READY
    adapter.action(_snapshot(packet_seq=4, pose_seq=4), env, timed_out=False)
    assert adapter.reason == "clutch_reference_captured"

    adapter.action(
        _snapshot(packet_seq=5, pose_seq=5, event=TeleopEvent.TRACKING_LOST),
        env,
        timed_out=False,
    )
    assert adapter.state is SafetyState.PAUSED
    adapter.action(
        _snapshot(packet_seq=6, pose_seq=6, emergency_stop=True, event=TeleopEvent.EMERGENCY_STOP),
        env,
        timed_out=False,
    )
    assert adapter.state is SafetyState.E_STOPPED
    adapter.clear_emergency_stop()
    adapter.action(_snapshot(packet_seq=7, pose_seq=7), env, timed_out=False)
    assert adapter.state is SafetyState.PAUSED


def test_action_config_rejects_non_rotation_and_invalid_limits() -> None:
    with pytest.raises(ValueError, match="proper orthonormal"):
        PhoneActionConfig(phone_to_robot_rotation=np.ones((3, 3)))
    with pytest.raises(ValueError, match="positive"):
        PhoneActionConfig(max_translation_m=0.0)


def test_new_adapter_reset_discards_previous_clutch_reference_and_target() -> None:
    env = FakeEnvironment()
    adapter = PhoneActionAdapter(_geometry_config())
    adapter.reset(env)
    adapter.action(
        _snapshot(packet_seq=0, pose_seq=0, position=(1.0, 0.0, 0.0)),
        env,
        timed_out=False,
    )
    moved = adapter.action(
        _snapshot(packet_seq=1, pose_seq=1, position=(1.04, 0.0, 0.0)),
        env,
        timed_out=False,
    )
    assert moved[0] > 0.03

    adapter.reset(env, preserve_emergency_stop=False)
    new_reference = adapter.action(
        _snapshot(packet_seq=0, pose_seq=0, position=(-2.0, 0.0, 0.0)),
        env,
        timed_out=False,
    )
    np.testing.assert_allclose(new_reference[:6], 0.0, atol=1e-7)
    assert adapter.reason == "clutch_reference_captured"


def test_phone_world_rotation_delta_is_applied_in_robot_base_frame() -> None:
    env = FakeEnvironment()
    half_sqrt = np.sqrt(0.5)
    env.quaternion = np.array([0.0, 0.0, half_sqrt, half_sqrt])
    adapter = PhoneActionAdapter(_geometry_config())
    adapter.reset(env)
    adapter.action(_snapshot(packet_seq=0, pose_seq=0), env, timed_out=False)

    angle = 0.2
    rotated = _snapshot(
        packet_seq=1,
        pose_seq=1,
        orientation=(np.sin(angle / 2.0), 0.0, 0.0, np.cos(angle / 2.0)),
    )
    action = adapter.action(rotated, env, timed_out=False)

    np.testing.assert_allclose(action[3:6], [angle, 0.0, 0.0], atol=1e-6)
