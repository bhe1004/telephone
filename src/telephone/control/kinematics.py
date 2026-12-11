"""Pinocchio kinematics isolated from environment and robot lifecycle code."""

from __future__ import annotations

import importlib
import os
import sys
import sysconfig
from importlib import resources
from typing import Any

import numpy as np

from telephone.control.pose_utils import rotation_matrix_to_vector
from telephone.errors import ConfigurationError
from telephone.robots.base import MujocoRobotRuntime
from telephone.robots.franka import FRANKA_HOME_Q

_PINOCCHIO_MODULE: Any | None = None


class MujocoKinematics:
    """Damped least-squares pose IK using the active MuJoCo model.

    Works for any joint count. An arm with fewer than six joints cannot reach
    every tool orientation, so its orientation rows are down-weighted
    (``robot.ik_orientation_weight``) and a solve counts as converged once the
    position is reached and the remaining orientation error stops shrinking:
    the best orientation the arm can take there.
    """

    def __init__(
        self,
        robot: MujocoRobotRuntime,
        *,
        max_iterations: int = 120,
        position_tolerance_m: float = 1e-4,
        orientation_tolerance_rad: float = 2e-3,
        damping: float = 1e-4,
        step_size: float = 0.55,
        posture_gain: float = 0.04,
        limit_margin_rad: float = 0.15,
        limit_gain: float = 0.5,
        stall_step_rad: float = 1e-4,
    ) -> None:
        import mujoco

        self.robot = robot
        self.limit_margin_rad = float(limit_margin_rad)
        self.limit_gain = float(limit_gain)
        self._self_collision_filter: tuple[frozenset[int], frozenset[int]] | None = None
        self.max_iterations = int(max_iterations)
        self.position_tolerance_m = float(position_tolerance_m)
        self.orientation_tolerance_rad = float(orientation_tolerance_rad)
        self.damping = float(damping)
        self.step_size = float(step_size)
        self.posture_gain = float(posture_gain)
        self.stall_step_rad = float(stall_step_rad)
        self._scratch = mujoco.MjData(robot.model)

    def solve_pose(
        self,
        joint_seed: np.ndarray,
        target_position: np.ndarray,
        target_rotation: np.ndarray,
    ) -> tuple[np.ndarray, dict[str, float | bool | int | str]]:
        import mujoco

        dof = self.robot.dof
        q = np.asarray(joint_seed, dtype=np.float64).copy()
        if q.shape != (dof,):
            raise ValueError(f"Joint seed must have shape ({dof},), got {q.shape}.")
        lower, upper = self.robot.arm_joint_limits
        home = np.asarray(self.robot.home_q, dtype=np.float64)
        target_position = np.asarray(target_position, dtype=np.float64)
        target_rotation = np.asarray(target_rotation, dtype=np.float64)
        full_pose = self.robot.full_pose
        self._scratch.qpos[:] = self.robot.data.qpos
        self._scratch.qvel[:] = 0.0
        converged = False
        position_error_norm = float("inf")
        orientation_error_norm = float("inf")
        iterations = 0

        for _ in range(self.max_iterations):
            iterations += 1
            self._scratch.qpos[self.robot.arm_qpos_indices] = q
            mujoco.mj_fwdPosition(self.robot.model, self._scratch)
            position, rotation = self.robot.ee_pose_in(self._scratch)
            position_error = target_position - position
            orientation_error = rotation_matrix_to_vector(target_rotation @ rotation.T)
            position_error_norm = float(np.linalg.norm(position_error))
            orientation_error_norm = float(np.linalg.norm(orientation_error))
            position_reached = position_error_norm <= self.position_tolerance_m
            if position_reached and orientation_error_norm <= self.orientation_tolerance_rad:
                converged = True
                break

            jacobian = self.robot.ee_jacobian(self._scratch)
            if full_pose:
                error = np.concatenate((position_error, orientation_error))
                regularized = jacobian @ jacobian.T + self.damping * np.eye(6)
                pseudo_inverse = jacobian.T @ np.linalg.solve(regularized, np.eye(6))
                joint_delta = pseudo_inverse @ error
                if dof > 6:
                    # Only a redundant arm has a nullspace to hold its posture in;
                    # on six joints the term would leak into the tool pose.
                    nullspace = np.eye(dof) - pseudo_inverse @ jacobian
                    secondary = self.posture_gain * (home - q) + self._limit_repulsion(q, lower, upper)
                    joint_delta += nullspace @ secondary
            else:
                joint_delta = self._position_first_step(jacobian, position_error, orientation_error)
            step = self.step_size * joint_delta
            q += step
            q = np.clip(q, lower, upper)
            if not full_pose and position_reached and float(np.max(np.abs(step))) < self.stall_step_rad:
                # Nothing left to gain: the orientation error is what the arm lacks.
                converged = True
                break

        if not full_pose and not converged:
            # Orientation is best effort on such an arm: reaching the position is
            # what makes the target usable.
            self._scratch.qpos[self.robot.arm_qpos_indices] = q
            mujoco.mj_fwdPosition(self.robot.model, self._scratch)
            position, rotation = self.robot.ee_pose_in(self._scratch)
            position_error_norm = float(np.linalg.norm(target_position - position))
            orientation_error_norm = float(
                np.linalg.norm(rotation_matrix_to_vector(target_rotation @ rotation.T))
            )
            converged = position_error_norm <= self.position_tolerance_m

        return q, {
            "ik_backend": "mujoco",
            "ik_converged": converged,
            "ik_iterations": iterations,
            "ik_position_error_m": position_error_norm,
            "ik_orientation_error_rad": orientation_error_norm,
        }

    def _position_first_step(
        self,
        jacobian: np.ndarray,
        position_error: np.ndarray,
        orientation_error: np.ndarray,
    ) -> np.ndarray:
        """Task-priority step for an arm that cannot reach every orientation.

        Position is solved first; orientation only uses the joint motion that
        leaves the tool position unchanged. Blending both in one least-squares
        solve would instead trade millimetres of position for orientation the
        arm can never reach, and the arm would stop short of the target.
        """
        dof = jacobian.shape[1]
        position_rows = jacobian[:3]
        orientation_rows = jacobian[3:]
        position_inverse = position_rows.T @ np.linalg.solve(
            position_rows @ position_rows.T + self.damping * np.eye(3), np.eye(3)
        )
        primary = position_inverse @ position_error
        # The nullspace must be exact: one built from the damped inverse lets
        # the orientation term push the tool off the target, and the two
        # settle at an equilibrium short of it.
        _, singular_values, vt = np.linalg.svd(position_rows)
        rank = int(np.sum(singular_values > 1e-6 * max(float(singular_values[0]), 1e-12)))
        null_basis = vt[rank:].T
        nullspace = null_basis @ null_basis.T if null_basis.size else np.zeros((dof, dof))
        projected = orientation_rows @ nullspace
        # Heavier damping: the orientation left in this nullspace is often
        # nearly singular, and an undamped solve would spin the wrist for it.
        projected_inverse = projected.T @ np.linalg.solve(
            projected @ projected.T + 1e-2 * np.eye(3), np.eye(3)
        )
        weight = float(self.robot.ik_orientation_weight)
        return primary + projected_inverse @ (
            weight * orientation_error - orientation_rows @ primary
        )

    def _limit_repulsion(self, q: np.ndarray, lower: np.ndarray, upper: np.ndarray) -> np.ndarray:
        return _limit_repulsion_term(
            q, lower, upper, margin=self.limit_margin_rad, gain=self.limit_gain
        )

    def self_collision(self, joint_position: np.ndarray) -> bool:
        """True when the arm at ``joint_position`` would touch itself.

        Contacts inside the gripper (finger against finger or hand) are normal
        operation and are not counted; MuJoCo already drops parent-child pairs.
        """
        import mujoco

        robot_bodies, gripper_bodies = self._collision_bodies()
        self._scratch.qpos[:] = self.robot.data.qpos
        self._scratch.qpos[self.robot.arm_qpos_indices] = joint_position
        mujoco.mj_fwdPosition(self.robot.model, self._scratch)
        body_of_geom = self.robot.model.geom_bodyid
        for contact in self._scratch.contact[: self._scratch.ncon]:
            first = int(body_of_geom[contact.geom1])
            second = int(body_of_geom[contact.geom2])
            if first in robot_bodies and second in robot_bodies:
                if first in gripper_bodies and second in gripper_bodies:
                    continue
                return True
        return False

    def _collision_bodies(self) -> tuple[frozenset[int], frozenset[int]]:
        if self._self_collision_filter is None:
            geometry = self.robot.contact_geometry
            self._self_collision_filter = (geometry.robot_body_ids, geometry.hand_body_ids)
        return self._self_collision_filter


def _limit_repulsion_term(
    q: np.ndarray,
    lower: np.ndarray,
    upper: np.ndarray,
    *,
    margin: float,
    gain: float,
) -> np.ndarray:
    """Nullspace push away from any joint within ``margin`` of a range end.

    The task-space solve is free to use the redundant joint however it likes;
    without this term it happily parks a joint on its limit, where the clip in
    the solver silently stops it and the arm can no longer follow.
    """
    if margin <= 0.0 or gain <= 0.0:
        return np.zeros_like(q)
    lower_depth = np.clip((margin - (q - lower)) / margin, 0.0, 1.0)
    upper_depth = np.clip((margin - (upper - q)) / margin, 0.0, 1.0)
    return gain * margin * (lower_depth - upper_depth)


def load_pinocchio() -> Any:
    """Load the active environment's Pinocchio, excluding ROS overlay packages."""
    global _PINOCCHIO_MODULE
    if _PINOCCHIO_MODULE is not None:
        return _PINOCCHIO_MODULE

    loaded = sys.modules.get("pinocchio")
    loaded_path = str(getattr(loaded, "__file__", "")) if loaded is not None else ""
    if loaded is not None and ("/opt/ros/" in loaded_path or "/ros2_ws/" in loaded_path):
        raise ConfigurationError(
            "ROS Pinocchio was imported before Telephone and cannot be replaced safely.",
            hint="Start a fresh Python process and import telephone before ROS packages.",
        )

    native_paths = os.environ.get("LD_LIBRARY_PATH", "").split(os.pathsep)
    ros_native_paths = [path for path in native_paths if "/opt/ros/" in path or "/ros2_ws/" in path]
    if ros_native_paths:
        raise ConfigurationError(
            "A ROS native-library overlay is active, so in-process Pinocchio loading is unsafe.",
            hint="Start Telephone from a clean Python 3.10 shell without sourcing ROS.",
        )

    sys.path[:] = [path for path in sys.path if "/opt/ros/" not in path and "/ros2_ws/" not in path]
    environment_sites = {
        path
        for path in (
            sysconfig.get_paths().get("purelib"),
            sysconfig.get_paths().get("platlib"),
        )
        if path
    }
    for path in environment_sites:
        if path in sys.path:
            sys.path.remove(path)
        sys.path.insert(0, path)

    try:
        module = importlib.import_module("pinocchio")
    except Exception as error:
        raise ConfigurationError(
            "Telephone could not import the active Python environment's Pinocchio package.",
            hint="Run `telephone doctor` and verify that pin==4.0.0 is installed.",
        ) from error
    module_path = str(getattr(module, "__file__", ""))
    if "/opt/ros/" in module_path or "/ros2_ws/" in module_path:
        raise ConfigurationError(
            f"Pinocchio resolved to a ROS overlay: {module_path}.",
            hint="Use the Telephone Python 3.10 environment without sourcing ROS first.",
        )
    _PINOCCHIO_MODULE = module
    return module


class PinocchioKinematics:
    """Pose IK for the packaged Franka MJCF model."""

    def __init__(
        self,
        *,
        end_effector_frame: str,
        joint_lower: np.ndarray,
        joint_upper: np.ndarray,
        max_iterations: int = 120,
        position_tolerance_m: float = 1e-4,
        orientation_tolerance_rad: float = 2e-3,
        damping: float = 1e-4,
        step_size: float = 0.55,
        posture_gain: float = 0.04,
    ) -> None:
        self.end_effector_frame = end_effector_frame
        self.joint_lower = np.asarray(joint_lower, dtype=np.float64)
        self.joint_upper = np.asarray(joint_upper, dtype=np.float64)
        self.max_iterations = int(max_iterations)
        self.position_tolerance_m = float(position_tolerance_m)
        self.orientation_tolerance_rad = float(orientation_tolerance_rad)
        self.damping = float(damping)
        self.step_size = float(step_size)
        self.posture_gain = float(posture_gain)
        self.pin: Any | None = None
        self.model: Any | None = None
        self.data: Any | None = None
        self.frame_id: int | None = None

    def ensure(self) -> None:
        if self.model is not None:
            return
        pin = load_pinocchio()
        resource = resources.files("telephone.robots.assets.fr3").joinpath("fr3.xml")
        with resources.as_file(resource) as xml_path:
            if hasattr(pin, "buildModelFromMJCF"):
                model = pin.buildModelFromMJCF(str(xml_path))
            elif hasattr(pin, "buildModelsFromMJCF"):
                model = pin.buildModelsFromMJCF(str(xml_path))[0]
            else:
                raise ConfigurationError("Installed Pinocchio has no MJCF model builder.")
        frame_id = int(model.getFrameId(self.end_effector_frame))
        if frame_id >= model.nframes:
            raise ConfigurationError(f"Pinocchio model has no frame {self.end_effector_frame!r}.")
        if model.nq != 9 or model.nv != 9:
            raise ConfigurationError(
                f"Packaged Franka Pinocchio model must have nq=nv=9, got nq={model.nq}, nv={model.nv}."
            )
        self.pin = pin
        self.model = model
        self.data = model.createData()
        self.frame_id = frame_id

    def solve_pose(
        self,
        configuration_seed: np.ndarray,
        target_position: np.ndarray,
        target_rotation: np.ndarray,
    ) -> tuple[np.ndarray, dict[str, float | bool | int]]:
        self.ensure()
        pin = self.pin
        model = self.model
        data = self.data
        frame_id = self.frame_id
        assert pin is not None and model is not None and data is not None and frame_id is not None

        q = np.asarray(configuration_seed, dtype=np.float64).copy()
        if q.shape != (9,):
            raise ValueError(f"Pinocchio configuration must have shape (9,), got {q.shape}.")
        target_position = np.asarray(target_position, dtype=np.float64)
        target_rotation = np.asarray(target_rotation, dtype=np.float64)
        converged = False
        position_error_norm = float("inf")
        orientation_error_norm = float("inf")

        iterations = 0
        for _ in range(self.max_iterations):
            iterations += 1
            pin.forwardKinematics(model, data, q)
            pin.updateFramePlacements(model, data)
            placement = data.oMf[frame_id]
            position_error = target_position - np.asarray(placement.translation)
            orientation_error = pin.log3(target_rotation @ np.asarray(placement.rotation).T)
            position_error_norm = float(np.linalg.norm(position_error))
            orientation_error_norm = float(np.linalg.norm(orientation_error))
            if (
                position_error_norm <= self.position_tolerance_m
                and orientation_error_norm <= self.orientation_tolerance_rad
            ):
                converged = True
                break

            error = np.concatenate((position_error, orientation_error))
            jacobian = np.asarray(
                pin.computeFrameJacobian(
                    model,
                    data,
                    q,
                    frame_id,
                    pin.ReferenceFrame.LOCAL_WORLD_ALIGNED,
                )
            )[:, :7]
            regularized = jacobian @ jacobian.T + self.damping * np.eye(6)
            pseudo_inverse = jacobian.T @ np.linalg.solve(regularized, np.eye(6))
            joint_delta = pseudo_inverse @ error
            nullspace = np.eye(7) - pseudo_inverse @ jacobian
            joint_delta += nullspace @ (self.posture_gain * (FRANKA_HOME_Q - q[:7]))
            q[:7] += self.step_size * joint_delta
            q[:7] = np.clip(q[:7], self.joint_lower, self.joint_upper)

        return q[:7].copy(), {
            "ik_converged": converged,
            "ik_iterations": iterations,
            "ik_position_error_m": position_error_norm,
            "ik_orientation_error_rad": orientation_error_norm,
        }
