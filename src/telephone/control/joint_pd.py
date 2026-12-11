"""Gravity-compensated joint-space PD controller."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from telephone.robots.base import MujocoRobotRuntime


@dataclass(frozen=True)
class JointPDConfig:
    kp: np.ndarray
    kd: np.ndarray

    @classmethod
    def for_robot(cls, robot: MujocoRobotRuntime) -> JointPDConfig:
        return cls(
            kp=np.asarray(robot.joint_kp, dtype=np.float64).copy(),
            kd=np.asarray(robot.joint_kd, dtype=np.float64).copy(),
        )


class JointPDController:
    def __init__(self, robot: MujocoRobotRuntime, config: JointPDConfig | None = None) -> None:
        self.robot = robot
        self.config = JointPDConfig.for_robot(robot) if config is None else config
        dof = robot.dof
        if self.config.kp.shape != (dof,) or self.config.kd.shape != (dof,):
            raise ValueError(f"Joint gains must have shape ({dof},).")

    def torque(
        self,
        target_position: np.ndarray,
        target_velocity: np.ndarray | None = None,
    ) -> np.ndarray:
        """PD torque toward a joint target, with an optional target velocity.

        Damping acts on the velocity error rather than on the velocity alone, so a
        target that is moving along an interpolated path is tracked without the
        damping term braking against the intended motion.
        """
        dof = self.robot.dof
        target = np.asarray(target_position, dtype=np.float64)
        if target.shape != (dof,):
            raise ValueError(f"Joint target must have shape ({dof},), got {target.shape}.")
        if target_velocity is None:
            desired_velocity = np.zeros(dof, dtype=np.float64)
        else:
            desired_velocity = np.asarray(target_velocity, dtype=np.float64)
            if desired_velocity.shape != (dof,):
                raise ValueError(
                    f"Joint target velocity must have shape ({dof},), got {desired_velocity.shape}."
                )
        position = self.robot.arm_position()
        velocity = self.robot.arm_velocity()
        bias = self.robot.data.qfrc_bias[self.robot.arm_dof_indices]
        return (
            self.config.kp * (target - position)
            + self.config.kd * (desired_velocity - velocity)
            + bias
        )

    def apply(
        self,
        target_position: np.ndarray,
        target_velocity: np.ndarray | None = None,
    ) -> None:
        self.robot.apply_arm_torque(self.torque(target_position, target_velocity))
