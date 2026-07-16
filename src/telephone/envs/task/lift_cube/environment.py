"""LiftCube-v0 Telephone environment."""

from __future__ import annotations

from typing import Any

import numpy as np

from telephone.control.cartesian_controller import CartesianController
from telephone.envs.base.camera import MAX_CAMERAS, CameraPose, CameraSpec
from telephone.envs.base.environment import Observation, StepResult, TelephoneEnvironment
from telephone.envs.base.observation import select_observations, validate_observation
from telephone.envs.base.rendering import RendererManager
from telephone.envs.base.specs import ActionSpec
from telephone.envs.base.validation import validate_action, validate_render_mode
from telephone.envs.task.lift_cube.observations import (
    CAMERA_OPTION_BY_ID,
    LIFT_CUBE_OBSERVATIONS,
    STATE_OPTION,
    STATE_SCHEMA,
    build_robot_state,
)
from telephone.envs.task.lift_cube.scene import LiftCubeScene
from telephone.errors import ConfigurationError, EnvironmentLifecycleError
from telephone.haptics.contact import MujocoContactMonitor
from telephone.haptics.state import ContactForces
from telephone.robots.registry import RobotRegistry


class LiftCubeEnvironment(TelephoneEnvironment):
    environment_id = "LiftCube-v0"
    action_spec = ActionSpec()

    def __init__(
        self,
        *,
        robot_id: str,
        robot_registry: RobotRegistry,
        observations: list[str] | tuple[str, ...] | None = None,
        render_mode: str | None = None,
        max_episode_steps: int | None = 250,
        terminate_on_success: bool = True,
    ) -> None:
        super().__init__()
        self.robot_id = robot_id
        self.render_mode = validate_render_mode(render_mode)
        if max_episode_steps is None:
            self.max_episode_steps = None
        elif isinstance(max_episode_steps, bool) or not isinstance(max_episode_steps, int):
            raise ConfigurationError("max_episode_steps must be a positive integer or None.")
        elif max_episode_steps <= 0:
            raise ConfigurationError("max_episode_steps must be positive.")
        else:
            self.max_episode_steps = max_episode_steps
        if not isinstance(terminate_on_success, bool):
            raise ConfigurationError("terminate_on_success must be a boolean.")
        self.terminate_on_success = terminate_on_success
        self.observation_spec = select_observations(LIFT_CUBE_OBSERVATIONS, observations)
        self.scene = LiftCubeScene(render_mode=self.render_mode)
        self.robot = robot_registry.create(robot_id, model=self.scene.model, data=self.scene.data)
        geometry = self.robot.contact_geometry
        self.contact_monitor = MujocoContactMonitor(
            model=self.scene.model,
            data=self.scene.data,
            robot_base_body_id=geometry.robot_base_body_id,
            left_finger_body_id=geometry.left_finger_body_id,
            right_finger_body_id=geometry.right_finger_body_id,
            graspable_body_ids={self.scene.cube_body_id},
        )
        self.controller = CartesianController(self.robot)
        self.renderer = RendererManager(
            self.scene.model,
            self.scene.data,
            render_mode=self.render_mode,
            camera_name="front",
            width=256,
            height=256,
        )
        self._camera_ids = tuple(
            option.id for option in self.observation_spec if option.id in CAMERA_OPTION_BY_ID
        )
        import mujoco

        marker_body_id = int(
            mujoco.mj_name2id(self.scene.model, mujoco.mjtObj.mjOBJ_BODY, "camera_setup_marker")
        )
        self._camera_marker_mocap_id = int(self.scene.model.body_mocapid[marker_body_id])
        self._camera_marker_geom_ids = tuple(
            int(mujoco.mj_name2id(self.scene.model, mujoco.mjtObj.mjOBJ_GEOM, name))
            for name in ("camera_setup_marker_sphere", "camera_setup_marker_direction")
        )
        self._episode_steps = 0
        self._episode_index = -1
        self._cube_initial_position = np.zeros(3, dtype=np.float64)
        self._contact_forces = ContactForces()

    def reset(
        self,
        *,
        seed: int | None = None,
        options: dict[str, Any] | None = None,
    ) -> tuple[Observation, dict[str, Any]]:
        options = {} if options is None else dict(options)
        unknown_options = set(options) - {"cube_position"}
        if unknown_options:
            raise ConfigurationError(
                f"Unsupported reset options: {sorted(unknown_options)}.",
                hint="LiftCube-v0 supports only cube_position.",
            )
        requested_cube_position = options.get("cube_position")
        validated_cube_position = (
            None if requested_cube_position is None else self._validate_cube_position(requested_cube_position)
        )

        rng = self._begin_reset(seed)
        self.scene.reset()
        self.robot.reset()
        cube_position = (
            np.array(
                [
                    rng.uniform(0.48, 0.56),
                    rng.uniform(-0.08, 0.08),
                    0.431,
                ],
                dtype=np.float64,
            )
            if validated_cube_position is None
            else validated_cube_position
        )
        self.scene.set_cube_pose(cube_position)
        self.scene.forward()
        self._cube_initial_position = cube_position.copy()
        self.contact_monitor.begin_control_step()
        self._contact_forces = ContactForces()
        self._episode_steps = 0
        self._episode_index += 1
        observation = self._observation()
        return observation, self._info()

    @staticmethod
    def _validate_cube_position(requested: Any) -> np.ndarray:
        position = np.asarray(requested, dtype=np.float64)
        if position.shape != (3,) or not np.all(np.isfinite(position)):
            raise ConfigurationError("cube_position must be three finite XYZ values.")
        if not (0.43 <= position[0] <= 0.61 and -0.15 <= position[1] <= 0.15):
            raise ConfigurationError("cube_position must remain on the LiftCube table workspace.")
        if not np.isclose(position[2], 0.431, atol=1e-6):
            raise ConfigurationError("cube_position z must be 0.431 m on the table surface.")
        return position.copy()

    def step(self, action: Any) -> StepResult:
        self._ensure_can_step()
        validated = validate_action(action, self.action_spec)
        self.contact_monitor.begin_control_step()
        controller_info = self.controller.apply(
            validated,
            physics_step_callback=self.contact_monitor.observe_physics_step,
        )
        self._contact_forces = self.contact_monitor.finish_control_step()
        self._episode_steps += 1
        terminated = self.terminate_on_success and self.is_success()
        truncated = (
            self.max_episode_steps is not None
            and self._episode_steps >= self.max_episode_steps
            and not terminated
        )
        self._finish_step(terminated, truncated)
        observation = self._observation()
        info = {**self._info(), **validated.info, **controller_info}
        reward = 1.0 if self.is_success() else 0.0
        return observation, reward, terminated, truncated, info

    def observe(self) -> Observation:
        self._ensure_observable()
        return self._observation()

    def canonicalize_action(self, action: Any) -> np.ndarray:
        self._ensure_observable()
        return validate_action(action, self.action_spec).value.copy()

    def _observation(self) -> Observation:
        observation: Observation = {}
        for option in self.observation_spec:
            if option.id == "state":
                observation[option.dataset_key] = build_robot_state(self.robot)
            elif option.id == "front":
                observation[option.dataset_key] = self.renderer.camera_frame(option.id)
            elif option.id in CAMERA_OPTION_BY_ID:
                observation[option.dataset_key] = self.renderer.camera_frame(option.id)
            else:  # pragma: no cover - registration and selection prevent this
                raise RuntimeError(f"No observation builder for {option.id!r}.")
        validate_observation(observation, self.observation_spec)
        return observation

    def render(self) -> np.ndarray | None:
        self._ensure_open()
        return self.renderer.render()

    def close(self) -> None:
        if self._closed:
            return
        self.renderer.close()
        self._mark_closed()

    def get_ee_pose(self) -> dict[str, np.ndarray]:
        self._ensure_observable()
        return {
            "position": self.robot.ee_position().astype(np.float32),
            "quaternion_xyzw": self.robot.ee_quaternion_xyzw().astype(np.float32),
        }

    def get_robot_state(self) -> np.ndarray:
        self._ensure_observable()
        return build_robot_state(self.robot)

    def get_task_state(self) -> dict[str, Any]:
        self._ensure_observable()
        cube_position = self.scene.cube_position().astype(np.float32)
        return {
            "cube_position": cube_position,
            "cube_initial_position": self._cube_initial_position.astype(np.float32),
            "lift_height_m": float(cube_position[2] - self._cube_initial_position[2]),
            "success_height_m": self.scene.success_height_m,
            "success": self.is_success(),
        }

    def get_contact_forces(self) -> ContactForces:
        self._ensure_observable()
        return self._contact_forces

    def zero_action(self) -> np.ndarray:
        self._ensure_observable()
        action = np.zeros(7, dtype=np.float32)
        action[6] = self.robot.gripper_state()
        return action

    def is_success(self) -> bool:
        self._ensure_observable()
        return bool(self.scene.cube_position()[2] >= self.scene.success_height_m)

    def get_episode_metadata(self) -> dict[str, Any]:
        self._ensure_observable()
        cameras = [self._camera_metadata(camera_id) for camera_id in self._camera_ids]
        return {
            "environment": self.environment_id,
            "robot": self.robot_id,
            "episode_index": self._episode_index,
            "seed": self._seed,
            "max_episode_steps": self.max_episode_steps,
            "terminate_on_success": self.terminate_on_success,
            "control_frequency_hz": 30,
            "physics_frequency_hz": 600,
            "physics_steps_per_action": self.controller.config.physics_steps_per_action,
            "initial_robot_qpos": self.robot.pinocchio_configuration().tolist(),
            "initial_cube_position": self._cube_initial_position.tolist(),
            "action_spec": {
                "id": self.action_spec.id,
                "shape": list(self.action_spec.shape),
                "dtype": self.action_spec.dtype.name,
                "fields": list(self.action_spec.fields),
                "max_translation_norm_m": self.action_spec.max_translation_norm_m,
                "max_rotation_norm_rad": self.action_spec.max_rotation_norm_rad,
            },
            "observations": [option.as_dict() for option in self.observation_spec],
            "state_schema": [field.__dict__.copy() for field in STATE_SCHEMA],
            "cameras": cameras,
            **({"camera": cameras[0]} if cameras else {}),
        }

    def camera_ids(self) -> tuple[str, ...]:
        return self._camera_ids

    def configure_cameras(self, camera_ids: tuple[str, ...]) -> None:
        self._ensure_open()
        requested = tuple(camera_ids)
        if len(requested) > MAX_CAMERAS:
            raise ConfigurationError(f"At most {MAX_CAMERAS} cameras may be selected.")
        if len(set(requested)) != len(requested):
            raise ConfigurationError("Camera IDs must be unique.")
        unknown = sorted(set(requested) - set(CAMERA_OPTION_BY_ID))
        if unknown:
            raise ConfigurationError(f"Unsupported LiftCube cameras: {unknown}.")
        self._camera_ids = requested
        self.observation_spec = (STATE_OPTION,) + tuple(
            CAMERA_OPTION_BY_ID[camera_id] for camera_id in requested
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
        if not (
            -2.0 <= position[0] <= 2.0
            and -2.0 <= position[1] <= 2.0
            and 0.05 <= position[2] <= 2.5
        ):
            raise ConfigurationError(
                "LiftCube camera position must remain within x/y [-2, 2] m and z [0.05, 2.5] m."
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

    def _camera_index(self, camera_id: str) -> int:
        if camera_id not in CAMERA_OPTION_BY_ID:
            raise ConfigurationError(f"Unsupported LiftCube camera {camera_id!r}.")
        import mujoco

        camera_index = int(
            mujoco.mj_name2id(self.scene.model, mujoco.mjtObj.mjOBJ_CAMERA, camera_id)
        )
        if camera_index < 0:
            raise ConfigurationError(f"LiftCube scene is missing camera {camera_id!r}.")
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
            observation_key=CAMERA_OPTION_BY_ID[camera_id].dataset_key,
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

    def get_state_fingerprint(self) -> np.ndarray:
        self._ensure_observable()
        return np.concatenate(
            (
                self.scene.data.qpos,
                self.scene.data.qvel,
                self.scene.data.xfrc_applied.reshape(-1),
            )
        ).astype(np.float64, copy=True)

    def settle(self) -> Observation:
        """Settle the reset state for 0.1 s without consuming dataset frames."""
        self._ensure_observable()
        action = validate_action(self.zero_action(), self.action_spec)
        self.contact_monitor.begin_control_step()
        for _ in range(3):
            self.controller.apply(
                action,
                physics_step_callback=self.contact_monitor.observe_physics_step,
            )
        self._contact_forces = self.contact_monitor.finish_control_step()
        self._episode_steps = 0
        return self._observation()

    def prepare_for_thread_transfer(self) -> None:
        self.renderer.release_offscreen()

    def release_thread_resources(self) -> None:
        self.renderer.release_offscreen()

    def close_human_viewer(self) -> None:
        self.renderer.close_viewer()

    def _info(self) -> dict[str, Any]:
        return {
            "environment": self.environment_id,
            "robot": self.robot_id,
            "episode_step": self._episode_steps,
            "success": self.is_success(),
            "viewer_running": self.renderer.viewer_running,
        }

    def _ensure_observable(self) -> None:
        self._ensure_open()
        if not self._has_reset:
            raise EnvironmentLifecycleError("Call reset() before reading environment state.")
