"""Corrective Cartesian action to simulated Franka joint control."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from telephone.control.joint_pd import JointPDController
from telephone.control.kinematics import MujocoKinematics
from telephone.control.pose_utils import compose_corrective_pose
from telephone.envs.base.validation import ValidatedAction
from telephone.robots.base import RobotRuntime


@dataclass(frozen=True)
class CartesianControllerConfig:
    physics_steps_per_action: int = 20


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
        for _ in range(self.config.physics_steps_per_action):
            self.joint_controller.apply(joint_target)
            self.robot.apply_gripper_target(action.gripper_target)
            mujoco.mj_step(self.robot.model, self.robot.data)
            if physics_step_callback is not None:
                physics_step_callback()

        final_position = self.robot.ee_position()
        tracking_error = float(np.linalg.norm(target_position - final_position))
        return {
            **ik_info,
            "controller_target_position_base_x": float(target_position[0]),
            "controller_target_position_base_y": float(target_position[1]),
            "controller_target_position_base_z": float(target_position[2]),
            "controller_translation_tracking_error_m": tracking_error,
            "physics_steps": self.config.physics_steps_per_action,
        }
