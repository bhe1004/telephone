"""Universal Robots UR5e with a Robotiq 2F-85 gripper.

Both models come from MuJoCo Menagerie. The gripper is attached at the arm's
tool flange under the ``robotiq_`` prefix (the two models share body names
such as ``base``), and the arm's position servos are replaced with torque
motors limited to the UR5e's rated joint torques.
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

UR5E_JOINTS = (
    "shoulder_pan_joint",
    "shoulder_lift_joint",
    "elbow_joint",
    "wrist_1_joint",
    "wrist_2_joint",
    "wrist_3_joint",
)
UR5E_ACTUATORS = ("shoulder_pan", "shoulder_lift", "elbow", "wrist_1", "wrist_2", "wrist_3")
UR5E_TORQUE_LIMITS = (150.0, 150.0, 150.0, 28.0, 28.0, 28.0)
GRIPPER_PREFIX = "robotiq_"

UR5E_DESCRIPTION = RobotDescription(
    id="UR5e-v0",
    version=0,
    display_name="UR5e + Robotiq 2F-85",
    capabilities=frozenset({"cartesian_pose_control", "parallel_gripper", "fingertip_contacts"}),
    arm_joint_names=UR5E_JOINTS,
    finger_joint_names=(f"{GRIPPER_PREFIX}right_driver_joint", f"{GRIPPER_PREFIX}left_driver_joint"),
    end_effector_body="ur5e_tcp",
    base_frame="base",
)

#: Tool 0.18 m above the table, pointing down, over the LiftCube spawn area.
UR5E_HOME_Q = (2.8757, -1.3382, 0.6157, -0.8483, -1.5708, -0.2659)

UR5E_ARM = ArmSpec(
    joints=UR5E_JOINTS,
    actuators=UR5E_ACTUATORS,
    end_effector_body="ur5e_tcp",
    robot_root_bodies=("base",),
    hand_body=f"{GRIPPER_PREFIX}base_mount",
    left_finger_bodies=(f"{GRIPPER_PREFIX}left_follower",),
    right_finger_bodies=(f"{GRIPPER_PREFIX}right_follower",),
    home_q=UR5E_HOME_Q,
    torque_limits=UR5E_TORQUE_LIMITS,
    gripper=GripperSpec(
        actuator=f"{GRIPPER_PREFIX}fingers_actuator",
        joints=UR5E_DESCRIPTION.finger_joint_names,
        open_position=0.0,
        closed_position=0.8,
        mode="position",
        open_ctrl=0.0,
        closed_ctrl=255.0,
    ),
)


class UR5eRuntime(MujocoArmRuntime):
    description = UR5E_DESCRIPTION

    def __init__(self, *, model: Any, data: Any) -> None:
        super().__init__(description=UR5E_DESCRIPTION, spec=UR5E_ARM, model=model, data=data)


def build_ur5e_model() -> RobotModel:
    arm = load_packaged_spec("telephone.robots.assets.ur5e", "ur5e.xml")
    gripper = load_packaged_spec("telephone.robots.assets.robotiq_2f85", "2f85.xml")
    strip_scene_elements(arm)
    strip_scene_elements(gripper)
    motorize(arm, dict(zip(UR5E_ACTUATORS, UR5E_TORQUE_LIMITS, strict=True)))
    for name in ("cone", "impratio", "integrator"):
        setattr(gripper.option, name, getattr(arm.option, name))
    arm.attach(gripper, site=arm.site("attachment_site"), prefix=GRIPPER_PREFIX)
    add_tool_body(arm, site=f"{GRIPPER_PREFIX}pinch", name="ur5e_tcp")
    return RobotModel(spec=arm, scene_options=GRASP_OPTIONS)


def register_ur5e(registry: RobotRegistry) -> None:
    registry.register(
        RobotRegistration(
            description=UR5E_DESCRIPTION,
            factory=lambda *, model, data: UR5eRuntime(model=model, data=data),
            model=build_ur5e_model,
        )
    )
