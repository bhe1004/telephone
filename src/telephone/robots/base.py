"""Task-independent robot metadata and runtime interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

import numpy as np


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


@dataclass(frozen=True)
class RobotContactGeometry:
    robot_base_body_id: int
    left_finger_body_id: int
    right_finger_body_id: int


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
    """Robot runtime backed by a MuJoCo model, used by the simulated controllers."""

    arm_qpos_indices: np.ndarray
    arm_dof_indices: np.ndarray
    arm_actuator_ids: np.ndarray
    ee_body_id: int
    torque_limits: np.ndarray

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
