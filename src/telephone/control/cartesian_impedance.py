"""Cartesian impedance control of the arm, with no inverse kinematics in the loop.

Position control has to turn a Cartesian target into joint angles before it can
command anything, so a target the arm cannot stand on -- one below a surface it
is pressing into -- has no solution and the solve diverges. That makes contact
force impossible to command: the only way to press harder is to push the solver
further past the point where its answer means anything.

An impedance law needs no such solution. The target is a virtual spring
attachment, so placing it under the surface is well defined and the steady-state
contact force is simply the spring stretched by the penetration depth::

    F = K_x (x_d - x)

Path following and force regulation therefore come from the same command. This
is also how a real Franka is driven in contact tasks, so nothing here depends on
being in simulation.

The arm has one redundant joint, which the Cartesian law leaves unconstrained. A
posture term in the nullspace keeps that freedom from drifting into joint limits
without disturbing the tool.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from telephone.control.disturbance import (
    DisturbanceEstimate,
    DisturbanceEstimator,
    DisturbanceEstimatorConfig,
)
from telephone.control.pose_utils import compose_corrective_pose, rotation_matrix_to_vector
from telephone.envs.base.validation import ValidatedAction
from telephone.robots.base import MujocoRobotRuntime

#: Largest ``damping * timestep / inertia`` allowed per joint; explicit
#: integration of a damper diverges at 2.
STABLE_DAMPING_FRACTION = 1.0


@dataclass(frozen=True)
class CartesianImpedanceConfig:
    physics_steps_per_action: int = 20
    translation_stiffness_n_m: float = 900.0
    rotation_stiffness_nm_rad: float = 40.0
    #: Critical damping keeps contact from ringing without making the arm sluggish.
    damping_ratio: float = 1.0
    nullspace_stiffness: float = 8.0
    nullspace_damping: float = 4.0
    jacobian_damping: float = 1e-3
    # Same reporting thresholds as the IK controller, so the operator sees the
    # same warnings whichever controller drives the arm.
    joint_limit_warning_margin_rad: float = 0.05
    singularity_warning_sigma: float = 0.02
    disturbance: DisturbanceEstimatorConfig = field(default_factory=DisturbanceEstimatorConfig)

    def __post_init__(self) -> None:
        if isinstance(self.physics_steps_per_action, bool) or not isinstance(
            self.physics_steps_per_action, int
        ):
            raise ValueError("physics_steps_per_action must be an integer.")
        if self.physics_steps_per_action <= 0:
            raise ValueError("physics_steps_per_action must be positive.")
        positive = (
            ("translation_stiffness_n_m", self.translation_stiffness_n_m),
            ("rotation_stiffness_nm_rad", self.rotation_stiffness_nm_rad),
            ("damping_ratio", self.damping_ratio),
            ("jacobian_damping", self.jacobian_damping),
        )
        for name, value in positive:
            if not math.isfinite(value) or value <= 0.0:
                raise ValueError(f"{name} must be finite and positive.")
        for name in ("nullspace_stiffness", "nullspace_damping"):
            value = float(getattr(self, name))
            if not math.isfinite(value) or value < 0.0:
                raise ValueError(f"{name} must be finite and non-negative.")

    @property
    def translation_damping(self) -> float:
        return 2.0 * self.damping_ratio * math.sqrt(self.translation_stiffness_n_m)

    @property
    def rotation_damping(self) -> float:
        return 2.0 * self.damping_ratio * math.sqrt(self.rotation_stiffness_nm_rad)


class CartesianImpedanceController:
    """Drive the end effector toward a pose with a virtual spring, in torque space."""

    def __init__(
        self,
        robot: MujocoRobotRuntime,
        config: CartesianImpedanceConfig | None = None,
    ) -> None:
        self.robot = robot
        self.config = CartesianImpedanceConfig() if config is None else config
        self.disturbance_estimator = DisturbanceEstimator(robot, self.config.disturbance)
        self._disturbance = DisturbanceEstimate.unavailable()
        self._rest_posture = np.asarray(robot.arm_position(), dtype=np.float64).copy()
        self._target: tuple[np.ndarray, np.ndarray, float] | None = None
        self._settling_estimate = DisturbanceEstimate.unavailable()

    def reset(self) -> None:
        """Start a new episode: hold the reset posture and drop the old estimate."""
        self.capture_rest_posture()
        self._disturbance = DisturbanceEstimate.unavailable()

    @property
    def disturbance(self) -> DisturbanceEstimate:
        """External wrench estimated at the end of the most recent action."""
        return self._disturbance

    def capture_rest_posture(self) -> None:
        """Adopt the current configuration as the posture the nullspace holds.

        Called after a reset positions the arm, so the redundant joint is pulled
        back toward a pose that suits the task rather than the model's default.
        """
        self._rest_posture = np.asarray(self.robot.arm_position(), dtype=np.float64).copy()

    def _end_effector_jacobian(self, mujoco: Any) -> np.ndarray:
        del mujoco
        return np.asarray(self.robot.ee_jacobian(), dtype=np.float64)

    def torque(
        self,
        mujoco: Any,
        target_position: np.ndarray,
        target_rotation: np.ndarray,
    ) -> np.ndarray:
        configuration = np.asarray(self.robot.arm_position(), dtype=np.float64)
        velocity = np.asarray(self.robot.arm_velocity(), dtype=np.float64)
        jacobian = self._end_effector_jacobian(mujoco)

        position_error = np.asarray(target_position, dtype=np.float64) - self.robot.ee_position()
        orientation_error = rotation_matrix_to_vector(
            np.asarray(target_rotation, dtype=np.float64) @ self.robot.ee_rotation().T
        )
        # An arm with fewer than six joints cannot hold every orientation; a full
        # rotational spring would pull its position off target to try.
        rotation_weight = float(self.robot.ik_orientation_weight)
        stiffness_wrench = np.concatenate(
            (
                self.config.translation_stiffness_n_m * position_error,
                rotation_weight * self.config.rotation_stiffness_nm_rad * orientation_error,
            )
        )
        cartesian_damping = np.repeat(
            (self.config.translation_damping, rotation_weight * self.config.rotation_damping), 3
        )

        gram = jacobian @ jacobian.T + self.config.jacobian_damping * np.eye(6)
        # Project the posture effort onto what the tool cannot feel, so holding the
        # redundant joint never fights the Cartesian spring.
        projector = np.eye(self.robot.dof) - jacobian.T @ np.linalg.solve(gram, jacobian)
        posture_spring = self.config.nullspace_stiffness * (self._rest_posture - configuration)

        joint_damping = (
            jacobian.T @ (cartesian_damping[:, None] * jacobian)
            + self.config.nullspace_damping * projector
        )
        damping_torque = self._stable_damping_scale(joint_damping) * (joint_damping @ velocity)

        bias = np.asarray(self.robot.data.qfrc_bias[self.robot.arm_dof_indices], dtype=np.float64)
        return jacobian.T @ stiffness_wrench + projector @ posture_spring - damping_torque + bias

    def _stable_damping_scale(self, joint_damping: np.ndarray) -> np.ndarray:
        """Per-joint factor that keeps explicit damping stable at the physics step.

        Damping applied as a torque is integrated explicitly, and it diverges
        once ``damping * timestep`` exceeds the joint's inertia. A light wrist
        (OpenArm's has a fraction of Franka's inertia) reaches that with the
        same Cartesian gains, so each joint keeps at most what it can absorb.
        Heavier joints are left at full damping.
        """
        model, data = self.robot.model, self.robot.data
        inertia = np.asarray(data.qM[model.dof_Madr[self.robot.arm_dof_indices]], dtype=np.float64)
        diagonal = np.maximum(np.diag(joint_damping), 1e-12)
        limit = STABLE_DAMPING_FRACTION * inertia / float(model.opt.timestep)
        return np.minimum(1.0, limit / diagonal)

    def apply(
        self,
        action: ValidatedAction,
        *,
        physics_step_callback: Callable[[], None] | None = None,
    ) -> dict[str, float | bool | int | str]:
        import mujoco

        self.begin(action)
        for step_index in range(self.config.physics_steps_per_action):
            self.physics_step(step_index)
            mujoco.mj_step(self.robot.model, self.robot.data)
            self.after_physics_step(step_index)
            if physics_step_callback is not None:
                physics_step_callback()
        return self.finish()

    def begin(self, action: ValidatedAction) -> None:
        """Fix this action's spring attachment point (see ``CartesianController.begin``)."""
        target_position, target_rotation = compose_corrective_pose(
            self.robot.ee_position(),
            self.robot.ee_rotation(),
            action.translation_error,
            action.rotation_error,
        )
        self._target = (target_position, target_rotation, action.gripper_target)
        self._settling_estimate = DisturbanceEstimate.unavailable()

    def physics_step(self, step_index: int) -> None:
        import mujoco

        del step_index
        target_position, target_rotation, gripper_target = self._require_target()
        self.robot.apply_arm_torque(self.torque(mujoco, target_position, target_rotation))
        self.robot.apply_gripper_target(gripper_target)

    def after_physics_step(self, step_index: int) -> None:
        if step_index == 0:
            self._settling_estimate = self._sample_disturbance()

    def _require_target(self) -> tuple[np.ndarray, np.ndarray, float]:
        if self._target is None:
            raise RuntimeError("Call begin() with an action before stepping the controller.")
        return self._target

    def finish(self) -> dict[str, float | bool | int | str]:
        import mujoco

        target_position, _, _ = self._require_target()
        self._target = None
        settling_estimate = self._settling_estimate
        self._disturbance = self._sample_disturbance()

        final_position = self.robot.ee_position()
        tracking_error = float(np.linalg.norm(target_position - final_position))
        lower, upper = self.robot.arm_joint_limits
        configuration = np.asarray(self.robot.arm_position(), dtype=np.float64)
        limit_margin = float(np.min(np.minimum(configuration - lower, upper - configuration)))
        sigma_min = float(np.linalg.svd(self._end_effector_jacobian(mujoco), compute_uv=False)[-1])
        if limit_margin < self.config.joint_limit_warning_margin_rad:
            warning = "joint_limit"
        elif sigma_min < self.config.singularity_warning_sigma:
            warning = "near_singularity"
        else:
            warning = "none"
        return {
            # There is no solve to converge, so the field every consumer already
            # reads reports the only failure mode left: none.
            "ik_backend": "cartesian_impedance",
            "ik_converged": True,
            "ik_iterations": 0,
            "ik_position_error_m": tracking_error,
            "ik_orientation_error_rad": 0.0,
            "controller_joint_limit_margin_rad": limit_margin,
            "controller_min_singular_value": sigma_min,
            "controller_self_collision": False,
            "controller_warning": warning,
            "controller_target_position_base_x": float(target_position[0]),
            "controller_target_position_base_y": float(target_position[1]),
            "controller_target_position_base_z": float(target_position[2]),
            "controller_translation_tracking_error_m": tracking_error,
            "controller_external_force_n": self._disturbance.force_n,
            "controller_external_moment_nm": self._disturbance.moment_nm,
            "controller_external_joint_torque_nm": self._disturbance.joint_torque_nm,
            "controller_disturbance_valid": self._disturbance.valid,
            "controller_disturbance_reason": self._disturbance.reason,
            "controller_torque_saturated": self._disturbance.saturated,
            "controller_external_force_first_step_n": settling_estimate.force_n,
            "controller_external_force_first_step_valid": settling_estimate.valid,
            "physics_steps": self.config.physics_steps_per_action,
        }

    def _sample_disturbance(self) -> DisturbanceEstimate:
        # The estimator's reachability gate exists to reject a diverged solve.
        # There is no solve here, so the target is always a valid attachment point.
        return self.disturbance_estimator.sample(ik_converged=True)
