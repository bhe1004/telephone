"""Observation catalog and builders for LiftCube-v0.

The state vector depends on the robot: for each arm, in the robot's arm order,
joint positions, joint velocities, tool position, tool quaternion and gripper
state. A seven-joint arm therefore has a 22-value state, a six-joint arm 20 and
a five-joint arm 18; a bimanual robot concatenates its arms.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from telephone.envs.base.specs import ObservationOption
from telephone.robots.base import SINGLE_ARM, RobotDescription, RobotRuntime, robot_arms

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


@dataclass(frozen=True)
class StateField:
    name: str
    start: int
    stop: int
    unit: str
    frame: str | None = None


def joints_per_arm(description: RobotDescription) -> int:
    count, remainder = divmod(len(description.arm_joint_names), len(description.arms))
    if remainder or count == 0:
        raise ValueError(f"{description.id} lists joints that do not split evenly across its arms.")
    return count


def state_schema(arms: tuple[str, ...], dof: int) -> tuple[StateField, ...]:
    fields: list[StateField] = []
    start = 0
    for arm in arms:
        prefix = "" if arm == SINGLE_ARM else f"{arm}."
        for name, size, unit, frame in (
            ("arm_joint_position", dof, "rad", None),
            ("arm_joint_velocity", dof, "rad/s", None),
            ("ee_position", 3, "m", "robot_base"),
            ("ee_quaternion_xyzw", 4, "unit_quaternion", "robot_base"),
            ("gripper_state", 1, "normalized", None),
        ):
            fields.append(StateField(prefix + name, start, start + size, unit, frame))
            start += size
    return tuple(fields)


def state_option(description: RobotDescription) -> ObservationOption:
    dof = joints_per_arm(description)
    size = len(description.arms) * (2 * dof + 8)
    arms = " and ".join(description.arms) if description.bimanual else "arm"
    return ObservationOption(
        id="state",
        dataset_key="observation.state",
        shape=(size,),
        dtype=np.dtype(np.float32),
        description=(
            f"{description.display_name} {arms} joints, end-effector pose in base frame, "
            "and gripper state."
        ),
        required=True,
        default=True,
    )


def lift_cube_observations(description: RobotDescription) -> tuple[ObservationOption, ...]:
    return (state_option(description), *CAMERA_OPTIONS)


def build_robot_state(robot: RobotRuntime) -> np.ndarray:
    parts = []
    for arm in robot_arms(robot).values():
        parts.extend(
            (
                arm.arm_position(),
                arm.arm_velocity(),
                arm.ee_position(),
                arm.ee_quaternion_xyzw(),
                [arm.gripper_state()],
            )
        )
    return np.concatenate(parts).astype(np.float32, copy=False)
