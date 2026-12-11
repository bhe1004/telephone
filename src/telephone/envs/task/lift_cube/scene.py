"""MuJoCo scene ownership for LiftCube-v0."""

from __future__ import annotations

import os
from typing import Any

import numpy as np

from telephone.envs.task.lift_cube.layout import LiftCubeLayout, SceneCamera
from telephone.robots.models import RobotModel, attach_robot


def _vector(values: tuple[float, ...]) -> str:
    return " ".join(f"{float(value):.6g}" for value in values)


def _camera(name: str, camera: SceneCamera) -> str:
    return f'<camera name="{name}" pos="{_vector(camera.pos)}" xyaxes="{_vector(camera.xyaxes)}"/>'


def scene_xml(layout: LiftCubeLayout) -> str:
    """The robot-free LiftCube world for ``layout``; the robot mounts at the origin."""
    table_half_height = (layout.table_top_z - layout.floor_z) / 2.0
    table_center_z = layout.floor_z + table_half_height
    cx, cy = layout.table_center
    hx, hy = layout.table_half_size
    cube = layout.cube_half_size
    sx, sy = layout.spawn_center
    cameras = "\n    ".join(_camera(name, camera) for name, camera in layout.cameras.items())
    extent = max(1.2, 3.0 * max(hx, hy))
    return f"""
<mujoco model="telephone_lift_cube">
  <compiler angle="radian"/>
  <option timestep="0.0016666666666666668" integrator="implicitfast" gravity="0 0 -9.81"/>
  <statistic center="{_vector((cx, cy, layout.table_top_z))}" extent="{extent:.6g}"/>

  <visual>
    <headlight diffuse="0.6 0.6 0.6" ambient="0.35 0.35 0.35" specular="0.1 0.1 0.1"/>
    <global azimuth="135" elevation="-22"/>
  </visual>

  <asset>
    <texture type="skybox" builtin="gradient" rgb1="0.35 0.45 0.6" rgb2="0.05 0.07 0.1"
             width="512" height="3072"/>
    <texture type="2d" name="floor_texture" builtin="checker" mark="edge"
             rgb1="0.22 0.24 0.28" rgb2="0.12 0.14 0.17" markrgb="0.7 0.7 0.7"
             width="300" height="300"/>
    <material name="floor_material" texture="floor_texture" texuniform="true" texrepeat="5 5"/>
    <material name="table_material" rgba="0.32 0.22 0.14 1"/>
    <material name="cube_material" rgba="0.1 0.55 0.95 1"/>
  </asset>

  <worldbody>
    <light name="key_light" pos="0.3 -0.4 1.5" dir="0.1 0.2 -1" directional="true"/>
    <light name="fill_light" pos="0.8 0.6 1.0" dir="-0.4 -0.3 -1" directional="true"/>
    {cameras}
    <body name="camera_setup_marker" mocap="true" pos="0 0 -10">
      <geom name="camera_setup_marker_sphere" type="sphere" size="0.025"
            contype="0" conaffinity="0" rgba="1 0.05 0.05 0"/>
      <geom name="camera_setup_marker_direction" type="cylinder" size="0.006 0.08"
            pos="0 0 -0.08" contype="0" conaffinity="0" rgba="1 0.25 0.1 0"/>
    </body>
    <geom name="floor" type="plane" size="0 0 0.05" pos="0 0 {layout.floor_z:.6g}"
          material="floor_material"/>
    <frame name="robot_mount"/>

    <body name="table" pos="{_vector((cx, cy, table_center_z))}">
      <geom name="table_collision" type="box" size="{_vector((hx, hy, table_half_height))}"
            material="table_material" friction="1.0 0.01 0.001"/>
    </body>

    <body name="cube" pos="{_vector((sx, sy, layout.cube_rest_z))}">
      <freejoint name="cube_freejoint"/>
      <geom name="cube_collision" type="box" size="{_vector((cube, cube, cube))}"
            mass="{layout.cube_mass_kg:.6g}" material="cube_material"
            friction="1.2 0.01 0.001" solref="0.01 1"/>
    </body>

    <site name="lift_success_height" pos="{_vector((sx, sy, layout.success_z))}" type="sphere"
          size="0.008" rgba="0.2 1 0.3 0.55" group="4"/>
  </worldbody>
</mujoco>
"""


def build_scene_model(layout: LiftCubeLayout, robot: RobotModel) -> Any:
    """Compile the LiftCube world with ``robot`` attached at its mount."""
    import mujoco

    spec = mujoco.MjSpec.from_string(scene_xml(layout))
    attach_robot(spec, robot, frame=spec.frame("robot_mount"))
    return spec.compile()


class LiftCubeScene:
    def __init__(self, *, render_mode: str | None, layout: LiftCubeLayout, robot: RobotModel) -> None:
        if render_mode != "human":
            os.environ.setdefault("MUJOCO_GL", "egl")
        import mujoco

        self.layout = layout
        self.model = build_scene_model(layout, robot)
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
