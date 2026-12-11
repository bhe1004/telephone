"""External disturbance estimation from the compliance controller residual.

The arm is driven by a gravity- and Coriolis-compensated joint impedance law
(:mod:`telephone.control.joint_pd`) whose Cartesian target is anchored to the
clutch reference rather than to the robot's own pose, so a blocked arm keeps a
standing tracking error instead of resetting it every control step. Under that
law the equation of motion is

    M(q) qdd + h(q, qd) = tau_cmd + tau_ext

which, in the quasi-static regime teleoperation operates in (qdd ~ 0), recovers
the external joint torque from signals the controller already owns::

    tau_ext ~ h - tau_cmd

``tau_cmd`` is read back from the actuator command *after* clipping. Estimating
from ``kp * error`` instead would overshoot once the commanded torque saturates,
because the error keeps growing while the arm can only push at its torque limit.

Joint stiffness is diagonal in joint space, so the apparent Cartesian stiffness
``(J Kp^-1 J^T)^-1`` depends on posture and the same external force would show up
as a different joint residual depending on how the arm is folded. The estimate is
therefore projected to an end-effector wrench before it is reported, which also
makes the value a physical force in newtons.

The estimate is only meaningful when the inverse kinematics actually reached the
commanded pose; a clipped or non-converged solve leaves a residual that reflects
kinematic infeasibility rather than contact, so those samples are rejected.

A real arm reports the same quantity through joint-torque sensing or a momentum
observer, so a haptic channel fed from this estimator does not depend on
simulator-privileged contact state.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from telephone.robots.base import MujocoRobotRuntime


@dataclass(frozen=True)
class DisturbanceEstimatorConfig:
    quasi_static_velocity_rad_s: float = 0.6
    saturation_margin: float = 0.02
    deadband_n: float = 1.0
    jacobian_damping: float = 1e-3

    def __post_init__(self) -> None:
        if not math.isfinite(self.quasi_static_velocity_rad_s) or self.quasi_static_velocity_rad_s <= 0.0:
            raise ValueError("quasi_static_velocity_rad_s must be finite and positive.")
        if not 0.0 <= self.saturation_margin < 1.0:
            raise ValueError("saturation_margin must be within [0, 1).")
        if not math.isfinite(self.deadband_n) or self.deadband_n < 0.0:
            raise ValueError("deadband_n must be finite and non-negative.")
        if not math.isfinite(self.jacobian_damping) or self.jacobian_damping <= 0.0:
            raise ValueError("jacobian_damping must be finite and positive.")


@dataclass(frozen=True)
class DisturbanceEstimate:
    """One external-wrench sample with the reason it may not be usable."""

    force_n: float = 0.0
    moment_nm: float = 0.0
    joint_torque_nm: float = 0.0
    valid: bool = False
    saturated: bool = False
    reason: str = "unavailable"

    def __post_init__(self) -> None:
        for field_name in ("force_n", "moment_nm", "joint_torque_nm"):
            value = float(getattr(self, field_name))
            if not math.isfinite(value) or value < 0.0:
                raise ValueError(f"{field_name} must be finite and non-negative.")
            object.__setattr__(self, field_name, value)
        if self.valid and self.reason != "ok":
            raise ValueError("A valid disturbance estimate must carry reason 'ok'.")
        if not self.valid and self.reason == "ok":
            raise ValueError("Reason 'ok' is reserved for valid disturbance estimates.")

    @classmethod
    def unavailable(cls) -> DisturbanceEstimate:
        """The estimate an environment reports when it runs no compliance controller."""
        return cls()


class DisturbanceEstimator:
    """Recover the external end-effector wrench from the impedance residual."""

    def __init__(self, robot: MujocoRobotRuntime, config: DisturbanceEstimatorConfig | None = None) -> None:
        self.robot = robot
        self.config = DisturbanceEstimatorConfig() if config is None else config
        degrees_of_freedom = int(robot.model.nv)
        self._jacobian_position = np.zeros((3, degrees_of_freedom), dtype=np.float64)
        self._jacobian_rotation = np.zeros((3, degrees_of_freedom), dtype=np.float64)

    def sample(self, *, ik_converged: bool) -> DisturbanceEstimate:
        """Estimate the external wrench from the state the last physics step used.

        Call this right after ``mj_step``: the bias force, the actuator command
        and the body kinematics all still describe the configuration that step
        was integrated from, so they form a consistent snapshot.
        """
        import mujoco

        data = self.robot.data
        bias_torque = np.asarray(data.qfrc_bias[self.robot.arm_dof_indices], dtype=np.float64)
        commanded_torque = np.asarray(data.ctrl[self.robot.arm_actuator_ids], dtype=np.float64)
        external_joint_torque = bias_torque - commanded_torque
        joint_torque_nm = float(np.linalg.norm(external_joint_torque))

        torque_limits = np.asarray(self.robot.torque_limits, dtype=np.float64)
        saturated = bool(
            np.any(np.abs(commanded_torque) >= (1.0 - self.config.saturation_margin) * torque_limits)
        )

        if not math.isfinite(joint_torque_nm):
            return DisturbanceEstimate(saturated=saturated, reason="non_finite_residual")
        if not ik_converged:
            return DisturbanceEstimate(
                joint_torque_nm=joint_torque_nm,
                saturated=saturated,
                reason="ik_not_converged",
            )

        velocity = np.asarray(self.robot.arm_velocity(), dtype=np.float64)
        if float(np.max(np.abs(velocity))) > self.config.quasi_static_velocity_rad_s:
            return DisturbanceEstimate(
                joint_torque_nm=joint_torque_nm,
                saturated=saturated,
                reason="not_quasi_static",
            )

        jacobian = self._end_effector_jacobian(mujoco)
        # tau_ext = J^T w, solved for the wrench w in damped least squares form.
        gram = jacobian @ jacobian.T + self.config.jacobian_damping * np.eye(6)
        try:
            wrench = np.linalg.solve(gram, jacobian @ external_joint_torque)
        except np.linalg.LinAlgError:
            return DisturbanceEstimate(
                joint_torque_nm=joint_torque_nm,
                saturated=saturated,
                reason="singular_jacobian",
            )
        if not np.all(np.isfinite(wrench)):
            return DisturbanceEstimate(
                joint_torque_nm=joint_torque_nm,
                saturated=saturated,
                reason="non_finite_wrench",
            )

        force_n = float(np.linalg.norm(wrench[:3]))
        moment_nm = float(np.linalg.norm(wrench[3:]))
        if force_n < self.config.deadband_n:
            force_n = 0.0
        return DisturbanceEstimate(
            force_n=force_n,
            moment_nm=moment_nm,
            joint_torque_nm=joint_torque_nm,
            valid=True,
            saturated=saturated,
            reason="ok",
        )

    def _end_effector_jacobian(self, mujoco: Any) -> np.ndarray:
        mujoco.mj_jacBody(
            self.robot.model,
            self.robot.data,
            self._jacobian_position,
            self._jacobian_rotation,
            self.robot.ee_body_id,
        )
        return np.vstack(
            (
                self._jacobian_position[:, self.robot.arm_dof_indices],
                self._jacobian_rotation[:, self.robot.arm_dof_indices],
            )
        )


@dataclass(frozen=True)
class DisturbanceQuantizerConfig:
    """Level boundaries for rendering disturbance magnitude as vibration.

    Vibrotactile intensity discrimination follows Weber's law with a fraction
    near 0.14, which leaves roughly five just-noticeable steps across a coin
    motor's usable range. Four levels stay inside that budget, and quantizing is
    also what keeps graded feedback compatible with transition-driven transport:
    a packet is owed on a level change, not on every physics step.
    """

    level_edges_n: tuple[float, ...] = (5.0, 15.0, 35.0)
    release_fraction: float = 0.8

    def __post_init__(self) -> None:
        edges = tuple(float(edge) for edge in self.level_edges_n)
        if not 1 <= len(edges) <= 3:
            raise ValueError(
                "level_edges_n must hold one to three edges; vibrotactile intensity "
                "discrimination does not support more than four distinguishable levels."
            )
        if any(not math.isfinite(edge) or edge <= 0.0 for edge in edges):
            raise ValueError("level_edges_n must be finite and positive.")
        if any(later <= earlier for earlier, later in zip(edges, edges[1:], strict=False)):
            raise ValueError("level_edges_n must be strictly increasing.")
        if not 0.0 < self.release_fraction < 1.0:
            raise ValueError("release_fraction must be within (0, 1).")
        object.__setattr__(self, "level_edges_n", edges)

    @property
    def level_count(self) -> int:
        return len(self.level_edges_n) + 1


class DisturbanceQuantizer:
    """Hysteretic magnitude-to-level mapping that will not chatter on a boundary."""

    def __init__(self, config: DisturbanceQuantizerConfig | None = None) -> None:
        self.config = DisturbanceQuantizerConfig() if config is None else config
        self._level = 0

    def reset(self) -> None:
        self._level = 0

    @property
    def level(self) -> int:
        return self._level

    def update(self, force_n: float) -> int:
        value = float(force_n)
        if not math.isfinite(value) or value < 0.0:
            raise ValueError("force_n must be finite and non-negative.")
        edges = self.config.level_edges_n
        level = self._level
        while level < len(edges) and value >= edges[level]:
            level += 1
        while level > 0 and value < edges[level - 1] * self.config.release_fraction:
            level -= 1
        self._level = level
        return level

    def intensity(self, level: int) -> float:
        if not isinstance(level, int) or isinstance(level, bool):
            raise ValueError("level must be an integer.")
        if not 0 <= level < self.config.level_count:
            raise ValueError(f"level must be within [0, {self.config.level_count - 1}].")
        if level == 0:
            return 0.0
        return float(level) / float(self.config.level_count - 1)
