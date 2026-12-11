"""TheRobotStudio SO-101, the LeRobot reference arm, from MuJoCo Menagerie.

Five joints cannot hold every tool orientation, so the IK weights orientation
below position and the operator's wrist yaw about the vertical is carried by
the shoulder pan. The arm's STS3215 servos become torque motors at the servo's
stall torque; the gripper keeps its position servo.
"""

from __future__ import annotations

from typing import Any

from telephone.robots.base import RobotDescription
from telephone.robots.models import (
    GRASP_OPTIONS,
    RobotModel,
    add_tool_body,
    load_packaged_spec,
    motorize,
    strip_scene_elements,
)
from telephone.robots.mujoco_arm import ArmSpec, GripperSpec, MujocoArmRuntime
from telephone.robots.registry import RobotRegistration, RobotRegistry

SO101_JOINTS = ("shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll")
#: STS3215 stall torque at 7.4 V, as Menagerie's servo model uses.
SO101_TORQUE_LIMIT_NM = 2.94

SO101_DESCRIPTION = RobotDescription(
    id="SO101-v0",
    version=0,
    display_name="SO-101",
    capabilities=frozenset({"cartesian_pose_control", "parallel_gripper", "fingertip_contacts"}),
    arm_joint_names=SO101_JOINTS,
    finger_joint_names=("gripper",),
    end_effector_body="so101_tcp",
    base_frame="base",
)

#: Jaw tips 0.10 m above the table, tilted 70 degrees down, over the LiftCube spawn area.
SO101_HOME_Q = (0.0, -0.8464, 0.6352, 1.4330, 0.0)

SO101_ARM = ArmSpec(
    joints=SO101_JOINTS,
    actuators=SO101_JOINTS,
    end_effector_body="so101_tcp",
    robot_root_bodies=("base",),
    hand_body="gripper",
    # The fixed jaw is part of the wrist-roll body; the moving jaw hangs off it.
    left_finger_bodies=("gripper",),
    right_finger_bodies=("moving_jaw_so101_v1",),
    home_q=SO101_HOME_Q,
    torque_limits=(SO101_TORQUE_LIMIT_NM,) * len(SO101_JOINTS),
    gripper=GripperSpec(
        actuator="gripper",
        joints=("gripper",),
        open_position=0.8,
        closed_position=-0.17,
        mode="position",
        open_ctrl=0.8,
        closed_ctrl=-0.17,
    ),
    ik_orientation_weight=0.3,
)


class SO101Runtime(MujocoArmRuntime):
    description = SO101_DESCRIPTION

    def __init__(self, *, model: Any, data: Any) -> None:
        super().__init__(description=SO101_DESCRIPTION, spec=SO101_ARM, model=model, data=data)


def build_so101_model() -> RobotModel:
    spec = load_packaged_spec("telephone.robots.assets.so101", "so101.xml")
    strip_scene_elements(spec)
    motorize(spec, {name: SO101_TORQUE_LIMIT_NM for name in SO101_JOINTS})
    add_tool_body(spec, site="gripperframe", name="so101_tcp")
    return RobotModel(spec=spec, scene_options=GRASP_OPTIONS)


def register_so101(registry: RobotRegistry) -> None:
    registry.register(
        RobotRegistration(
            description=SO101_DESCRIPTION,
            factory=lambda *, model, data: SO101Runtime(model=model, data=data),
            model=build_so101_model,
        )
    )
