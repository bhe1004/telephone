import numpy as np

from franka_env.config import ControlConfig
from franka_env.env.franka_scene import FrankaScene


class JointPDController:
    """Converts joint position targets to MuJoCo motor torques."""

    def __init__(self, scene: FrankaScene, config: ControlConfig):
        self.scene = scene
        self.config = config

    def torque(self, q_des: np.ndarray, data=None) -> np.ndarray:
        data = self.scene.data if data is None else data
        ids = self.scene.ids
        q = data.qpos[ids.arm_qpos_idx]
        dq = data.qvel[ids.arm_dof_idx]
        bias = data.qfrc_bias[ids.arm_dof_idx]
        tau = self.config.kp * (q_des - q) - self.config.kd * dq + bias
        return np.clip(tau, -self.config.tau_max, self.config.tau_max)

    def apply(self, q_des: np.ndarray, data=None) -> None:
        data = self.scene.data if data is None else data
        data.ctrl[: self.scene.ids.n_arm] = self.torque(q_des, data)

