"""Franka Research 3 robot definition and MuJoCo runtime adapter."""

from __future__ import annotations

from typing import Any

import numpy as np

from telephone.robots.base import RobotDescription
from telephone.robots.models import RobotModel, load_packaged_spec, strip_scene_elements
from telephone.robots.mujoco_arm import ArmSpec, GripperSpec, MujocoArmRuntime
from telephone.robots.registry import RobotRegistration, RobotRegistry

FRANKA_DESCRIPTION = RobotDescription(
    id="Franka-v0",
    version=0,
    display_name="Franka Research 3",
    capabilities=frozenset(
        {
            "cartesian_pose_control",
            "parallel_gripper",
            "fingertip_contacts",
        }
    ),
    arm_joint_names=tuple(f"fr3_joint{index}" for index in range(1, 8)),
    finger_joint_names=("fr3_finger_joint1", "fr3_finger_joint2"),
    end_effector_body="fr3_fingertip_center",
    base_frame="fr3_link0",
)

FRANKA_HOME_Q = np.array([0.0, -0.785, 0.0, -2.356, 0.0, 1.571, 0.785], dtype=np.float64)
FRANKA_OPENING_MAX_M = 0.04

FRANKA_ARM = ArmSpec(
    joints=FRANKA_DESCRIPTION.arm_joint_names,
    actuators=FRANKA_DESCRIPTION.arm_joint_names,
    end_effector_body="fr3_fingertip_center",
    robot_root_bodies=("fr3_link0",),
    hand_body="fr3_hand",
    left_finger_bodies=("fr3_leftfinger",),
    right_finger_bodies=("fr3_rightfinger",),
    home_q=tuple(float(value) for value in FRANKA_HOME_Q),
    torque_limits=(87.0, 87.0, 87.0, 87.0, 12.0, 12.0, 12.0),
    gripper=GripperSpec(
        actuator="fr3_finger_joint1",
        joints=FRANKA_DESCRIPTION.finger_joint_names,
        open_position=FRANKA_OPENING_MAX_M,
        closed_position=0.0,
        mode="force_pd",
        kp=5000.0,
        kd=100.0,
    ),
    joint_kp=(280.0, 280.0, 260.0, 240.0, 110.0, 95.0, 80.0),
    joint_kd=(52.0, 52.0, 48.0, 44.0, 18.0, 16.0, 14.0),
)


class FrankaRuntime(MujocoArmRuntime):
    description = FRANKA_DESCRIPTION

    def __init__(self, *, model: Any, data: Any) -> None:
        super().__init__(description=FRANKA_DESCRIPTION, spec=FRANKA_ARM, model=model, data=data)


def create_franka_runtime(*, model: Any, data: Any) -> FrankaRuntime:
    return FrankaRuntime(model=model, data=data)


def build_franka_model() -> RobotModel:
    spec = load_packaged_spec("telephone.robots.assets.fr3", "fr3_include.xml", meshdir="assets")
    # The include file leaves the angle unit to its scene, which used radians.
    spec.compiler.degree = False
    strip_scene_elements(spec)
    return RobotModel(spec=spec)


def register_franka(registry: RobotRegistry) -> None:
    registry.register(
        RobotRegistration(
            description=FRANKA_DESCRIPTION,
            factory=create_franka_runtime,
            model=build_franka_model,
        )
    )
