import mujoco
import mujoco.viewer
import numpy as np

from franka_env.config import ViewerConfig
from franka_env.env.markers import add_sphere_marker, draw_polyline
from franka_env.env.franka_scene import FrankaScene


# Translucent tints for the start / goal pose ghosts (RGBA).
GHOST_START_RGBA = (0.25, 0.55, 1.0, 0.45)
GHOST_GOAL_RGBA = (0.20, 0.90, 0.35, 0.50)
# Only group-2 geoms are the robot's visual meshes (group 3 = collision).
_VISUAL_GEOM_GROUP = 2
# mjvGeom fields copied verbatim from a MuJoCo-built scene so that mesh geoms keep
# the full render state the OpenGL renderer needs (orientation, material, mesh id).
_GEOM_COPY_FIELDS = (
    "type", "dataid", "objtype", "objid", "category", "matid", "texcoord",
    "segid", "size", "pos", "mat", "rgba", "emission", "specular", "shininess",
    "reflectance", "camdist", "modelrbound", "transparent",
)


def _copy_geom(dst, src) -> None:
    for field in _GEOM_COPY_FIELDS:
        try:
            value = getattr(src, field)
        except AttributeError:
            continue
        if hasattr(value, "__len__") and not isinstance(value, (str, bytes)):
            getattr(dst, field)[:] = value
        else:
            setattr(dst, field, value)


class ViewerOverlay:
    def __init__(self, scene: FrankaScene, config: ViewerConfig):
        self.scene = scene
        self.config = config
        self._pose_ghosts: list[tuple] = []

    def configure_camera(self, viewer) -> None:
        viewer.cam.azimuth = self.config.camera_azimuth
        viewer.cam.elevation = self.config.camera_elevation
        viewer.cam.distance = self.config.camera_distance
        viewer.cam.lookat[:] = self.config.camera_lookat

    def draw(self, viewer, planned_path=None, actual_trace=None, current_pos=None) -> None:
        user_scene = viewer.user_scn
        user_scene.ngeom = 0
        draw_polyline(
            user_scene,
            planned_path,
            line_rgba=[0.1, 0.9, 0.25, 0.65],
            point_rgba=[0.1, 1.0, 0.25, 0.85],
            point_size=self.config.path_marker_size,
            line_width=self.config.path_line_width,
        )
        draw_polyline(
            user_scene,
            actual_trace,
            line_rgba=[1.0, 0.75, 0.05, 0.8],
            point_rgba=[1.0, 0.85, 0.05, 0.9],
            point_size=self.config.trace_marker_size,
            line_width=self.config.trace_line_width,
            point_stride=self.config.trace_point_stride,
            max_points=self.config.trace_max_points,
        )
        if current_pos is None:
            current_pos = self.scene.ee_position()
        add_sphere_marker(user_scene, current_pos, 0.016, [1.0, 0.05, 0.05, 1.0])

    def prepare_pose_ghosts(
        self,
        start_q,
        goal_q,
        start_rgba=GHOST_START_RGBA,
        goal_rgba=GHOST_GOAL_RGBA,
    ) -> None:
        """Precompute translucent robot 'ghost' geoms for the start and goal configs.

        The poses are static for a trial, so MuJoCo builds each pose's visual geoms
        once here (via ``mjv_updateScene`` on a scratch MjData) and the fully
        initialised geoms are re-copied into the user scene every frame in
        ``draw_pose_ghosts``. Building through MuJoCo keeps the per-mesh render state
        (orientation, mesh id, material) the OpenGL renderer relies on.
        """
        self._pose_ghosts = [
            self._robot_ghost_scene(start_q, start_rgba),
            self._robot_ghost_scene(goal_q, goal_rgba),
        ]

    def _robot_ghost_scene(self, arm_q, rgba) -> tuple:
        model = self.scene.model
        data = mujoco.MjData(model)
        data.qpos[:] = self.scene.data.qpos
        data.qpos[self.scene.ids.arm_qpos_idx] = np.asarray(arm_q, dtype=np.float64)
        mujoco.mj_forward(model, data)

        scene = mujoco.MjvScene(model, 2 * model.ngeom + 100)
        mujoco.mjv_updateScene(
            model,
            data,
            mujoco.MjvOption(),
            None,
            mujoco.MjvCamera(),
            int(mujoco.mjtCatBit.mjCAT_ALL),
            scene,
        )
        return scene, np.asarray(rgba, dtype=np.float32)

    def draw_pose_ghosts(self, viewer, current_pos=None) -> None:
        user_scene = viewer.user_scn
        user_scene.ngeom = 0
        model = self.scene.model
        for ghost_scene, rgba in self._pose_ghosts:
            for i in range(ghost_scene.ngeom):
                src = ghost_scene.geoms[i]
                if int(src.objtype) != int(mujoco.mjtObj.mjOBJ_GEOM):
                    continue
                if int(model.geom_group[int(src.objid)]) != _VISUAL_GEOM_GROUP:
                    continue
                if user_scene.ngeom >= user_scene.maxgeom:
                    return
                dst = user_scene.geoms[user_scene.ngeom]
                _copy_geom(dst, src)
                dst.rgba[:] = rgba
                dst.category = int(mujoco.mjtCatBit.mjCAT_DECOR)
                user_scene.ngeom += 1


def launch_passive(scene: FrankaScene):
    return mujoco.viewer.launch_passive(scene.model, scene.data)
