"""Gravity-compensated joint-space PD controller."""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from telephone.robots.base import MujocoRobotRuntime


@dataclass(frozen=True)
class JointPDConfig:
    kp: np.ndarray = field(
        default_factory=lambda: np.array([280.0, 280.0, 260.0, 240.0, 110.0, 95.0, 80.0], dtype=np.float64)
    )
    kd: np.ndarray = field(
        default_factory=lambda: np.array([52.0, 52.0, 48.0, 44.0, 18.0, 16.0, 14.0], dtype=np.float64)
    )


class JointPDController:
    def __init__(self, robot: MujocoRobotRuntime, config: JointPDConfig | None = None) -> None:
        self.robot = robot
        self.config = JointPDConfig() if config is None else config
        if self.config.kp.shape != (7,) or self.config.kd.shape != (7,):
            raise ValueError("Franka joint gains must have shape (7,).")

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
        target = np.asarray(target_position, dtype=np.float64)
        if target.shape != (7,):
            raise ValueError(f"Joint target must have shape (7,), got {target.shape}.")
        if target_velocity is None:
            desired_velocity = np.zeros(7, dtype=np.float64)
        else:
            desired_velocity = np.asarray(target_velocity, dtype=np.float64)
            if desired_velocity.shape != (7,):
                raise ValueError(
                    f"Joint target velocity must have shape (7,), got {desired_velocity.shape}."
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
