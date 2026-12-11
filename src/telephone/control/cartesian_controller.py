"""Corrective Cartesian action to simulated Franka joint control."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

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
from telephone.robots.base import RobotRuntime


@dataclass(frozen=True)
class CartesianControllerConfig:
    physics_steps_per_action: int = 20
    disturbance: DisturbanceEstimatorConfig = field(default_factory=DisturbanceEstimatorConfig)


class CartesianController:
    def __init__(
        self,
        robot: RobotRuntime,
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

        start_position = self.robot.ee_position()
        start_rotation = self.robot.ee_rotation()
        target_position, target_rotation = compose_corrective_pose(
            start_position,
            start_rotation,
            action.translation_error,
            action.rotation_error,
        )
        joint_target, ik_info = self.kinematics.solve_pose(
            self.robot.pinocchio_configuration(),
            target_position,
            target_rotation,
        )
        ik_converged = bool(ik_info["ik_converged"])
        if ik_converged:
            self._last_joint_target = joint_target.copy()
        elif self._last_joint_target is not None:
            # A diverged solve is not a pose the arm should be driven to. Feeding
            # it to the joint controller pushes the arm somewhere arbitrary, and
            # the next solve then starts from that worse seed, so a single bad
            # step can collapse a long trajectory. Holding the last reachable
            # target instead lets the arm stall in place and recover.
            joint_target = self._last_joint_target
        settling_estimate = DisturbanceEstimate.unavailable()
        for step_index in range(self.config.physics_steps_per_action):
            self.joint_controller.apply(joint_target)
            self.robot.apply_gripper_target(action.gripper_target)
            mujoco.mj_step(self.robot.model, self.robot.data)
            if step_index == 0:
                # Held against the settled sample below this shows whether the
                # impedance transient has decayed within one control step.
                settling_estimate = self.disturbance_estimator.sample(ik_converged=ik_converged)
            if physics_step_callback is not None:
                physics_step_callback()
        self._disturbance = self.disturbance_estimator.sample(ik_converged=ik_converged)

        final_position = self.robot.ee_position()
        tracking_error = float(np.linalg.norm(target_position - final_position))
        return {
            **ik_info,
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
