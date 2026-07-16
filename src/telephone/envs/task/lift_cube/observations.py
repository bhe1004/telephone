"""Observation catalog and builders for LiftCube-v0 + Franka-v0."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from telephone.envs.base.specs import ObservationOption
from telephone.robots.base import RobotRuntime

STATE_OPTION = ObservationOption(
    id="state",
    dataset_key="observation.state",
    shape=(22,),
    dtype=np.dtype(np.float32),
    description="Franka joints, end-effector pose in base frame, and gripper state.",
    required=True,
    default=True,
)

FRONT_OPTION = ObservationOption(
    id="front",
    dataset_key="observation.images.front",
    shape=(256, 256, 3),
    dtype=np.dtype(np.uint8),
    description="LiftCube front camera RGB image in HWC layout.",
    default=True,
)

SIDE_OPTION = ObservationOption(
    id="side",
    dataset_key="observation.images.side",
    shape=(256, 256, 3),
    dtype=np.dtype(np.uint8),
    description="LiftCube side camera RGB image in HWC layout.",
)

TOP_OPTION = ObservationOption(
    id="top",
    dataset_key="observation.images.top",
    shape=(256, 256, 3),
    dtype=np.dtype(np.uint8),
    description="LiftCube top camera RGB image in HWC layout.",
)

CAMERA_OPTIONS = (FRONT_OPTION, SIDE_OPTION, TOP_OPTION)
CAMERA_OPTION_BY_ID = {option.id: option for option in CAMERA_OPTIONS}
LIFT_CUBE_OBSERVATIONS = (STATE_OPTION, *CAMERA_OPTIONS)


@dataclass(frozen=True)
class StateField:
    name: str
    start: int
    stop: int
    unit: str
    frame: str | None = None


STATE_SCHEMA = (
    StateField("arm_joint_position", 0, 7, "rad"),
    StateField("arm_joint_velocity", 7, 14, "rad/s"),
    StateField("ee_position", 14, 17, "m", "robot_base"),
    StateField("ee_quaternion_xyzw", 17, 21, "unit_quaternion", "robot_base"),
    StateField("gripper_state", 21, 22, "normalized"),
)


def build_robot_state(robot: RobotRuntime) -> np.ndarray:
    state = np.concatenate(
        (
            robot.arm_position(),
            robot.arm_velocity(),
            robot.ee_position(),
            robot.ee_quaternion_xyzw(),
            [robot.gripper_state()],
        )
    ).astype(np.float32, copy=False)
    if state.shape != (22,):
        raise RuntimeError(f"Franka state must have shape (22,), got {state.shape}.")
    return state
