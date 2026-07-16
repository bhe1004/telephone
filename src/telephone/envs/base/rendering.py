"""Lazy MuJoCo human/offscreen rendering shared by tasks."""

from __future__ import annotations

from collections.abc import Iterable
from threading import RLock
from typing import Any

import numpy as np

from telephone.envs.base.validation import validate_render_mode
from telephone.errors import EnvironmentLifecycleError


class RendererManager:
    def __init__(
        self,
        model: Any,
        data: Any,
        *,
        render_mode: str | None,
        camera_name: str,
        width: int,
        height: int,
    ) -> None:
        self.model = model
        self.data = data
        self.render_mode = validate_render_mode(render_mode)
        self.camera_name = camera_name
        self.width = int(width)
        self.height = int(height)
        if self.width <= 0 or self.height <= 0:
            raise ValueError("Render width and height must be positive.")
        self._offscreen = None
        self._viewer = None
        self._closed = False
        self._frame_lock = RLock()
        self._latest_frames: dict[str, np.ndarray] = {}

    def camera_frame(self, camera_name: str | None = None) -> np.ndarray:
        self._ensure_open()
        selected_camera = self.camera_name if camera_name is None else camera_name
        if self._offscreen is None:
            import mujoco

            self._offscreen = mujoco.Renderer(
                self.model,
                height=self.height,
                width=self.width,
            )
        self._offscreen.update_scene(self.data, camera=selected_camera)
        frame = np.asarray(self._offscreen.render()).copy()
        if frame.shape != (self.height, self.width, 3) or frame.dtype != np.uint8:
            raise RuntimeError(
                f"MuJoCo camera returned shape={frame.shape}, dtype={frame.dtype}; "
                f"expected {(self.height, self.width, 3)} uint8."
            )
        with self._frame_lock:
            self._latest_frames[selected_camera] = frame
        return frame.copy()

    def camera_frames(self, camera_names: Iterable[str]) -> dict[str, np.ndarray]:
        return {camera_name: self.camera_frame(camera_name) for camera_name in camera_names}

    def latest_camera_frames(self) -> dict[str, np.ndarray]:
        """Return copied frames without touching MuJoCo or its thread-affine GL context."""
        with self._frame_lock:
            return {name: frame.copy() for name, frame in self._latest_frames.items()}

    def render(self) -> np.ndarray | None:
        self._ensure_open()
        if self.render_mode is None:
            return None
        if self.render_mode == "rgb_array":
            return self.camera_frame()
        if self._viewer is None:
            import mujoco.viewer

            self._viewer = mujoco.viewer.launch_passive(self.model, self.data)
        if self._viewer.is_running():
            self._viewer.sync()
        return None

    @property
    def viewer_running(self) -> bool:
        if self._viewer is None:
            return self.render_mode != "human"
        return bool(self._viewer.is_running())

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.close_viewer()
        self.release_offscreen()

    def close_viewer(self) -> None:
        if self._viewer is not None:
            self._viewer.close()
            self._viewer = None

    def release_offscreen(self) -> None:
        """Close the EGL/OSMesa context on the thread that currently owns it."""
        if self._offscreen is not None:
            self._offscreen.close()
            self._offscreen = None

    def _ensure_open(self) -> None:
        if self._closed:
            raise EnvironmentLifecycleError("Renderer is closed.")
