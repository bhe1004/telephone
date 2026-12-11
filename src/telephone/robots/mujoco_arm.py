"""Generic MuJoCo arm runtime configured by a declarative arm specification.

Every simulated arm Telephone drives -- Franka, UR5e, SO-101 and each arm of
OpenArm -- differs only in names, ranges and gains: which joints form the arm,
which body is the tool, which bodies are the fingers, how the gripper actuator
is commanded and what posture the arm rests in. Those differences live in an
:class:`ArmSpec`; :class:`MujocoArmRuntime` implements the runtime once.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

import numpy as np

from telephone.robots.base import MujocoRobotRuntime, RobotContactGeometry, RobotDescription


@dataclass(frozen=True)
class GripperSpec:
    """How a gripper is commanded and how its opening is read back.

    ``open_position``/``closed_position`` are the joint values (the mean over
    ``joints``) that read as gripper state 0 and 1. A ``force_pd`` gripper is
    driven by a force actuator closing a PD loop on that opening; a
    ``position`` gripper has a position actuator whose control runs from
    ``open_ctrl`` to ``closed_ctrl``.
    """

    actuator: str
    joints: tuple[str, ...]
    open_position: float
    closed_position: float
    mode: Literal["force_pd", "position"] = "position"
    kp: float = 0.0
    kd: float = 0.0
    open_ctrl: float = 0.0
    closed_ctrl: float = 0.0

    def __post_init__(self) -> None:
        if not self.joints:
            raise ValueError("A gripper needs at least one joint to read its opening from.")
        if self.open_position == self.closed_position:
            raise ValueError("Gripper open and closed positions must differ.")
        if self.mode not in ("force_pd", "position"):
            raise ValueError(f"Unknown gripper mode {self.mode!r}.")


@dataclass(frozen=True)
class ArmSpec:
    """Names and constants that make a MuJoCo kinematic chain a Telephone arm."""

    joints: tuple[str, ...]
    actuators: tuple[str, ...]
    end_effector_body: str
    #: Root of every body that counts as "the robot" for contact and collision.
    robot_root_bodies: tuple[str, ...]
    #: Root of the hand; contacts inside it are normal grasping, not self-collision.
    hand_body: str
    left_finger_bodies: tuple[str, ...]
    right_finger_bodies: tuple[str, ...]
    home_q: tuple[float, ...]
    torque_limits: tuple[float, ...]
    gripper: GripperSpec
    #: Explicit joint PD gains; None derives them from the arm's inertia at home.
    joint_kp: tuple[float, ...] | None = None
    joint_kd: tuple[float, ...] | None = None
    #: Bandwidth and damping ratio of the derived gains.
    joint_bandwidth_hz: float = 3.5
    joint_damping_ratio: float = 1.5
    ik_orientation_weight: float = 1.0

    def __post_init__(self) -> None:
        count = len(self.joints)
        if count == 0:
            raise ValueError("An arm needs at least one joint.")
        for name in ("actuators", "home_q", "torque_limits"):
            if len(getattr(self, name)) != count:
                raise ValueError(f"{name} must have one entry per arm joint ({count}).")
        for name in ("joint_kp", "joint_kd"):
            value = getattr(self, name)
            if value is not None and len(value) != count:
                raise ValueError(f"{name} must have one entry per arm joint ({count}).")
        if (self.joint_kp is None) != (self.joint_kd is None):
            raise ValueError("Give both joint_kp and joint_kd, or neither.")
        if not self.left_finger_bodies or not self.right_finger_bodies:
            raise ValueError("Both fingers need at least one body.")
        if not 0.0 < self.ik_orientation_weight <= 1.0:
            raise ValueError("ik_orientation_weight must be within (0, 1].")


def required_id(model: Any, object_type: Any, name: str) -> int:
    import mujoco

    object_id = int(mujoco.mj_name2id(model, object_type, name))
    if object_id < 0:
        raise ValueError(f"MuJoCo model is missing required object {name!r}.")
    return object_id


def _subtree(model: Any, root: int) -> set[int]:
    from telephone.haptics.contact import descendant_body_ids

    return descendant_body_ids(model, root)


class MujocoArmRuntime(MujocoRobotRuntime):
    """One arm of a MuJoCo model, located by the names in its :class:`ArmSpec`.

    ``prefix`` is prepended to every name, so the same spec serves an arm that
    was attached to a scene under a namespace.
    """

    def __init__(
        self,
        *,
        description: RobotDescription,
        spec: ArmSpec,
        model: Any,
        data: Any,
        prefix: str = "",
    ) -> None:
        import mujoco

        self.description = description
        self.spec = spec
        self._model = model
        self._data = data
        joint = mujoco.mjtObj.mjOBJ_JOINT
        body = mujoco.mjtObj.mjOBJ_BODY
        actuator = mujoco.mjtObj.mjOBJ_ACTUATOR

        def ids(object_type: Any, names: tuple[str, ...]) -> np.ndarray:
            return np.asarray(
                [required_id(model, object_type, prefix + name) for name in names], dtype=np.int32
            )

        arm_joint_ids = ids(joint, spec.joints)
        gripper_joint_ids = ids(joint, spec.gripper.joints)
        self.arm_qpos_indices = model.jnt_qposadr[arm_joint_ids].astype(np.int32, copy=True)
        self.arm_dof_indices = model.jnt_dofadr[arm_joint_ids].astype(np.int32, copy=True)
        self.finger_qpos_indices = model.jnt_qposadr[gripper_joint_ids].astype(np.int32, copy=True)
        self.finger_dof_indices = model.jnt_dofadr[gripper_joint_ids].astype(np.int32, copy=True)
        self.arm_actuator_ids = ids(actuator, spec.actuators)
        self.gripper_actuator_id = required_id(model, actuator, prefix + spec.gripper.actuator)
        self.ee_body_id = required_id(model, body, prefix + spec.end_effector_body)
        self._joint_lower = model.jnt_range[arm_joint_ids, 0].copy()
        self._joint_upper = model.jnt_range[arm_joint_ids, 1].copy()
        self.torque_limits = np.minimum(
            np.asarray(spec.torque_limits, dtype=np.float64),
            np.abs(model.actuator_ctrlrange[self.arm_actuator_ids, 1]),
        )
        self.home_q = np.asarray(spec.home_q, dtype=np.float64)
        self.home_q.setflags(write=False)
        self.ik_orientation_weight = float(spec.ik_orientation_weight)

        root_ids = ids(body, spec.robot_root_bodies)
        robot_bodies: set[int] = set()
        for root in root_ids:
            robot_bodies |= _subtree(model, int(root))
        left_roots = ids(body, spec.left_finger_bodies)
        right_roots = ids(body, spec.right_finger_bodies)
        right_bodies: set[int] = set()
        for root in right_roots:
            right_bodies |= _subtree(model, int(root))
        left_bodies: set[int] = set()
        for root in left_roots:
            left_bodies |= _subtree(model, int(root))
        # A moving jaw that hangs off the fixed one belongs to the right finger only.
        left_bodies -= right_bodies
        hand_id = required_id(model, body, prefix + spec.hand_body)
        self._contact_geometry = RobotContactGeometry(
            robot_base_body_id=int(root_ids[0]),
            left_finger_body_id=int(left_roots[0]),
            right_finger_body_id=int(right_roots[0]),
            robot_body_ids=frozenset(robot_bodies),
            hand_body_ids=frozenset(_subtree(model, hand_id)),
            left_finger_body_ids=frozenset(left_bodies),
            right_finger_body_ids=frozenset(right_bodies),
        )
        if spec.joint_kp is not None and spec.joint_kd is not None:
            self.joint_kp = np.asarray(spec.joint_kp, dtype=np.float64)
            self.joint_kd = np.asarray(spec.joint_kd, dtype=np.float64)
        else:
            self.joint_kp, self.joint_kd = self._inertia_scaled_gains()

    def _inertia_scaled_gains(self) -> tuple[np.ndarray, np.ndarray]:
        """Per-joint PD gains that give every joint the same bandwidth at home.

        Hand-tuned gains do not transfer between a 20 kg industrial arm and a
        0.5 kg hobby arm; scaling by each joint's apparent inertia at the rest
        posture does.
        """
        import mujoco

        scratch = mujoco.MjData(self._model)
        scratch.qpos[:] = self._model.qpos0
        scratch.qpos[self.arm_qpos_indices] = self.home_q
        mujoco.mj_forward(self._model, scratch)
        inertia = np.zeros((self._model.nv, self._model.nv), dtype=np.float64)
        mujoco.mj_fullM(self._model, scratch, inertia)
        diagonal = np.diag(inertia)[self.arm_dof_indices]
        omega = 2.0 * np.pi * self.spec.joint_bandwidth_hz
        kp = diagonal * omega * omega
        kd = 2.0 * self.spec.joint_damping_ratio * diagonal * omega
        return kp, kd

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
        gripper = self.spec.gripper
        self._data.qpos[self.arm_qpos_indices] = self.home_q
        self._data.qpos[self.finger_qpos_indices] = gripper.open_position
        self._data.qvel[self.arm_dof_indices] = 0.0
        self._data.qvel[self.finger_dof_indices] = 0.0
        self._data.ctrl[self.arm_actuator_ids] = 0.0
        self._data.ctrl[self.gripper_actuator_id] = (
            gripper.open_ctrl if gripper.mode == "position" else 0.0
        )

    def arm_position(self) -> np.ndarray:
        return self._data.qpos[self.arm_qpos_indices].copy()

    def arm_velocity(self) -> np.ndarray:
        return self._data.qvel[self.arm_dof_indices].copy()

    def pinocchio_configuration(self) -> np.ndarray:
        return np.concatenate(
            (self.arm_position(), self._data.qpos[self.finger_qpos_indices])
        ).astype(np.float64, copy=False)

    def ee_position(self) -> np.ndarray:
        return self._data.xpos[self.ee_body_id].copy()

    def ee_rotation(self) -> np.ndarray:
        return self._data.xmat[self.ee_body_id].reshape(3, 3).copy()

    def ee_quaternion_xyzw(self) -> np.ndarray:
        quaternion_wxyz = self._data.xquat[self.ee_body_id]
        return quaternion_wxyz[[1, 2, 3, 0]].copy()

    def _opening(self) -> float:
        return float(np.mean(self._data.qpos[self.finger_qpos_indices]))

    def gripper_state(self) -> float:
        gripper = self.spec.gripper
        fraction = (self._opening() - gripper.open_position) / (
            gripper.closed_position - gripper.open_position
        )
        return float(np.clip(fraction, 0.0, 1.0))

    @property
    def contact_geometry(self) -> RobotContactGeometry:
        return self._contact_geometry

    def apply_arm_torque(self, torque: np.ndarray) -> None:
        value = np.asarray(torque, dtype=np.float64)
        if value.shape != (self.dof,):
            raise ValueError(
                f"{self.description.display_name} arm torque must have shape ({self.dof},), "
                f"got {value.shape}."
            )
        self._data.ctrl[self.arm_actuator_ids] = np.clip(value, -self.torque_limits, self.torque_limits)

    def apply_gripper_target(self, target: float) -> None:
        gripper = self.spec.gripper
        target = float(np.clip(target, 0.0, 1.0))
        lower, upper = self._model.actuator_ctrlrange[self.gripper_actuator_id]
        if gripper.mode == "position":
            command = gripper.open_ctrl + target * (gripper.closed_ctrl - gripper.open_ctrl)
        else:
            target_opening = gripper.open_position + target * (
                gripper.closed_position - gripper.open_position
            )
            opening_velocity = float(np.mean(self._data.qvel[self.finger_dof_indices]))
            command = gripper.kp * (target_opening - self._opening()) - gripper.kd * opening_velocity
        self._data.ctrl[self.gripper_actuator_id] = np.clip(command, lower, upper)
