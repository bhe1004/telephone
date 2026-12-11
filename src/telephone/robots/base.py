"""Task-independent robot metadata and runtime interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import numpy as np

#: Arm name a single-arm robot uses for its one arm.
SINGLE_ARM = "arm"


@dataclass(frozen=True)
class RobotDescription:
    """Immutable metadata safe to expose through the runtime catalog."""

    id: str
    version: int
    display_name: str
    capabilities: frozenset[str]
    arm_joint_names: tuple[str, ...]
    finger_joint_names: tuple[str, ...]
    end_effector_body: str
    base_frame: str
    #: Names of the arms the robot exposes, in action and state order. A
    #: single-arm robot has one arm called ``arm``; a bimanual robot has
    #: ``left`` and ``right``, and each arm is driven by its own phone.
    arms: tuple[str, ...] = (SINGLE_ARM,)

    @property
    def bimanual(self) -> bool:
        return len(self.arms) > 1


@dataclass(frozen=True)
class RobotContactGeometry:
    """Which bodies belong to the robot, its hand and each finger.

    The integer fields name one representative body each; the sets list every
    body of the group, because a gripper whose moving jaw hangs off the fixed
    jaw (as on the SO-101) cannot describe its fingers as disjoint subtrees.
    """

    robot_base_body_id: int
    left_finger_body_id: int
    right_finger_body_id: int
    robot_body_ids: frozenset[int] = frozenset()
    hand_body_ids: frozenset[int] = frozenset()
    left_finger_body_ids: frozenset[int] = frozenset()
    right_finger_body_ids: frozenset[int] = frozenset()


class RobotRuntime(ABC):
    """Hardware-agnostic robot operations needed by Telephone environments.

    Anything that only reads robot state or commands the gripper lives here, so a
    hardware backend (a real arm driver) can implement it without a simulator.
    Simulator-specific access (model/data handles, torque actuation, MuJoCo
    indices) lives in :class:`MujocoRobotRuntime`.
    """

    description: RobotDescription

    @abstractmethod
    def reset(self) -> None: ...

    @abstractmethod
    def arm_position(self) -> np.ndarray: ...

    @abstractmethod
    def arm_velocity(self) -> np.ndarray: ...

    @abstractmethod
    def ee_position(self) -> np.ndarray: ...

    @abstractmethod
    def ee_rotation(self) -> np.ndarray: ...

    @abstractmethod
    def ee_quaternion_xyzw(self) -> np.ndarray: ...

    @abstractmethod
    def gripper_state(self) -> float: ...

    @abstractmethod
    def apply_gripper_target(self, target: float) -> None: ...

    @property
    @abstractmethod
    def arm_joint_limits(self) -> tuple[np.ndarray, np.ndarray]: ...


class MujocoRobotRuntime(RobotRuntime):
    """One arm backed by a MuJoCo model, used by the simulated controllers."""

    arm_qpos_indices: np.ndarray
    arm_dof_indices: np.ndarray
    arm_actuator_ids: np.ndarray
    ee_body_id: int
    torque_limits: np.ndarray
    #: Rest posture the IK and the impedance nullspace pull the arm toward.
    home_q: np.ndarray
    #: Joint-space PD gains the IK controller tracks its targets with.
    joint_kp: np.ndarray
    joint_kd: np.ndarray
    #: Weight of the orientation rows in the IK solve. Below 1 the solver gives
    #: up orientation before position, which an arm with fewer than six joints
    #: has to do whenever the operator turns the tool about an axis it lacks.
    ik_orientation_weight: float = 1.0

    @property
    def dof(self) -> int:
        return int(len(self.arm_dof_indices))

    @property
    def full_pose(self) -> bool:
        """True when the arm can reach any tool orientation (six or more joints)."""
        return self.dof >= 6

    @abstractmethod
    def pinocchio_configuration(self) -> np.ndarray: ...

    @property
    @abstractmethod
    def contact_geometry(self) -> RobotContactGeometry: ...

    @abstractmethod
    def apply_arm_torque(self, torque: np.ndarray) -> None: ...

    @property
    @abstractmethod
    def model(self) -> Any: ...

    @property
    @abstractmethod
    def data(self) -> Any: ...

    # --- End-effector frame, for any MjData of this model ---------------------

    def ee_pose_in(self, data: Any) -> tuple[np.ndarray, np.ndarray]:
        """Tool position and rotation as ``data`` holds them (forward kinematics done)."""
        return (
            np.asarray(data.xpos[self.ee_body_id], dtype=np.float64),
            np.asarray(data.xmat[self.ee_body_id], dtype=np.float64).reshape(3, 3),
        )

    def ee_jacobian(self, data: Any | None = None) -> np.ndarray:
        """The 6 x dof tool Jacobian (linear rows first) for ``data`` or the live state."""
        import mujoco

        data = self.data if data is None else data
        degrees_of_freedom = int(self.model.nv)
        jacobian_position = np.zeros((3, degrees_of_freedom), dtype=np.float64)
        jacobian_rotation = np.zeros((3, degrees_of_freedom), dtype=np.float64)
        mujoco.mj_jacBody(self.model, data, jacobian_position, jacobian_rotation, self.ee_body_id)
        return np.vstack(
            (
                jacobian_position[:, self.arm_dof_indices],
                jacobian_rotation[:, self.arm_dof_indices],
            )
        )


class MultiArmRobot(RobotRuntime):
    """A robot with several independently driven arms sharing one MuJoCo model.

    Each arm is a full :class:`MujocoRobotRuntime`, so the controllers, contact
    monitors and phone mapping that drive a single-arm robot drive each arm of
    this one unchanged. The robot-level reads concatenate the arms in
    ``description.arms`` order.
    """

    def __init__(
        self,
        *,
        description: RobotDescription,
        arms: Mapping[str, MujocoRobotRuntime],
        model: Any,
        data: Any,
    ) -> None:
        if tuple(arms) != description.arms:
            raise ValueError(f"Arms {tuple(arms)} do not match the description's {description.arms}.")
        self.description = description
        self.arms = dict(arms)
        self._model = model
        self._data = data

    @property
    def model(self) -> Any:
        return self._model

    @property
    def data(self) -> Any:
        return self._data

    def reset(self) -> None:
        for arm in self.arms.values():
            arm.reset()

    def arm_position(self) -> np.ndarray:
        return np.concatenate([arm.arm_position() for arm in self.arms.values()])

    def arm_velocity(self) -> np.ndarray:
        return np.concatenate([arm.arm_velocity() for arm in self.arms.values()])

    def ee_position(self) -> np.ndarray:
        return np.concatenate([arm.ee_position() for arm in self.arms.values()])

    def ee_rotation(self) -> np.ndarray:
        return np.stack([arm.ee_rotation() for arm in self.arms.values()])

    def ee_quaternion_xyzw(self) -> np.ndarray:
        return np.concatenate([arm.ee_quaternion_xyzw() for arm in self.arms.values()])

    def gripper_state(self) -> float:
        return float(np.mean([arm.gripper_state() for arm in self.arms.values()]))

    def apply_gripper_target(self, target: float) -> None:
        for arm in self.arms.values():
            arm.apply_gripper_target(target)

    @property
    def arm_joint_limits(self) -> tuple[np.ndarray, np.ndarray]:
        limits = [arm.arm_joint_limits for arm in self.arms.values()]
        return (
            np.concatenate([lower for lower, _ in limits]),
            np.concatenate([upper for _, upper in limits]),
        )

    def pinocchio_configuration(self) -> np.ndarray:
        return np.concatenate([arm.pinocchio_configuration() for arm in self.arms.values()])


def robot_arms(robot: RobotRuntime) -> dict[str, MujocoRobotRuntime]:
    """The arms of ``robot`` by name: its own ``arms``, or itself as the one arm."""
    arms = getattr(robot, "arms", None)
    if isinstance(arms, Mapping):
        return dict(arms)
    if not isinstance(robot, MujocoRobotRuntime):
        raise TypeError(f"{type(robot).__name__} is not a MuJoCo-backed robot runtime.")
    return {SINGLE_ARM: robot}
