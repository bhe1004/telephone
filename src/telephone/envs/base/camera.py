"""Environment-owned camera configuration shared by preview and datasets."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

MAX_CAMERAS = 3


@dataclass(frozen=True)
class CameraPose:
    """A world-frame camera pose using Telephone's public XYZW quaternion order."""

    position_world_m: np.ndarray
    quaternion_world_xyzw: np.ndarray

    def __post_init__(self) -> None:
        position = np.asarray(self.position_world_m, dtype=np.float64)
        quaternion = np.asarray(self.quaternion_world_xyzw, dtype=np.float64)
        if position.shape != (3,) or not np.all(np.isfinite(position)):
            raise ValueError("Camera position must contain three finite world-frame values.")
        if quaternion.shape != (4,) or not np.all(np.isfinite(quaternion)):
            raise ValueError("Camera quaternion must contain four finite XYZW values.")
        norm = float(np.linalg.norm(quaternion))
        if norm < 1e-12:
            raise ValueError("Camera quaternion norm must be non-zero.")
        object.__setattr__(self, "position_world_m", position.copy())
        object.__setattr__(self, "quaternion_world_xyzw", (quaternion / norm).copy())


@dataclass(frozen=True)
class CameraSpec:
    id: str
    observation_key: str
    width: int
    height: int
    vertical_fov_degrees: float

    def __post_init__(self) -> None:
        if not self.id or not self.observation_key:
            raise ValueError("Camera ID and observation key must be non-empty.")
        if self.width <= 0 or self.height <= 0:
            raise ValueError("Camera dimensions must be positive.")
        if not 0.0 < self.vertical_fov_degrees < 180.0:
            raise ValueError("Camera vertical field of view must be within (0, 180) degrees.")
