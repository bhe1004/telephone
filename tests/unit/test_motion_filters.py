from __future__ import annotations

import numpy as np
import pytest

from telephone.control.pose_utils import rotation_matrix_to_vector, rotation_vector_to_matrix
from telephone.protocol.snapshot import TeleopEvent, TeleopSnapshot, TrackingState
from telephone.teleop.action_adapter import PhoneActionAdapter, PhoneActionConfig
from telephone.teleop.motion_filters import Deadband, OneEuroFilter, SetpointLimiter

DT = 1.0 / 30.0


def _limiter(**overrides) -> SetpointLimiter:
    limits = {
        "max_linear_speed_m_s": 0.5,
        "max_linear_acceleration_m_s2": 2.5,
        "max_angular_speed_rad_s": 1.5,
        "max_angular_acceleration_rad_s2": 8.0,
    }
    limits.update(overrides)
    limiter = SetpointLimiter(**limits)
    limiter.reset(np.zeros(3), np.eye(3))
    return limiter


def test_setpoint_limiter_respects_speed_and_acceleration_and_lands_without_overshoot() -> None:
    limiter = _limiter()
    goal = np.array([0.30, 0.0, 0.0])
    positions = [np.zeros(3)]
    for _ in range(90):
        position, _ = limiter.advance(goal, np.eye(3), DT)
        positions.append(position)
    path = np.asarray(positions)[:, 0]
    velocity = np.diff(path) / DT
    acceleration = np.diff(velocity) / DT

    assert velocity.max() <= 0.5 + 1e-9
    assert np.abs(acceleration).max() <= 2.5 + 1e-6
    assert path.max() <= 0.30 + 1e-12
    assert path[-1] == pytest.approx(0.30)


def test_setpoint_limiter_bounds_angular_speed() -> None:
    limiter = _limiter()
    goal = rotation_vector_to_matrix(np.array([0.0, 0.0, 1.0]))
    previous = np.eye(3)
    for _ in range(60):
        _, rotation = limiter.advance(np.zeros(3), goal, DT)
        step = np.linalg.norm(rotation_matrix_to_vector(rotation @ previous.T))
        assert step / DT <= 1.5 + 1e-9
        previous = rotation
    np.testing.assert_allclose(previous, goal, atol=1e-9)
    assert limiter.limited is False


def test_setpoint_limiter_requires_start_pose_and_positive_dt() -> None:
    limiter = SetpointLimiter(
        max_linear_speed_m_s=1.0,
        max_linear_acceleration_m_s2=1.0,
        max_angular_speed_rad_s=1.0,
        max_angular_acceleration_rad_s2=1.0,
    )
    with pytest.raises(RuntimeError, match="reset"):
        limiter.advance(np.zeros(3), np.eye(3), DT)
    limiter.reset(np.zeros(3), np.eye(3))
    with pytest.raises(ValueError, match="dt_s"):
        limiter.advance(np.zeros(3), np.eye(3), 0.0)
    with pytest.raises(ValueError, match="positive"):
        SetpointLimiter(
            max_linear_speed_m_s=0.0,
            max_linear_acceleration_m_s2=1.0,
            max_angular_speed_rad_s=1.0,
            max_angular_acceleration_rad_s2=1.0,
        )


def test_one_euro_filter_reduces_jitter_but_follows_fast_motion() -> None:
    rng = np.random.default_rng(0)
    still = OneEuroFilter(min_cutoff_hz=1.0, beta=5.0)
    noisy = rng.normal(0.0, 0.001, size=(120, 3))
    filtered = np.asarray([still(sample, index / 60.0) for index, sample in enumerate(noisy)])
    assert filtered[30:].std() < 0.3 * noisy[30:].std()

    moving = OneEuroFilter(min_cutoff_hz=1.0, beta=5.0)
    times = np.arange(60) / 60.0
    ramp = np.stack([times * 0.5, np.zeros(60), np.zeros(60)], axis=1)
    output = np.asarray([moving(sample, t) for sample, t in zip(ramp, times, strict=True)])
    lag_m = ramp[-1, 0] - output[-1, 0]
    assert 0.0 <= lag_m < 0.02


def test_one_euro_filter_restarts_after_a_gap_or_clock_reversal() -> None:
    one_euro = OneEuroFilter(min_cutoff_hz=1.0, beta=0.0)
    one_euro(np.zeros(3), 0.0)
    np.testing.assert_allclose(one_euro(np.ones(3), 2.0), np.ones(3))
    np.testing.assert_allclose(one_euro(np.full(3, 5.0), 1.0), np.full(3, 5.0))


def test_deadband_ignores_small_wander_and_moves_continuously_beyond_it() -> None:
    deadband = Deadband(0.001)
    deadband(np.zeros(3))
    np.testing.assert_allclose(deadband(np.array([0.0008, 0.0, 0.0])), np.zeros(3))
    np.testing.assert_allclose(deadband(np.array([0.0030, 0.0, 0.0])), [0.0020, 0.0, 0.0])
    np.testing.assert_allclose(deadband(np.array([0.0025, 0.0, 0.0])), [0.0020, 0.0, 0.0])
    assert Deadband(0.0)(np.array([1.0, 2.0, 3.0]))[2] == 3.0
    with pytest.raises(ValueError):
        Deadband(-1.0)


class _StillEnvironment:
    def zero_action(self) -> np.ndarray:
        return np.zeros(7, dtype=np.float32)

    def get_ee_pose(self) -> dict[str, np.ndarray]:
        return {"position": np.array([0.4, 0.0, 0.5]), "quaternion_xyzw": np.array([0.0, 0.0, 0.0, 1.0])}


def _snapshot(seq: int, position, *, clutch: bool = True) -> TeleopSnapshot:
    return TeleopSnapshot(
        packet_seq=seq,
        pose_seq=seq,
        received_timestamp_ns=int(seq * DT * 1e9),
        source_timestamp_ns=None,
        session_id="session-0123456789abcdef0123456789abcdef",
        session_active=True,
        clutch=clutch,
        emergency_stop=False,
        position_m=np.asarray(position, dtype=np.float64),
        orientation_xyzw=np.array([0.0, 0.0, 0.0, 1.0]),
        gripper=0.0,
        tracking_state=TrackingState.TRACKING,
        event=TeleopEvent.POSE,
    )


def test_adapter_limits_a_phone_flick_and_reports_it() -> None:
    env = _StillEnvironment()
    adapter = PhoneActionAdapter(PhoneActionConfig(phone_to_robot_rotation=np.eye(3)))
    adapter.reset(env)
    adapter.action(_snapshot(0, [0.0, 0.0, 0.0]), env, timed_out=False, dt_s=DT)
    action = adapter.action(_snapshot(1, [0.3, 0.0, 0.0]), env, timed_out=False, dt_s=DT)

    # A 30 cm jump in one frame becomes one acceleration-limited step.
    assert action[0] == pytest.approx(2.5 * DT * DT)
    assert adapter.reason == "tracking_speed_limited"


def test_adapter_reclutch_restarts_shaping_from_rest() -> None:
    env = _StillEnvironment()
    adapter = PhoneActionAdapter(PhoneActionConfig(phone_to_robot_rotation=np.eye(3)))
    adapter.reset(env)
    adapter.action(_snapshot(0, [0.0, 0.0, 0.0]), env, timed_out=False, dt_s=DT)
    for seq in range(1, 6):
        adapter.action(_snapshot(seq, [0.3, 0.0, 0.0]), env, timed_out=False, dt_s=DT)

    adapter.action(_snapshot(6, [0.3, 0.0, 0.0], clutch=False), env, timed_out=False, dt_s=DT)
    captured = adapter.action(_snapshot(7, [0.3, 0.0, 0.0]), env, timed_out=False, dt_s=DT)
    held = adapter.action(_snapshot(8, [0.3, 0.0, 0.0]), env, timed_out=False, dt_s=DT)

    np.testing.assert_allclose(captured[:6], 0.0, atol=1e-9)
    np.testing.assert_allclose(held[:6], 0.0, atol=1e-9)
    assert adapter.reason == "tracking"
