"""Clutch-relative phone pose to Telephone corrective action mapping."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field, fields, replace
from typing import Protocol

import numpy as np

from telephone.control.pose_utils import rotation_matrix_to_vector, rotation_vector_to_matrix
from telephone.protocol.snapshot import TeleopEvent, TeleopSnapshot, TrackingState
from telephone.teleop.motion_filters import Deadband, OneEuroFilter, SetpointLimiter
from telephone.teleop.safety import SafetyDecision, SafetyState


class ActionEnvironment(Protocol):
    def zero_action(self) -> np.ndarray: ...

    def get_ee_pose(self) -> dict[str, np.ndarray]: ...


def quaternion_xyzw_to_matrix(quaternion: np.ndarray) -> np.ndarray:
    x, y, z, w = np.asarray(quaternion, dtype=np.float64)
    return np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
        ],
        dtype=np.float64,
    )


@dataclass(frozen=True)
class PhoneActionConfig:
    phone_to_robot_rotation: np.ndarray = field(
        default_factory=lambda: np.array(
            [[0.0, 0.0, -1.0], [-1.0, 0.0, 0.0], [0.0, 1.0, 0.0]],
            dtype=np.float64,
        ),
        repr=False,
    )
    translation_scale: float = 1.0
    rotation_scale: float = 1.0
    max_translation_m: float = 0.25
    max_rotation_rad: float = 1.57
    # Setpoint motion limits. The setpoint follows the operator's goal no faster
    # than this, so a fast hand motion becomes a bounded, smooth robot motion.
    max_linear_speed_m_s: float = 0.5
    max_linear_acceleration_m_s2: float = 2.5
    max_angular_speed_rad_s: float = 1.5
    max_angular_acceleration_rad_s2: float = 8.0
    # False hands the operator's goal straight to the robot (no speed limits).
    limit_setpoint_motion: bool = True
    # One-Euro smoothing of the clutch-relative phone motion; filter_enabled=False
    # passes the tracked pose through unchanged.
    filter_enabled: bool = True
    position_min_cutoff_hz: float = 1.0
    position_beta: float = 5.0
    rotation_min_cutoff_hz: float = 1.0
    rotation_beta: float = 0.5
    derivative_cutoff_hz: float = 1.0
    # Hand wander smaller than this is ignored (0 disables the deadband).
    position_deadband_m: float = 0.0005
    rotation_deadband_rad: float = 0.003
    # Control period used when the caller does not pass one.
    default_control_period_s: float = 1.0 / 30.0

    def with_overrides(self, overrides: Mapping[str, float | bool]) -> PhoneActionConfig:
        """Return a copy with operator settings applied and validated."""
        return replace(self, **dict(overrides))

    def as_metadata(self) -> dict[str, object]:
        """Every mapping setting, JSON-ready, for episode metadata."""
        return {
            item.name: (value.tolist() if hasattr(value := getattr(self, item.name), "tolist") else value)
            for item in fields(self)
        }

    def __post_init__(self) -> None:
        rotation = np.asarray(self.phone_to_robot_rotation, dtype=np.float64).copy()
        if rotation.shape != (3, 3) or not np.all(np.isfinite(rotation)):
            raise ValueError("phone_to_robot_rotation must be a finite 3x3 matrix.")
        if not np.allclose(rotation.T @ rotation, np.eye(3), atol=1e-6) or not np.isclose(
            np.linalg.det(rotation), 1.0, atol=1e-6
        ):
            raise ValueError("phone_to_robot_rotation must be a proper orthonormal rotation.")
        for name in (
            "translation_scale",
            "rotation_scale",
            "max_translation_m",
            "max_rotation_rad",
            "max_linear_speed_m_s",
            "max_linear_acceleration_m_s2",
            "max_angular_speed_rad_s",
            "max_angular_acceleration_rad_s2",
            "position_min_cutoff_hz",
            "rotation_min_cutoff_hz",
            "derivative_cutoff_hz",
            "default_control_period_s",
        ):
            value = float(getattr(self, name))
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive.")
        for name in ("position_beta", "rotation_beta", "position_deadband_m", "rotation_deadband_rad"):
            value = float(getattr(self, name))
            if not math.isfinite(value) or value < 0:
                raise ValueError(f"{name} must be finite and non-negative.")
        for name in ("filter_enabled", "limit_setpoint_motion"):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"{name} must be a boolean.")
        rotation.setflags(write=False)
        object.__setattr__(self, "phone_to_robot_rotation", rotation)


class PhoneActionAdapter:
    def __init__(self, config: PhoneActionConfig | None = None) -> None:
        self.config = PhoneActionConfig() if config is None else config
        self.state = SafetyState.DISCONNECTED
        self.reason = "no_snapshot"
        self._robot_reference_position: np.ndarray | None = None
        self._robot_reference_rotation: np.ndarray | None = None
        self._phone_reference_position: np.ndarray | None = None
        self._phone_reference_rotation: np.ndarray | None = None
        self._target_position: np.ndarray | None = None
        self._target_rotation: np.ndarray | None = None
        self._goal_position: np.ndarray | None = None
        self._goal_rotation: np.ndarray | None = None
        self._last_pose_seq: int | None = None
        self._build_shaping()
        self.setpoint_limited = False
        self._last_clutch = False
        self._require_clutch_release = False
        self._emergency_stop_latched = False
        self.last_decision: SafetyDecision | None = None

    def _build_shaping(self) -> None:
        config = self.config
        self._position_filter = OneEuroFilter(
            min_cutoff_hz=config.position_min_cutoff_hz,
            beta=config.position_beta,
            derivative_cutoff_hz=config.derivative_cutoff_hz,
        )
        self._rotation_filter = OneEuroFilter(
            min_cutoff_hz=config.rotation_min_cutoff_hz,
            beta=config.rotation_beta,
            derivative_cutoff_hz=config.derivative_cutoff_hz,
        )
        self._position_deadband = Deadband(config.position_deadband_m)
        self._rotation_deadband = Deadband(config.rotation_deadband_rad)
        self._limiter = SetpointLimiter(
            max_linear_speed_m_s=config.max_linear_speed_m_s,
            max_linear_acceleration_m_s2=config.max_linear_acceleration_m_s2,
            max_angular_speed_rad_s=config.max_angular_speed_rad_s,
            max_angular_acceleration_rad_s2=config.max_angular_acceleration_rad_s2,
        )

    def reconfigure(self, config: PhoneActionConfig) -> None:
        """Switch to new operator settings between clutch presses.

        The clutch reference and the motion filters belong to the old scaling,
        so they are rebuilt; the next clutch press captures a fresh reference.
        Changing settings mid-motion would make the arm jump, so it is refused.
        """
        if self.state is SafetyState.CONTROLLING:
            raise RuntimeError("Release the clutch before changing motion settings.")
        self.config = config
        self._build_shaping()
        self._invalidate_reference()

    def reset(self, environment: ActionEnvironment, *, preserve_emergency_stop: bool = True) -> None:
        emergency_stop = self._emergency_stop_latched if preserve_emergency_stop else False
        self.__init__(self.config)
        self._emergency_stop_latched = emergency_stop
        if emergency_stop:
            self.state = SafetyState.E_STOPPED
            self.reason = "emergency_stop_latched"
        environment.zero_action()

    def latch_emergency_stop(self) -> None:
        """Stop as if this phone's stop button was pressed (another phone's was)."""
        self._emergency_stop_latched = True

    def clear_emergency_stop(self) -> None:
        self._emergency_stop_latched = False
        self._require_clutch_release = True
        self._invalidate_reference()
        self.state = SafetyState.PAUSED
        self.reason = "emergency_stop_cleared_release_clutch"

    def action(
        self,
        snapshot: TeleopSnapshot | None,
        environment: ActionEnvironment,
        *,
        timed_out: bool,
        dt_s: float | None = None,
    ) -> np.ndarray:
        period_s = self.config.default_control_period_s if dt_s is None else float(dt_s)
        hold = np.asarray(environment.zero_action(), dtype=np.float32).copy()
        if snapshot is not None:
            hold[6] = np.float32(snapshot.gripper)

        if snapshot is None:
            return self._safe(hold, SafetyState.DISCONNECTED, "no_authenticated_snapshot")
        if snapshot.emergency_stop or snapshot.event is TeleopEvent.EMERGENCY_STOP:
            self._emergency_stop_latched = True
        if self._emergency_stop_latched:
            self._pause_reference(require_release=True)
            return self._safe(hold, SafetyState.E_STOPPED, "emergency_stop_latched")
        if timed_out:
            self._pause_reference(require_release=True)
            return self._safe(hold, SafetyState.TIMEOUT, "packet_timeout")
        if not snapshot.session_active or snapshot.event is TeleopEvent.SESSION_STOPPED:
            self._pause_reference(require_release=True)
            return self._safe(hold, SafetyState.PAUSED, "session_inactive")
        if snapshot.tracking_state is not TrackingState.TRACKING or snapshot.event in {
            TeleopEvent.TRACKING_LOST,
            TeleopEvent.APP_BACKGROUND,
        }:
            self._pause_reference(require_release=True)
            return self._safe(hold, SafetyState.PAUSED, "tracking_unavailable")

        if not snapshot.clutch:
            self._require_clutch_release = False
            self._last_clutch = False
            self._invalidate_reference()
            return self._safe(hold, SafetyState.READY, "clutch_released")
        if self._require_clutch_release:
            return self._safe(hold, SafetyState.PAUSED, "release_clutch_to_resume")

        if not self._last_clutch or self._robot_reference_position is None:
            self._capture_reference(snapshot, environment)
            self._last_clutch = True
            return self._safe(hold, SafetyState.CONTROLLING, "clutch_reference_captured")

        if snapshot.pose_seq != self._last_pose_seq:
            self._update_goal(snapshot)
        self._last_clutch = True
        assert self._goal_position is not None and self._goal_rotation is not None
        if self.config.limit_setpoint_motion:
            self._target_position, self._target_rotation = self._limiter.advance(
                self._goal_position, self._goal_rotation, period_s
            )
            self.setpoint_limited = self._limiter.limited
        else:
            self._target_position = self._goal_position.copy()
            self._target_rotation = self._goal_rotation.copy()
            self.setpoint_limited = False
        pose = environment.get_ee_pose()
        current_position = np.asarray(pose["position"], dtype=np.float64)
        current_rotation = quaternion_xyzw_to_matrix(pose["quaternion_xyzw"])
        translation_error = self._target_position - current_position
        rotation_error = rotation_matrix_to_vector(self._target_rotation @ current_rotation.T)
        action = np.concatenate((translation_error, rotation_error, [snapshot.gripper])).astype(np.float32)
        reason = "tracking_speed_limited" if self.setpoint_limited else "tracking"
        return self._decision(action, SafetyState.CONTROLLING, reason, pose_applied=True)

    CONTROLLER_WARNINGS = frozenset(
        {"target_unreachable", "self_collision", "joint_limit", "near_singularity"}
    )

    def annotate_controller_warning(self, warning: object) -> None:
        """Explain in the safety reason why the arm may not be following.

        The controller reports kinematic trouble after the step the adapter
        already decided, so the warning refines the reason of that decision
        instead of changing the state: the operator still has control.
        """
        if self.state is not SafetyState.CONTROLLING or warning not in self.CONTROLLER_WARNINGS:
            return
        self.reason = f"tracking_{warning}"

    def _capture_reference(self, snapshot: TeleopSnapshot, environment: ActionEnvironment) -> None:
        pose = environment.get_ee_pose()
        self._robot_reference_position = np.asarray(pose["position"], dtype=np.float64).copy()
        self._robot_reference_rotation = quaternion_xyzw_to_matrix(pose["quaternion_xyzw"])
        self._phone_reference_position = snapshot.position_m.copy()
        self._phone_reference_rotation = quaternion_xyzw_to_matrix(snapshot.orientation_xyzw)
        self._target_position = self._robot_reference_position.copy()
        self._target_rotation = self._robot_reference_rotation.copy()
        self._goal_position = self._robot_reference_position.copy()
        self._goal_rotation = self._robot_reference_rotation.copy()
        self._limiter.reset(self._robot_reference_position, self._robot_reference_rotation)
        self._reset_shaping()
        self._last_pose_seq = snapshot.pose_seq

    def _update_goal(self, snapshot: TeleopSnapshot) -> None:
        assert self._phone_reference_position is not None
        assert self._phone_reference_rotation is not None
        assert self._robot_reference_position is not None
        assert self._robot_reference_rotation is not None
        mapping = self.config.phone_to_robot_rotation
        translation = mapping @ (snapshot.position_m - self._phone_reference_position)
        translation *= self.config.translation_scale
        translation = self._clip_norm(translation, self.config.max_translation_m)

        phone_rotation = quaternion_xyzw_to_matrix(snapshot.orientation_xyzw)
        relative_phone = phone_rotation @ self._phone_reference_rotation.T
        mapped_rotation = mapping @ relative_phone @ mapping.T
        rotation_vector = rotation_matrix_to_vector(mapped_rotation) * self.config.rotation_scale
        rotation_vector = self._clip_norm(rotation_vector, self.config.max_rotation_rad)
        if self.config.filter_enabled:
            timestamp_ns = (
                snapshot.received_timestamp_ns
                if snapshot.source_timestamp_ns is None
                else snapshot.source_timestamp_ns
            )
            timestamp_s = timestamp_ns / 1e9
            translation = self._position_deadband(self._position_filter(translation, timestamp_s))
            rotation_vector = self._rotation_deadband(
                self._rotation_filter(rotation_vector, timestamp_s)
            )
        relative_robot_rotation = rotation_vector_to_matrix(rotation_vector)
        self._goal_position = self._robot_reference_position + translation
        self._goal_rotation = relative_robot_rotation @ self._robot_reference_rotation
        self._last_pose_seq = snapshot.pose_seq

    @staticmethod
    def _clip_norm(value: np.ndarray, maximum: float) -> np.ndarray:
        norm = float(np.linalg.norm(value))
        return value if norm <= maximum else value * (maximum / norm)

    def _pause_reference(self, *, require_release: bool) -> None:
        self._invalidate_reference()
        self._last_clutch = False
        self._require_clutch_release = self._require_clutch_release or require_release

    def _invalidate_reference(self) -> None:
        self._robot_reference_position = None
        self._robot_reference_rotation = None
        self._phone_reference_position = None
        self._phone_reference_rotation = None
        self._target_position = None
        self._target_rotation = None
        self._goal_position = None
        self._goal_rotation = None
        self._last_pose_seq = None
        self._limiter.reset()
        self.setpoint_limited = False
        self._reset_shaping()

    def _reset_shaping(self) -> None:
        self._position_filter.reset()
        self._rotation_filter.reset()
        self._position_deadband.reset()
        self._rotation_deadband.reset()

    def _safe(self, action: np.ndarray, state: SafetyState, reason: str) -> np.ndarray:
        return self._decision(action, state, reason, pose_applied=False)

    def _decision(
        self,
        action: np.ndarray,
        state: SafetyState,
        reason: str,
        *,
        pose_applied: bool,
    ) -> np.ndarray:
        result = np.asarray(action, dtype=np.float32).copy()
        result.setflags(write=False)
        self.state = state
        self.reason = reason
        self.last_decision = SafetyDecision(state, reason, result, pose_applied)
        return result
