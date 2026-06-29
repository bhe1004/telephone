"""Pinocchio-backed kinematics: forward kinematics, inverse kinematics, and the
differential IK step. Extracted from the original PinocchioStabilizer so the
Environment can use it without owning the control loop.
"""
import sys
import sysconfig

import numpy as np

# Process-wide cache: the ROS-path stripping + re-import must happen at most once.
# Re-deleting an already-loaded pinocchio from sys.modules and re-importing it
# breaks the C-extension submodules, so subsequent loads reuse the cached module.
_PINOCCHIO_MODULE = None


def _load_pinocchio():
    global _PINOCCHIO_MODULE
    if _PINOCCHIO_MODULE is not None:
        return _PINOCCHIO_MODULE
    # Prefer the active Python environment's Pinocchio over ROS overlays.
    # Do not strip generic site-packages paths; that also removes the conda env.
    env_site_paths = [
        sysconfig.get_paths().get("purelib"),
        sysconfig.get_paths().get("platlib"),
    ]
    sys.path[:] = [
        path for path in sys.path
        if "/opt/ros/" not in path and "/ros2_ws/" not in path
    ]
    for path in reversed([p for p in env_site_paths if p]):
        if path in sys.path:
            sys.path.remove(path)
        sys.path.insert(0, path)
    for module_name in list(sys.modules):
        if module_name == "pinocchio" or module_name.startswith("pinocchio."):
            del sys.modules[module_name]
    import pinocchio as pin

    _PINOCCHIO_MODULE = pin
    return pin


class PinocchioKinematics:
    def __init__(self, scene, stabilization_config, pinocchio_xml_name: str = "fr3.xml"):
        self.scene = scene
        self.config = stabilization_config
        self.pinocchio_xml_name = pinocchio_xml_name
        self.pin = None
        self.pin_model = None
        self.pin_data = None
        self.ee_frame_id = None
        self.ee_nominal_rotation = None

    # ------------------------------------------------------------------ #
    def ensure(self) -> None:
        if self.pin_model is not None:
            return
        try:
            pin = self._import_pinocchio()
        except Exception as exc:
            raise ImportError(
                "Pinocchio import failed. The current environment cannot import pinocchio. "
                "ROS Python paths can shadow the conda Pinocchio package; check PYTHONPATH/sys.path."
            ) from exc

        xml_path = str(self.scene.config.xml_path.with_name(self.pinocchio_xml_name))
        if hasattr(pin, "buildModelFromMJCF"):
            model = pin.buildModelFromMJCF(xml_path)
        elif hasattr(pin, "buildModelsFromMJCF"):
            model = pin.buildModelsFromMJCF(xml_path)[0]
        else:
            raise RuntimeError("This Pinocchio build does not expose MJCF model builders.")

        frame_id = model.getFrameId(self.scene.config.ee_body_name)
        if frame_id >= model.nframes:
            raise RuntimeError(f"Pinocchio frame not found: {self.scene.config.ee_body_name}")

        self.pin = pin
        self.pin_model = model
        self.pin_data = model.createData()
        self.ee_frame_id = frame_id
        nominal_q = np.zeros(model.nq)
        nominal_q[self.scene.ids.arm_qpos_idx] = self.scene.config.q_init
        pin.forwardKinematics(model, self.pin_data, nominal_q)
        pin.updateFramePlacements(model, self.pin_data)
        self.ee_nominal_rotation = np.asarray(self.pin_data.oMf[frame_id].rotation).copy()

    # ------------------------------------------------------------------ #
    def solve_ik(self, q_seed: np.ndarray, target_pos: np.ndarray) -> np.ndarray:
        self.ensure()
        pin = self.pin
        q = q_seed.copy()
        if self.pin_model.nq != len(q):
            raise RuntimeError(
                f"Pinocchio model nq={self.pin_model.nq} but MuJoCo qpos size={len(q)}. "
                "MJCF joint order/size mismatch."
            )

        arm_idx = self.scene.ids.arm_qpos_idx
        q_min = self.scene.model.jnt_range[: self.scene.model.njnt, 0]
        q_max = self.scene.model.jnt_range[: self.scene.model.njnt, 1]
        q_arm_min = q_min[: len(arm_idx)]
        q_arm_max = q_max[: len(arm_idx)]

        for _ in range(self.config.ik_max_iters):
            pin.forwardKinematics(self.pin_model, self.pin_data, q)
            pin.updateFramePlacements(self.pin_model, self.pin_data)
            pos = np.asarray(self.pin_data.oMf[self.ee_frame_id].translation)
            pos_err = np.asarray(target_pos) - pos
            rot = np.asarray(self.pin_data.oMf[self.ee_frame_id].rotation)
            ori_err = pin.log3(self.ee_nominal_rotation @ rot.T)
            err = np.concatenate([pos_err, self.config.ik_orientation_weight * ori_err])
            if np.linalg.norm(pos_err) < self.config.ik_tol and np.linalg.norm(ori_err) < self.config.ik_orientation_tol:
                break

            jac_full = pin.computeFrameJacobian(
                self.pin_model,
                self.pin_data,
                q,
                self.ee_frame_id,
                pin.ReferenceFrame.LOCAL_WORLD_ALIGNED,
            )
            jac_arm = np.vstack(
                [
                    jac_full[:3, arm_idx],
                    self.config.ik_orientation_weight * jac_full[3:, arm_idx],
                ]
            )
            lhs = jac_arm @ jac_arm.T + self.config.ik_damping * np.eye(6)
            jac_pinv = jac_arm.T @ np.linalg.solve(lhs, np.eye(6))
            dq_task = jac_pinv @ err
            projector = np.eye(len(arm_idx)) - jac_pinv @ jac_arm
            dq_posture = self.config.ik_posture_gain * (self.scene.config.q_init - q[arm_idx])
            dq_arm = dq_task + projector @ dq_posture
            q[arm_idx] += self.config.ik_step * dq_arm
            q[arm_idx] = np.clip(q[arm_idx], q_arm_min, q_arm_max)

        return q

    # ------------------------------------------------------------------ #
    def solve_ik_pose(
        self,
        q_seed: np.ndarray,
        target_pos: np.ndarray,
        target_rot: np.ndarray,
    ) -> np.ndarray:
        self.ensure()
        pin = self.pin
        q = q_seed.copy()
        if self.pin_model.nq != len(q):
            raise RuntimeError(
                f"Pinocchio model nq={self.pin_model.nq} but MuJoCo qpos size={len(q)}. "
                "MJCF joint order/size mismatch."
            )

        arm_idx = self.scene.ids.arm_qpos_idx
        q_arm_min, q_arm_max = self._arm_joint_limits()
        target_pos = np.asarray(target_pos, dtype=np.float64)
        target_rot = np.asarray(target_rot, dtype=np.float64)

        for _ in range(self.config.ik_max_iters):
            pin.forwardKinematics(self.pin_model, self.pin_data, q)
            pin.updateFramePlacements(self.pin_model, self.pin_data)
            pos = np.asarray(self.pin_data.oMf[self.ee_frame_id].translation)
            rot = np.asarray(self.pin_data.oMf[self.ee_frame_id].rotation)
            pos_err = target_pos - pos
            ori_err = pin.log3(target_rot @ rot.T)
            err = np.concatenate([pos_err, self.config.ik_orientation_weight * ori_err])
            if np.linalg.norm(pos_err) < self.config.ik_tol and np.linalg.norm(ori_err) < self.config.ik_orientation_tol:
                break

            jac_full = pin.computeFrameJacobian(
                self.pin_model,
                self.pin_data,
                q,
                self.ee_frame_id,
                pin.ReferenceFrame.LOCAL_WORLD_ALIGNED,
            )
            jac_arm = np.vstack(
                [
                    jac_full[:3, arm_idx],
                    self.config.ik_orientation_weight * jac_full[3:, arm_idx],
                ]
            )
            lhs = jac_arm @ jac_arm.T + self.config.ik_damping * np.eye(6)
            jac_pinv = jac_arm.T @ np.linalg.solve(lhs, np.eye(6))
            dq_task = jac_pinv @ err
            projector = np.eye(len(arm_idx)) - jac_pinv @ jac_arm
            dq_posture = self.config.ik_posture_gain * (self.scene.config.q_init - q[arm_idx])
            dq_arm = dq_task + projector @ dq_posture
            q[arm_idx] += self.config.ik_step * dq_arm
            q[arm_idx] = np.clip(q[arm_idx], q_arm_min, q_arm_max)

        return q

    # ------------------------------------------------------------------ #
    def differential_ik_step(self, q_seed: np.ndarray, ee_velocity: np.ndarray, dt: float) -> np.ndarray:
        self.ensure()
        pin = self.pin
        q = q_seed.copy()
        arm_idx = self.scene.ids.arm_qpos_idx

        pin.forwardKinematics(self.pin_model, self.pin_data, q)
        pin.updateFramePlacements(self.pin_model, self.pin_data)
        rot = np.asarray(self.pin_data.oMf[self.ee_frame_id].rotation)
        ori_err = pin.log3(self.ee_nominal_rotation @ rot.T)
        task_velocity = np.concatenate([ee_velocity, self.config.ik_orientation_weight * ori_err])

        jac_full = pin.computeFrameJacobian(
            self.pin_model,
            self.pin_data,
            q,
            self.ee_frame_id,
            pin.ReferenceFrame.LOCAL_WORLD_ALIGNED,
        )
        jac_arm = np.vstack(
            [
                jac_full[:3, arm_idx],
                self.config.ik_orientation_weight * jac_full[3:, arm_idx],
            ]
        )
        lhs = jac_arm @ jac_arm.T + self.config.ik_damping * np.eye(6)
        jac_pinv = jac_arm.T @ np.linalg.solve(lhs, np.eye(6))
        qdot_task = jac_pinv @ task_velocity
        projector = np.eye(len(arm_idx)) - jac_pinv @ jac_arm
        qdot_posture = self.config.ik_posture_gain * (self.scene.config.q_init - q[arm_idx])
        qdot_arm = qdot_task + projector @ qdot_posture

        q_min = self.scene.model.jnt_range[: self.scene.model.njnt, 0]
        q_max = self.scene.model.jnt_range[: self.scene.model.njnt, 1]
        q_next = q[arm_idx] + dt * qdot_arm
        return np.clip(q_next, q_min[: len(arm_idx)], q_max[: len(arm_idx)])

    # ------------------------------------------------------------------ #
    def differential_ik_pose_step(
        self,
        q_seed: np.ndarray,
        target_pos: np.ndarray,
        target_rot: np.ndarray,
        dt: float,
        position_gain: float,
        orientation_gain: float,
        max_linear_speed: float,
        max_angular_speed: float,
    ) -> np.ndarray:
        self.ensure()
        pin = self.pin
        q = q_seed.copy()
        arm_idx = self.scene.ids.arm_qpos_idx

        pin.forwardKinematics(self.pin_model, self.pin_data, q)
        pin.updateFramePlacements(self.pin_model, self.pin_data)
        pos = np.asarray(self.pin_data.oMf[self.ee_frame_id].translation)
        rot = np.asarray(self.pin_data.oMf[self.ee_frame_id].rotation)

        linear_velocity = float(position_gain) * (np.asarray(target_pos, dtype=np.float64) - pos)
        linear_speed = np.linalg.norm(linear_velocity)
        if linear_speed > max_linear_speed:
            linear_velocity *= max_linear_speed / (linear_speed + 1e-12)

        ori_err = pin.log3(np.asarray(target_rot, dtype=np.float64) @ rot.T)
        angular_velocity = float(orientation_gain) * ori_err
        angular_speed = np.linalg.norm(angular_velocity)
        if angular_speed > max_angular_speed:
            angular_velocity *= max_angular_speed / (angular_speed + 1e-12)

        task_velocity = np.concatenate(
            [
                linear_velocity,
                self.config.ik_orientation_weight * angular_velocity,
            ]
        )

        jac_full = pin.computeFrameJacobian(
            self.pin_model,
            self.pin_data,
            q,
            self.ee_frame_id,
            pin.ReferenceFrame.LOCAL_WORLD_ALIGNED,
        )
        jac_arm = np.vstack(
            [
                jac_full[:3, arm_idx],
                self.config.ik_orientation_weight * jac_full[3:, arm_idx],
            ]
        )
        lhs = jac_arm @ jac_arm.T + self.config.ik_damping * np.eye(6)
        jac_pinv = jac_arm.T @ np.linalg.solve(lhs, np.eye(6))
        qdot_task = jac_pinv @ task_velocity
        projector = np.eye(len(arm_idx)) - jac_pinv @ jac_arm
        qdot_posture = self.config.ik_posture_gain * (self.scene.config.q_init - q[arm_idx])
        qdot_arm = qdot_task + projector @ qdot_posture

        q_arm_min, q_arm_max = self._arm_joint_limits()
        q_next = q[arm_idx] + dt * qdot_arm
        return np.clip(q_next, q_arm_min, q_arm_max)

    # ------------------------------------------------------------------ #
    def _arm_joint_limits(self) -> tuple[np.ndarray, np.ndarray]:
        q_min = self.scene.model.jnt_range[: self.scene.model.njnt, 0]
        q_max = self.scene.model.jnt_range[: self.scene.model.njnt, 1]
        n_arm = len(self.scene.ids.arm_qpos_idx)
        return q_min[:n_arm], q_max[:n_arm]

    # ------------------------------------------------------------------ #
    @staticmethod
    def _import_pinocchio():
        return _load_pinocchio()
