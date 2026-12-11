"""Franka Research 3 robot definition and MuJoCo runtime adapter."""

from __future__ import annotations

from typing import Any

import numpy as np

from telephone.robots.base import (
    MujocoRobotRuntime,
    RobotContactGeometry,
    RobotDescription,
)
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


def _required_id(model: Any, object_type: Any, name: str) -> int:
    import mujoco

    object_id = int(mujoco.mj_name2id(model, object_type, name))
    if object_id < 0:
        raise ValueError(f"MuJoCo model is missing required object {name!r}.")
    return object_id


class FrankaRuntime(MujocoRobotRuntime):
    description = FRANKA_DESCRIPTION

    def __init__(self, *, model: Any, data: Any) -> None:
        import mujoco

        self._model = model
        self._data = data
        arm_joint_ids = np.asarray(
            [
                _required_id(model, mujoco.mjtObj.mjOBJ_JOINT, name)
                for name in self.description.arm_joint_names
            ],
            dtype=np.int32,
        )
        finger_joint_ids = np.asarray(
            [
                _required_id(model, mujoco.mjtObj.mjOBJ_JOINT, name)
                for name in self.description.finger_joint_names
            ],
            dtype=np.int32,
        )
        self.arm_qpos_indices = model.jnt_qposadr[arm_joint_ids].astype(np.int32, copy=True)
        self.arm_dof_indices = model.jnt_dofadr[arm_joint_ids].astype(np.int32, copy=True)
        self.finger_qpos_indices = model.jnt_qposadr[finger_joint_ids].astype(np.int32, copy=True)
        self.finger_dof_indices = model.jnt_dofadr[finger_joint_ids].astype(np.int32, copy=True)
        finger_body_ids = model.jnt_bodyid[finger_joint_ids].astype(np.int32, copy=True)
        self._contact_geometry = RobotContactGeometry(
            robot_base_body_id=_required_id(
                model,
                mujoco.mjtObj.mjOBJ_BODY,
                self.description.base_frame,
            ),
            left_finger_body_id=int(finger_body_ids[0]),
            right_finger_body_id=int(finger_body_ids[1]),
        )
        self.arm_actuator_ids = np.asarray(
            [
                _required_id(model, mujoco.mjtObj.mjOBJ_ACTUATOR, name)
                for name in self.description.arm_joint_names
            ],
            dtype=np.int32,
        )
        self.gripper_actuator_id = _required_id(
            model,
            mujoco.mjtObj.mjOBJ_ACTUATOR,
            self.description.finger_joint_names[0],
        )
        self.ee_body_id = _required_id(model, mujoco.mjtObj.mjOBJ_BODY, self.description.end_effector_body)
        self._joint_lower = model.jnt_range[arm_joint_ids, 0].copy()
        self._joint_upper = model.jnt_range[arm_joint_ids, 1].copy()
        self.torque_limits = np.minimum(
            np.array([87.0, 87.0, 87.0, 87.0, 12.0, 12.0, 12.0]),
            np.abs(model.actuator_ctrlrange[self.arm_actuator_ids, 1]),
        )

    @property
    def model(self) -> Any:
        return self._model

    @property
    def data(self) -> Any:
        return self._data

    @property
    def arm_joint_limits(self) -> tuple[np.ndarray, np.ndarray]:
        return self._joint_lower.copy(), self._joint_upper.copy()

    def reset(self) -> None:
        self._data.qpos[self.arm_qpos_indices] = FRANKA_HOME_Q
        self._data.qpos[self.finger_qpos_indices] = FRANKA_OPENING_MAX_M
        self._data.qvel[self.arm_dof_indices] = 0.0
        self._data.qvel[self.finger_dof_indices] = 0.0
        self._data.ctrl[self.arm_actuator_ids] = 0.0
        self._data.ctrl[self.gripper_actuator_id] = 0.0

    def arm_position(self) -> np.ndarray:
        return self._data.qpos[self.arm_qpos_indices].copy()

    def arm_velocity(self) -> np.ndarray:
        return self._data.qvel[self.arm_dof_indices].copy()

    def pinocchio_configuration(self) -> np.ndarray:
        configuration = np.zeros(9, dtype=np.float64)
        configuration[:7] = self.arm_position()
        configuration[7:] = self._data.qpos[self.finger_qpos_indices]
        return configuration

    def ee_position(self) -> np.ndarray:
        return self._data.xpos[self.ee_body_id].copy()

    def ee_rotation(self) -> np.ndarray:
        return self._data.xmat[self.ee_body_id].reshape(3, 3).copy()

    def ee_quaternion_xyzw(self) -> np.ndarray:
        quaternion_wxyz = self._data.xquat[self.ee_body_id]
        return quaternion_wxyz[[1, 2, 3, 0]].copy()

    def gripper_state(self) -> float:
        opening = float(np.mean(self._data.qpos[self.finger_qpos_indices]))
        return float(np.clip(1.0 - opening / FRANKA_OPENING_MAX_M, 0.0, 1.0))

    @property
    def contact_geometry(self) -> RobotContactGeometry:
        return self._contact_geometry

    def apply_arm_torque(self, torque: np.ndarray) -> None:
        value = np.asarray(torque, dtype=np.float64)
        if value.shape != (7,):
            raise ValueError(f"Franka arm torque must have shape (7,), got {value.shape}.")
        self._data.ctrl[self.arm_actuator_ids] = np.clip(value, -self.torque_limits, self.torque_limits)

    def apply_gripper_target(self, target: float) -> None:
        target = float(np.clip(target, 0.0, 1.0))
        target_opening = (1.0 - target) * FRANKA_OPENING_MAX_M
        opening = float(np.mean(self._data.qpos[self.finger_qpos_indices]))
        opening_velocity = float(np.mean(self._data.qvel[self.finger_dof_indices]))
        force = 5000.0 * (target_opening - opening) - 100.0 * opening_velocity
        lower, upper = self._model.actuator_ctrlrange[self.gripper_actuator_id]
        self._data.ctrl[self.gripper_actuator_id] = np.clip(force, lower, upper)


def create_franka_runtime(*, model: Any, data: Any) -> FrankaRuntime:
    return FrankaRuntime(model=model, data=data)


def register_franka(registry: RobotRegistry) -> None:
    registry.register(RobotRegistration(description=FRANKA_DESCRIPTION, factory=create_franka_runtime))
