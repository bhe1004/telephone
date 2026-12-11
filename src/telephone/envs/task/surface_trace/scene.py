"""MuJoCo scene ownership for SurfaceTrace-v0."""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from importlib import resources
from typing import Any

import numpy as np


@dataclass(frozen=True)
class SurfaceProfile:
    """A doubly undulating panel: the elevation waves along both panel axes.

    A ridge that only waves along one axis leaves every path perpendicular to it
    flat, so the operator could pick a direction that needs no force regulation.
    Summing a wave on each axis makes the height change along any straight path,
    which is what keeps the task about holding a force rather than about holding
    a height the operator has already learned.

    The two waves are summed rather than multiplied because a product vanishes
    along its nodal lines, which would leave exactly the flat paths the design is
    trying to avoid.
    """

    amplitude_m: float = 0.018
    cycles_x: float = 4.5
    cycles_y: float = 3.0

    def __post_init__(self) -> None:
        if not math.isfinite(self.amplitude_m) or self.amplitude_m <= 0.0:
            raise ValueError("amplitude_m must be finite and positive.")
        for name in ("cycles_x", "cycles_y"):
            value = float(getattr(self, name))
            if not math.isfinite(value) or value <= 0.0:
                raise ValueError(f"{name} must be finite and positive.")

    def normalized_elevation(
        self,
        u: np.ndarray,
        v: np.ndarray,
        *,
        elevation_scale_m: float,
    ) -> np.ndarray:
        """Elevation in [0, 1] across the panel, which is how MuJoCo stores it.

        ``u`` runs along the panel's x axis and ``v`` along its y axis, both in
        [0, 1]. The height field can only express fractions of its own elevation
        range, so the requested amplitude is expressed against that range and
        centred in it; peak-to-peak travel is therefore ``2 * amplitude_m``.
        """
        scale = float(elevation_scale_m)
        if not math.isfinite(scale) or scale <= 0.0:
            raise ValueError("elevation_scale_m must be finite and positive.")
        fraction = self.amplitude_m / scale
        if fraction > 1.0:
            raise ValueError(
                f"amplitude_m {self.amplitude_m} m exceeds the panel's {scale} m elevation range."
            )
        wave = 0.5 * (
            np.sin(2.0 * np.pi * self.cycles_x * np.asarray(u, dtype=np.float64))
            + np.sin(2.0 * np.pi * self.cycles_y * np.asarray(v, dtype=np.float64))
        )
        return 0.5 + 0.5 * fraction * wave


#: Trace paths in normalized panel coordinates, ``(u, v)`` with the origin at the
#: panel's near-right corner. Varying the path is what varies the height profile
#: the operator meets, so trials differ without the panel ever changing.
TRACE_PATHS: dict[str, tuple[tuple[float, float], ...]] = {
    "axial": ((0.05, 0.50), (0.95, 0.50)),
    "diagonal": ((0.05, 0.15), (0.95, 0.85)),
    "lateral": ((0.50, 0.08), (0.50, 0.92)),
    "zigzag": ((0.05, 0.25), (0.35, 0.75), (0.65, 0.25), (0.95, 0.75)),
}


class SurfaceTraceScene:
    def __init__(
        self,
        *,
        render_mode: str | None,
        profile: SurfaceProfile | None = None,
        path: str = "axial",
    ) -> None:
        if render_mode != "human":
            os.environ.setdefault("MUJOCO_GL", "egl")
        import mujoco

        self.profile = SurfaceProfile() if profile is None else profile
        if path not in TRACE_PATHS:
            raise ValueError(f"Unknown trace path {path!r}; choose from {sorted(TRACE_PATHS)}.")
        self.path = path
        scene_resource = resources.files("telephone.envs.task.surface_trace.assets").joinpath("scene.xml")
        with resources.as_file(scene_resource) as scene_path:
            self.model = mujoco.MjModel.from_xml_path(str(scene_path))
        self.data = mujoco.MjData(self.model)

        self.panel_body_id = self._required_id(mujoco.mjtObj.mjOBJ_BODY, "panel")
        self.panel_geom_id = self._required_id(mujoco.mjtObj.mjOBJ_GEOM, "panel_surface")
        self.force_sensor_id = self._required_id(mujoco.mjtObj.mjOBJ_SENSOR, "panel_force")
        self.torque_sensor_id = self._required_id(mujoco.mjtObj.mjOBJ_SENSOR, "panel_torque")
        self.start_site_id = self._required_id(mujoco.mjtObj.mjOBJ_SITE, "trace_start")
        self.goal_site_id = self._required_id(mujoco.mjtObj.mjOBJ_SITE, "trace_goal")
        self.stylus_body_id = self._required_id(mujoco.mjtObj.mjOBJ_BODY, "stylus")
        self.stylus_tip_geom_id = self._required_id(mujoco.mjtObj.mjOBJ_GEOM, "stylus_tip")
        self.stylus_weld_id = self._required_id(mujoco.mjtObj.mjOBJ_EQUALITY, "stylus_weld")
        stylus_joint_id = self._required_id(mujoco.mjtObj.mjOBJ_JOINT, "stylus_freejoint")
        self._stylus_qpos_address = int(self.model.jnt_qposadr[stylus_joint_id])
        self._stylus_dof_address = int(self.model.jnt_dofadr[stylus_joint_id])
        self._weld_offset = np.asarray(self.model.eq_data[self.stylus_weld_id][3:6], dtype=np.float64)
        # The weld already names the body the tool hangs from, so the scene does
        # not need the robot to tell it which link that is.
        self.flange_body_id = int(self.model.eq_obj1id[self.stylus_weld_id])

        self.hfield_id = int(self.model.geom_dataid[self.panel_geom_id])
        self._force_address = int(self.model.sensor_adr[self.force_sensor_id])
        self._torque_address = int(self.model.sensor_adr[self.torque_sensor_id])
        self._tare_force = np.zeros(3, dtype=np.float64)
        self._tare_torque = np.zeros(3, dtype=np.float64)
        self.write_profile()

    def _required_id(self, object_type: Any, name: str) -> int:
        import mujoco

        object_id = int(mujoco.mj_name2id(self.model, object_type, name))
        if object_id < 0:
            raise ValueError(f"SurfaceTrace scene is missing required object {name!r}.")
        return object_id

    @property
    def panel_position(self) -> np.ndarray:
        return self.model.body_pos[self.panel_body_id].copy()

    @property
    def panel_half_extent(self) -> tuple[float, float]:
        size = self.model.hfield_size[self.hfield_id]
        return float(size[0]), float(size[1])

    @property
    def elevation_scale_m(self) -> float:
        return float(self.model.hfield_size[self.hfield_id][2])

    def write_profile(self) -> None:
        """Fill the height field and move the waypoints onto the current path."""
        rows = int(self.model.hfield_nrow[self.hfield_id])
        columns = int(self.model.hfield_ncol[self.hfield_id])
        # Height-field data is row-major with columns along x and rows along y.
        u, v = np.meshgrid(np.linspace(0.0, 1.0, columns), np.linspace(0.0, 1.0, rows))
        elevation = self.profile.normalized_elevation(
            u, v, elevation_scale_m=self.elevation_scale_m
        )
        self.model.hfield_data[:] = elevation.reshape(-1).astype(np.float32)
        for site_id, fraction in ((self.start_site_id, 0.0), (self.goal_site_id, 1.0)):
            self.model.site_pos[site_id] = self.path_point(fraction)

    def _path_uv(self, fraction: float) -> tuple[float, float]:
        """Walk the current path's waypoints at constant fraction of total length."""
        value = float(fraction)
        if not math.isfinite(value) or not 0.0 <= value <= 1.0:
            raise ValueError("fraction must be finite and within [0, 1].")
        waypoints = np.asarray(TRACE_PATHS[self.path], dtype=np.float64)
        segments = np.linalg.norm(np.diff(waypoints, axis=0), axis=1)
        travelled = value * float(segments.sum())
        for index, length in enumerate(segments):
            if travelled <= length or index == len(segments) - 1:
                ratio = 0.0 if length == 0.0 else min(1.0, travelled / length)
                point = waypoints[index] + ratio * (waypoints[index + 1] - waypoints[index])
                return float(point[0]), float(point[1])
            travelled -= length
        raise AssertionError("unreachable")  # pragma: no cover

    def path_point(self, fraction: float) -> np.ndarray:
        """World position on the panel surface, ``fraction`` along the trace path."""
        u, v = self._path_uv(fraction)
        half_x, half_y = self.panel_half_extent
        panel = self.panel_position
        elevation = float(
            self.profile.normalized_elevation(
                np.array([u]), np.array([v]), elevation_scale_m=self.elevation_scale_m
            )[0]
        )
        return np.array(
            [
                panel[0] + (2.0 * u - 1.0) * half_x,
                panel[1] + (2.0 * v - 1.0) * half_y,
                panel[2] + elevation * self.elevation_scale_m,
            ],
            dtype=np.float64,
        )

    def start_position(self) -> np.ndarray:
        return self.model.site_pos[self.start_site_id].copy()

    def goal_position(self) -> np.ndarray:
        return self.model.site_pos[self.goal_site_id].copy()

    @property
    def weld_offset_m(self) -> np.ndarray:
        return self._weld_offset.copy()

    def place_stylus(self) -> None:
        """Snap the welded tool onto the flange instead of letting it swing in.

        The weld is a constraint, not a joint, so a reset drops the stylus at its
        XML pose and it would spend the first tenths of a second flying to the
        hand. Seeding the pose keeps every episode's first frames usable.
        """
        hand_position = np.asarray(self.data.xpos[self.flange_body_id], dtype=np.float64)
        hand_rotation = np.asarray(self.data.xmat[self.flange_body_id], dtype=np.float64).reshape(3, 3)
        hand_quaternion = np.asarray(self.data.xquat[self.flange_body_id], dtype=np.float64)
        address = self._stylus_qpos_address
        self.data.qpos[address : address + 3] = hand_position + hand_rotation @ self._weld_offset
        self.data.qpos[address + 3 : address + 7] = hand_quaternion
        dof = self._stylus_dof_address
        self.data.qvel[dof : dof + 6] = 0.0

    def tool_tip_position(self) -> np.ndarray:
        """World position of the stylus tip, which is the point that traces."""
        return np.asarray(self.data.geom_xpos[self.stylus_tip_geom_id], dtype=np.float64).copy()

    def tare(self) -> None:
        """Record the unloaded panel reading so contact force reads from zero.

        The sensor reports everything the panel transmits to the world, which
        includes the panel's own weight. Real force plates are zeroed the same way.
        """
        self._tare_force = self._raw_force().copy()
        self._tare_torque = self._raw_torque().copy()

    def _raw_force(self) -> np.ndarray:
        return np.asarray(self.data.sensordata[self._force_address : self._force_address + 3])

    def _raw_torque(self) -> np.ndarray:
        return np.asarray(self.data.sensordata[self._torque_address : self._torque_address + 3])

    def contact_wrench(self) -> tuple[np.ndarray, np.ndarray]:
        """Tared force and torque the tool is applying to the panel."""
        return self._raw_force() - self._tare_force, self._raw_torque() - self._tare_torque

    def reset(self) -> None:
        import mujoco

        mujoco.mj_resetData(self.model, self.data)
        self.write_profile()

    def forward(self) -> None:
        import mujoco

        mujoco.mj_forward(self.model, self.data)
