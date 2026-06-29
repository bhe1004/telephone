from __future__ import annotations

import time

import numpy as np


TARGET_PATH_MAX_POINTS = 10


class TeleopPoseController:
    def __init__(
        self,
        scene,
        kinematics,
        joint_controller,
        teleop_state,
        teleop_config,
        control_rate: float,
        viewer_speed: float,
        overlay=None,
    ):
        self.scene = scene
        self.kinematics = kinematics
        self.joint_controller = joint_controller
        self.teleop_state = teleop_state
        self.config = teleop_config
        self.overlay = overlay

        self.arm_idx = self.scene.ids.arm_qpos_idx
        self.control_rate = float(control_rate)
        self.viewer_speed = float(viewer_speed)
        self.dt = 1.0 / self.control_rate
        self.sim_dt = self.scene.model.opt.timestep
        self.sim_substeps = max(1, int(round(self.dt / self.sim_dt)))
        self.q_ref = self.scene.data.qpos[self.arm_idx].copy()
        self._ee_path: list[np.ndarray] = []
        self._ee_trace: list[np.ndarray] = []
        self._last_log_t = 0.0

    def reset(self) -> None:
        self.scene.reset()
        self.kinematics.ensure()
        self.q_ref = self.scene.data.qpos[self.arm_idx].copy()
        current_pos = self.scene.ee_position()
        self.scene.set_target_position(current_pos)
        self._ee_path = [current_pos.copy()]
        self._ee_trace = [current_pos.copy()]

    def step(self, viewer=None) -> None:
        if self.teleop_state.consume_calibration_request():
            self._calibrate_to_current_ee()

        target = self.teleop_state.target_pose()
        if target is not None:
            self.scene.set_target_position(target.position)
            q_seed = self.scene.data.qpos.copy()
            q_seed[self.arm_idx] = self.q_ref
            self.q_ref = self.kinematics.differential_ik_pose_step(
                q_seed=q_seed,
                target_pos=target.position,
                target_rot=target.rotation,
                dt=self.dt,
                position_gain=self.config.position_gain,
                orientation_gain=self.config.orientation_gain,
                max_linear_speed=self.config.max_linear_speed,
                max_angular_speed=self.config.max_angular_speed,
            )
            self._ee_path.append(target.position.copy())
            if len(self._ee_path) > TARGET_PATH_MAX_POINTS:
                self._ee_path = self._ee_path[-TARGET_PATH_MAX_POINTS:]

        self._simulate(viewer)
        self._log_status()

    def _calibrate_to_current_ee(self) -> None:
        self.q_ref = self.scene.data.qpos[self.arm_idx].copy()
        ee_pos = self.scene.ee_position()
        ee_rot = self.scene.ee_rotation()
        self.teleop_state.calibrate(ee_pos, ee_rot)
        self.scene.set_target_position(ee_pos)
        self._ee_path = [ee_pos.copy()]
        self._ee_trace = [ee_pos.copy()]
        print(f"Teleop calibrated at EE pos={np.round(ee_pos, 4)}")

    def _simulate(self, viewer) -> None:
        for _ in range(self.sim_substeps):
            if viewer is not None and not viewer.is_running():
                break
            step_t0 = time.time()
            self.joint_controller.apply(self.q_ref)
            self.scene.step()
            self._ee_trace.append(self.scene.ee_position())
            if viewer is not None:
                self._render(viewer)
                viewer.sync()
                speed = max(self.viewer_speed, 1e-6)
                remain = self.sim_dt / speed - (time.time() - step_t0)
                if remain > 0:
                    time.sleep(remain)

    def _render(self, viewer) -> None:
        if self.overlay is None:
            return
        self.overlay.draw(
            viewer,
            planned_path=np.asarray(self._ee_path),
            actual_trace=self._ee_trace,
            current_pos=self.scene.ee_position(),
        )

    def _log_status(self) -> None:
        now = time.time()
        if now - self._last_log_t < 1.0:
            return
        self._last_log_t = now
        status = self.teleop_state.status()
        target_pos = status["target_pos"]
        if target_pos is None:
            print("Teleop waiting for phone calibration")
        else:
            ee_pos = self.scene.ee_position()
            pos_err = float(np.linalg.norm(target_pos - ee_pos))
            extras = []
            if status.get("acc_source") is not None:
                extras.append(f"acc_source={status['acc_source']}")
            if status.get("vel") is not None:
                extras.append(f"vel={np.round(status['vel'], 3)}")
            if "tracking" in status:
                extras.append(f"tracking={status['tracking']}")
            print(
                f"target_pos={np.round(target_pos, 4)}  "
                f"ee_pos={np.round(ee_pos, 4)}  "
                f"err={pos_err:.3f}m  "
                f"engaged={status.get('engaged')}  "
                + "  ".join(extras)
            )
