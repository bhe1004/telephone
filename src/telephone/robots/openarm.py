"""Enactic OpenArm v2 on its pedestal: two 7-DoF arms, one phone each.

The model is the upstream ``openarm_mujoco`` pedestal assembly with direct
joint torque (its ``effort`` actuator set). The two arms are independent
:class:`MujocoArmRuntime` instances inside one :class:`MultiArmRobot`, so the
action and state are a ``left`` block followed by a ``right`` block.

The fingers keep their position servos. The right gripper is the mirror image
of the left one: its finger joint opens towards negative angles.
"""

from __future__ import annotations

from typing import Any

from telephone.robots.base import MultiArmRobot, RobotDescription
from telephone.robots.models import (
    GRASP_OPTIONS,
    RobotModel,
    add_tool_body,
    load_packaged_spec,
    strip_scene_elements,
)
from telephone.robots.mujoco_arm import ArmSpec, GripperSpec, MujocoArmRuntime
from telephone.robots.registry import RobotRegistration, RobotRegistry

OPENARM_ARMS = ("left", "right")
#: Peak joint torques of the effort model, joint1 to joint7.
OPENARM_TORQUE_LIMITS = (40.0, 40.0, 27.0, 27.0, 7.0, 7.0, 7.0)
#: Finger joint angle with the jaws about 10 cm apart; 0 closes them.
OPENARM_FINGER_OPEN = 0.6
#: Commanded past closed, so the position servo squeezes a held object.
OPENARM_FINGER_SQUEEZE = 0.4
#: The finger pads' centre in the wrist control point's frame.
OPENARM_PINCH_OFFSET = (0.0, 0.0, -0.15)


def _joints(side: str) -> tuple[str, ...]:
    return tuple(f"openarm_{side}_joint{index}" for index in range(1, 8))


def _tool_body(side: str) -> str:
    return f"openarm_{side}_tcp"


#: Finger pads 0.12 m above the table, the hands tilted 35 degrees down,
#: each arm over its own side of the LiftCube spawn area (y = +-0.12 m).
OPENARM_HOME_Q = {
    "left": (-0.0129, 0.0727, 0.0685, 1.4526, 0.0217, -0.5084, 0.0875),
    "right": (0.0129, -0.0727, -0.0685, 1.4526, -0.0217, 0.5084, -0.0875),
}

OPENARM_DESCRIPTION = RobotDescription(
    id="OpenArm-v0",
    version=0,
    display_name="OpenArm (bimanual)",
    capabilities=frozenset(
        {"cartesian_pose_control", "parallel_gripper", "fingertip_contacts", "bimanual"}
    ),
    arm_joint_names=_joints("left") + _joints("right"),
    finger_joint_names=("openarm_left_finger_joint1", "openarm_right_finger_joint1"),
    end_effector_body=_tool_body("left"),
    base_frame="world",
    arms=OPENARM_ARMS,
)


def _arm_spec(side: str) -> ArmSpec:
    sign = 1.0 if side == "left" else -1.0
    return ArmSpec(
        joints=_joints(side),
        actuators=tuple(f"{side}_joint{index}_ctrl" for index in range(1, 8)),
        end_effector_body=_tool_body(side),
        robot_root_bodies=(f"openarm_{side}_base_link",),
        hand_body=f"openarm_{side}_ee_base_link",
        left_finger_bodies=(f"openarm_{side}_ee_inner_finger",),
        right_finger_bodies=(f"openarm_{side}_ee_outer_finger",),
        home_q=OPENARM_HOME_Q[side],
        torque_limits=OPENARM_TORQUE_LIMITS,
        # The light wrist's joint friction would otherwise leave millimetres of sag.
        joint_bandwidth_hz=6.0,
        gripper=GripperSpec(
            actuator=f"{side}_finger1_ctrl",
            # Both jaws: joint2 follows joint1 through an equality constraint, so a
            # reset that opened only joint1 would start the jaws half closed.
            joints=(f"openarm_{side}_finger_joint1", f"openarm_{side}_finger_joint2"),
            open_position=sign * OPENARM_FINGER_OPEN,
            closed_position=0.0,
            mode="position",
            open_ctrl=sign * OPENARM_FINGER_OPEN,
            closed_ctrl=-sign * OPENARM_FINGER_SQUEEZE,
        ),
    )


OPENARM_ARM_SPECS = {side: _arm_spec(side) for side in OPENARM_ARMS}


class OpenArmRuntime(MultiArmRobot):
    def __init__(self, *, model: Any, data: Any) -> None:
        arms = {
            side: MujocoArmRuntime(
                description=OPENARM_DESCRIPTION,
                spec=OPENARM_ARM_SPECS[side],
                model=model,
                data=data,
            )
            for side in OPENARM_ARMS
        }
        super().__init__(description=OPENARM_DESCRIPTION, arms=arms, model=model, data=data)


def build_openarm_model() -> RobotModel:
    spec = load_packaged_spec("telephone.robots.assets.openarm", "pedestal/openarm_effort.xml")
    strip_scene_elements(spec)
    for side in OPENARM_ARMS:
        # The upstream control point is the wrist centre; the tool frame sits
        # between the finger pads, 0.15 m further along the hand.
        add_tool_body(
            spec,
            site=f"{side}_ee_control_point",
            name=_tool_body(side),
            offset=OPENARM_PINCH_OFFSET,
        )
    return RobotModel(spec=spec, scene_options={**GRASP_OPTIONS, "noslip_iterations": 3})


def register_openarm(registry: RobotRegistry) -> None:
    registry.register(
        RobotRegistration(
            description=OPENARM_DESCRIPTION,
            factory=lambda *, model, data: OpenArmRuntime(model=model, data=data),
            model=build_openarm_model,
        )
    )
