"""Gravity-compensated joint-space PD controller."""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from telephone.robots.base import RobotRuntime


@dataclass(frozen=True)
class JointPDConfig:
    kp: np.ndarray = field(
        default_factory=lambda: np.array([280.0, 280.0, 260.0, 240.0, 110.0, 95.0, 80.0], dtype=np.float64)
    )
    kd: np.ndarray = field(
        default_factory=lambda: np.array([52.0, 52.0, 48.0, 44.0, 18.0, 16.0, 14.0], dtype=np.float64)
    )


class JointPDController:
    def __init__(self, robot: RobotRuntime, config: JointPDConfig | None = None) -> None:
        self.robot = robot
        self.config = JointPDConfig() if config is None else config
        if self.config.kp.shape != (7,) or self.config.kd.shape != (7,):
            raise ValueError("Franka joint gains must have shape (7,).")

    def torque(self, target_position: np.ndarray) -> np.ndarray:
        target = np.asarray(target_position, dtype=np.float64)
        if target.shape != (7,):
            raise ValueError(f"Joint target must have shape (7,), got {target.shape}.")
        position = self.robot.arm_position()
        velocity = self.robot.arm_velocity()
        bias = self.robot.data.qfrc_bias[self.robot.arm_dof_indices]
        return self.config.kp * (target - position) - self.config.kd * velocity + bias

    def apply(self, target_position: np.ndarray) -> None:
        self.robot.apply_arm_torque(self.torque(target_position))
