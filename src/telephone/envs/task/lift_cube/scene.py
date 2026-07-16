"""MuJoCo scene ownership for LiftCube-v0."""

from __future__ import annotations

import os
from importlib import resources
from typing import Any

import numpy as np


class LiftCubeScene:
    def __init__(self, *, render_mode: str | None) -> None:
        if render_mode != "human":
            os.environ.setdefault("MUJOCO_GL", "egl")
        import mujoco

        scene_resource = resources.files("telephone.envs.task.lift_cube.assets").joinpath("scene.xml")
        with resources.as_file(scene_resource) as scene_path:
            self.model = mujoco.MjModel.from_xml_path(str(scene_path))
        self.data = mujoco.MjData(self.model)
        self.cube_joint_id = self._required_id(mujoco.mjtObj.mjOBJ_JOINT, "cube_freejoint")
        self.cube_qpos_address = int(self.model.jnt_qposadr[self.cube_joint_id])
        self.cube_body_id = self._required_id(mujoco.mjtObj.mjOBJ_BODY, "cube")
        self.success_site_id = self._required_id(mujoco.mjtObj.mjOBJ_SITE, "lift_success_height")

    def _required_id(self, object_type: Any, name: str) -> int:
        import mujoco

        object_id = int(mujoco.mj_name2id(self.model, object_type, name))
        if object_id < 0:
            raise ValueError(f"LiftCube scene is missing required object {name!r}.")
        return object_id

    def reset(self) -> None:
        import mujoco

        mujoco.mj_resetData(self.model, self.data)

    def set_cube_pose(self, position: np.ndarray) -> None:
        qpos = self.cube_qpos_address
        self.data.qpos[qpos : qpos + 3] = np.asarray(position, dtype=np.float64)
        self.data.qpos[qpos + 3 : qpos + 7] = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float64)

    def cube_position(self) -> np.ndarray:
        return self.data.xpos[self.cube_body_id].copy()

    @property
    def success_height_m(self) -> float:
        return float(self.model.site_pos[self.success_site_id, 2])

    def forward(self) -> None:
        import mujoco

        mujoco.mj_forward(self.model, self.data)
