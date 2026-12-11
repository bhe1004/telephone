"""Corrective Cartesian action to simulated arm joint control."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from telephone.control.disturbance import (
    DisturbanceEstimate,
    DisturbanceEstimator,
    DisturbanceEstimatorConfig,
)
from telephone.control.joint_pd import JointPDController
from telephone.control.kinematics import MujocoKinematics
from telephone.control.pose_utils import compose_corrective_pose
from telephone.envs.base.validation import ValidatedAction
from telephone.robots.base import MujocoRobotRuntime


@dataclass(frozen=True)
class CartesianControllerConfig:
    physics_steps_per_action: int = 20
    disturbance: DisturbanceEstimatorConfig = field(default_factory=DisturbanceEstimatorConfig)
    # Ramp the joint target across the physics steps of one action instead of
    # stepping it once per action, so the PD loop sees a continuous setpoint.
    interpolate_joint_targets: bool = True
    # Fraction of the ramp velocity fed forward to the joint PD loop. 1.0 tracks
    # the ramp without lag; 0.0 lets the damping low-pass the setpoint.
    joint_velocity_feedforward: float = 0.8
    # Time constant of the low-pass on the fed-forward velocity. The ramp velocity
    # changes at every action boundary; filtering it keeps the damping term from
    # seeing that change as a step.
    feedforward_time_constant_s: float = 0.015
    # A joint closer than this to either end of its range is reported as limited.
    joint_limit_warning_margin_rad: float = 0.05
    # Smallest singular value of the 6 x dof end-effector Jacobian below which the
    # arm is reported as near a singular configuration.
    singularity_warning_sigma: float = 0.02
    # Hold the previous target instead of commanding a pose where the arm would
    # touch itself.
    reject_self_collision: bool = True


@dataclass
class _ActionPlan:
    gripper_target: float
    target_position: np.ndarray
    joint_target: np.ndarray
    start_target: np.ndarray
    ramp_velocity: np.ndarray
    feedforward_alpha: float
    ik_info: dict[str, float | bool | int | str]
    reachable: bool
    self_colliding: bool


class CartesianController:
    def __init__(
        self,
        robot: MujocoRobotRuntime,
        config: CartesianControllerConfig | None = None,
    ) -> None:
        self.robot = robot
        self.config = CartesianControllerConfig() if config is None else config
        if self.config.physics_steps_per_action <= 0:
            raise ValueError("physics_steps_per_action must be positive.")
        self.kinematics = MujocoKinematics(robot)
        self.joint_controller = JointPDController(robot)
        self.disturbance_estimator = DisturbanceEstimator(robot, self.config.disturbance)
        self._disturbance = DisturbanceEstimate.unavailable()
        self._last_joint_target: np.ndarray | None = None
        self._commanded_joint_target: np.ndarray | None = None
        self._feedforward_velocity = np.zeros(robot.dof, dtype=np.float64)
        self._plan: _ActionPlan | None = None
        self._settling_estimate = DisturbanceEstimate.unavailable()

    def reset(self) -> None:
        """Forget targets carried over from the previous episode."""
        self._last_joint_target = None
        self._commanded_joint_target = None
        self._feedforward_velocity = np.zeros(self.robot.dof, dtype=np.float64)
        self._disturbance = DisturbanceEstimate.unavailable()
        self._plan = None

    @property
    def disturbance(self) -> DisturbanceEstimate:
        """External wrench estimated at the end of the most recent action."""
        return self._disturbance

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
        """Solve this action's joint target; the physics steps then track it.

        ``apply`` runs the whole action. An environment that drives several
        arms through one physics step calls ``begin`` on each arm, then for
        every step ``physics_step`` on each arm, one ``mj_step`` and
        ``after_physics_step`` on each arm, and finally ``finish``.
        """
        start_position = self.robot.ee_position()
        start_rotation = self.robot.ee_rotation()
        target_position, target_rotation = compose_corrective_pose(
            start_position,
            start_rotation,
            action.translation_error,
            action.rotation_error,
        )
        # Seed from the previously commanded joint target when there is one. The
        # arm is redundant, so solves seeded from wherever it happens to be can
        # land on different elbow positions for the same tool pose; seeding from
        # the last command keeps consecutive targets on one continuous branch.
        seed = self.robot.arm_position()
        if self._commanded_joint_target is not None:
            seed = self._commanded_joint_target.copy()
        joint_target, ik_info = self.kinematics.solve_pose(seed, target_position, target_rotation)
        ik_converged = bool(ik_info["ik_converged"])
        self_colliding = (
            ik_converged
            and self.config.reject_self_collision
            and self.kinematics.self_collision(joint_target)
        )
        if ik_converged and not self_colliding:
            self._last_joint_target = joint_target.copy()
        elif self._last_joint_target is not None:
            # A diverged solve is not a pose the arm should be driven to. Feeding
            # it to the joint controller pushes the arm somewhere arbitrary, and
            # the next solve then starts from that worse seed, so a single bad
            # step can collapse a long trajectory. Holding the last reachable
            # target instead lets the arm stall in place and recover. A solve that
            # would fold the arm into itself is held back the same way.
            joint_target = self._last_joint_target
        steps = self.config.physics_steps_per_action
        timestep_s = float(self.robot.model.opt.timestep)
        start_target = (
            self.robot.arm_position().copy()
            if self._commanded_joint_target is None
            else self._commanded_joint_target
        )
        self._plan = _ActionPlan(
            gripper_target=action.gripper_target,
            target_position=target_position,
            joint_target=np.asarray(joint_target, dtype=np.float64),
            start_target=start_target,
            ramp_velocity=(joint_target - start_target) / (steps * timestep_s),
            feedforward_alpha=min(1.0, timestep_s / self.config.feedforward_time_constant_s),
            ik_info=ik_info,
            reachable=ik_converged and not self_colliding,
            self_colliding=self_colliding,
        )
        self._settling_estimate = DisturbanceEstimate.unavailable()

    def physics_step(self, step_index: int) -> None:
        """Write this physics step's arm torques and gripper command."""
        plan = self._require_plan()
        if self.config.interpolate_joint_targets:
            fraction = (step_index + 1) / self.config.physics_steps_per_action
            self._feedforward_velocity += plan.feedforward_alpha * (
                self.config.joint_velocity_feedforward * plan.ramp_velocity
                - self._feedforward_velocity
            )
            self.joint_controller.apply(
                plan.start_target + fraction * (plan.joint_target - plan.start_target),
                self._feedforward_velocity,
            )
        else:
            self.joint_controller.apply(plan.joint_target)
        self.robot.apply_gripper_target(plan.gripper_target)

    def after_physics_step(self, step_index: int) -> None:
        if step_index == 0:
            # Held against the settled sample below this shows whether the
            # impedance transient has decayed within one control step.
            self._settling_estimate = self.disturbance_estimator.sample(
                ik_converged=self._require_plan().reachable
            )

    def finish(self) -> dict[str, float | bool | int | str]:
        import mujoco

        plan = self._require_plan()
        self._plan = None
        joint_target = plan.joint_target
        target_position = plan.target_position
        self._commanded_joint_target = joint_target.copy()
        self._disturbance = self.disturbance_estimator.sample(ik_converged=plan.reachable)
        settling_estimate = self._settling_estimate

        final_position = self.robot.ee_position()
        tracking_error = float(np.linalg.norm(target_position - final_position))
        limit_margin = self._joint_limit_margin(joint_target)
        sigma_min = self._min_singular_value(mujoco)
        ik_converged = bool(plan.ik_info["ik_converged"])
        return {
            **plan.ik_info,
            "controller_joint_limit_margin_rad": limit_margin,
            "controller_min_singular_value": sigma_min,
            "controller_self_collision": plan.self_colliding,
            "controller_warning": self._warning(
                ik_converged, plan.self_colliding, limit_margin, sigma_min
            ),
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

    def _require_plan(self) -> _ActionPlan:
        if self._plan is None:
            raise RuntimeError("Call begin() with an action before stepping the controller.")
        return self._plan

    def _joint_limit_margin(self, joint_target: np.ndarray) -> float:
        lower, upper = self.robot.arm_joint_limits
        target = np.asarray(joint_target, dtype=np.float64)
        return float(np.min(np.minimum(target - lower, upper - target)))

    def _min_singular_value(self, mujoco: Any) -> float:
        del mujoco
        return float(np.linalg.svd(self.robot.ee_jacobian(), compute_uv=False)[-1])

    def _warning(
        self,
        ik_converged: bool,
        self_colliding: bool,
        limit_margin: float,
        sigma_min: float,
    ) -> str:
        """Name the kinematic reason the arm may not follow, or ``none``."""
        if not ik_converged:
            return "target_unreachable"
        if self_colliding:
            return "self_collision"
        if limit_margin < self.config.joint_limit_warning_margin_rad:
            return "joint_limit"
        if sigma_min < self.config.singularity_warning_sigma:
            return "near_singularity"
        return "none"
