"""Camera selection, posing and metadata shared by MuJoCo-backed environments.

Every MuJoCo task exposes the same camera surface to the phone and the dataset
writer, and the logic is identical apart from which camera IDs a task offers and
how far its cameras may be moved. Keeping one implementation here means a task
only declares those two things.

A host must provide ``scene`` (with ``model``, ``data`` and ``forward``),
``renderer``, ``_camera_ids``, ``observation_spec``, and the two class
attributes below.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from telephone.envs.base.camera import MAX_CAMERAS, CameraPose, CameraSpec
from telephone.errors import ConfigurationError


class MujocoCameraMixin:
    #: Selectable cameras, keyed by ID. Set by the task.
    camera_option_by_id: dict[str, Any] = {}
    #: Human-readable task name used in error messages.
    camera_owner_name: str = "environment"
    #: Bounds a camera may be moved within, as ``(min, max)`` per world axis.
    camera_position_bounds: tuple[tuple[float, float], ...] = (
        (-2.0, 2.0),
        (-2.0, 2.0),
        (0.05, 2.5),
    )

    def camera_ids(self) -> tuple[str, ...]:
        return self._camera_ids

    def configure_cameras(self, camera_ids: tuple[str, ...]) -> None:
        self._ensure_open()
        requested = tuple(camera_ids)
        if len(requested) > MAX_CAMERAS:
            raise ConfigurationError(f"At most {MAX_CAMERAS} cameras may be selected.")
        if len(set(requested)) != len(requested):
            raise ConfigurationError("Camera IDs must be unique.")
        unknown = sorted(set(requested) - set(self.camera_option_by_id))
        if unknown:
            raise ConfigurationError(f"Unsupported {self.camera_owner_name} cameras: {unknown}.")
        self._camera_ids = requested
        self.observation_spec = (self.state_option,) + tuple(
            self.camera_option_by_id[camera_id] for camera_id in requested
        )

    def get_camera_pose(self, camera_id: str) -> CameraPose:
        self._ensure_open()
        camera_index = self._camera_index(camera_id)
        position = self.scene.model.cam_pos[camera_index].copy()
        quaternion_wxyz = self.scene.model.cam_quat[camera_index].copy()
        return CameraPose(
            position_world_m=position,
            quaternion_world_xyzw=quaternion_wxyz[[1, 2, 3, 0]],
        )

    def set_camera_pose(self, camera_id: str, pose: CameraPose) -> None:
        self._ensure_open()
        if not isinstance(pose, CameraPose):
            raise ConfigurationError("camera pose must be a CameraPose value.")
        position = pose.position_world_m
        bounds = self.camera_position_bounds
        if any(not low <= position[axis] <= high for axis, (low, high) in enumerate(bounds)):
            limits = ", ".join(
                f"{name} [{low}, {high}]"
                for name, (low, high) in zip("xyz", bounds, strict=True)
            )
            raise ConfigurationError(
                f"{self.camera_owner_name} camera position must remain within {limits} m."
            )
        camera_index = self._camera_index(camera_id)
        self.scene.model.cam_pos[camera_index] = position
        xyzw = pose.quaternion_world_xyzw
        self.scene.model.cam_quat[camera_index] = xyzw[[3, 0, 1, 2]]
        self.scene.forward()

    def set_camera_setup_marker(self, pose: CameraPose | None = None) -> None:
        self._ensure_open()
        alpha = 0.0 if pose is None else 1.0
        for geom_id in self._camera_marker_geom_ids:
            self.scene.model.geom_rgba[geom_id, 3] = alpha
        if pose is not None:
            self.scene.data.mocap_pos[self._camera_marker_mocap_id] = pose.position_world_m
            xyzw = pose.quaternion_world_xyzw
            self.scene.data.mocap_quat[self._camera_marker_mocap_id] = xyzw[[3, 0, 1, 2]]
        self.scene.forward()

    def camera_frame(self, camera_id: str) -> np.ndarray:
        self._camera_index(camera_id)
        return self.renderer.camera_frame(camera_id)

    def camera_setup_overview_frame(self) -> np.ndarray:
        self._ensure_open()
        return self.renderer.camera_frame("camera_setup_overview")

    def latest_camera_frames(self) -> dict[str, np.ndarray]:
        frames = self.renderer.latest_camera_frames()
        return {camera_id: frames[camera_id] for camera_id in self._camera_ids if camera_id in frames}

    def _resolve_camera_marker(self) -> None:
        """Cache the mocap marker the camera setup flow moves around the scene."""
        import mujoco

        marker_body_id = int(
            mujoco.mj_name2id(self.scene.model, mujoco.mjtObj.mjOBJ_BODY, "camera_setup_marker")
        )
        if marker_body_id < 0:
            raise ConfigurationError(
                f"{self.camera_owner_name} scene is missing the camera_setup_marker body."
            )
        self._camera_marker_mocap_id = int(self.scene.model.body_mocapid[marker_body_id])
        self._camera_marker_geom_ids = tuple(
            int(mujoco.mj_name2id(self.scene.model, mujoco.mjtObj.mjOBJ_GEOM, name))
            for name in ("camera_setup_marker_sphere", "camera_setup_marker_direction")
        )

    def _camera_index(self, camera_id: str) -> int:
        if camera_id not in self.camera_option_by_id:
            raise ConfigurationError(
                f"Unsupported {self.camera_owner_name} camera {camera_id!r}."
            )
        import mujoco

        camera_index = int(
            mujoco.mj_name2id(self.scene.model, mujoco.mjtObj.mjOBJ_CAMERA, camera_id)
        )
        if camera_index < 0:
            raise ConfigurationError(
                f"{self.camera_owner_name} scene is missing camera {camera_id!r}."
            )
        return camera_index

    def _camera_metadata(self, camera_id: str) -> dict[str, Any]:
        camera_index = self._camera_index(camera_id)
        self.scene.forward()
        camera_position = self.scene.data.cam_xpos[camera_index].copy()
        camera_rotation = self.scene.data.cam_xmat[camera_index].reshape(3, 3).copy()
        vertical_fov_degrees = float(self.scene.model.cam_fovy[camera_index])
        focal_length_pixels = float(
            0.5 * self.renderer.height / np.tan(0.5 * np.deg2rad(vertical_fov_degrees))
        )
        pose = self.get_camera_pose(camera_id)
        spec = CameraSpec(
            id=camera_id,
            observation_key=self.camera_option_by_id[camera_id].dataset_key,
            width=self.renderer.width,
            height=self.renderer.height,
            vertical_fov_degrees=vertical_fov_degrees,
        )
        return {
            "id": spec.id,
            "name": spec.id,
            "observation_key": spec.observation_key,
            "height": spec.height,
            "width": spec.width,
            "layout": "HWC",
            "color": "RGB",
            "position_world_m": camera_position.tolist(),
            "quaternion_world_xyzw": pose.quaternion_world_xyzw.tolist(),
            "rotation_world_from_camera": camera_rotation.tolist(),
            "vertical_fov_degrees": spec.vertical_fov_degrees,
            "intrinsics": {
                "fx": focal_length_pixels,
                "fy": focal_length_pixels,
                "cx": (spec.width - 1) / 2.0,
                "cy": (spec.height - 1) / 2.0,
            },
        }
