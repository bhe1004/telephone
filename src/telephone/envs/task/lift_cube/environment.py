"""LiftCube-v0 Telephone environment."""

from __future__ import annotations

from typing import Any

import numpy as np

from telephone.control.disturbance import DisturbanceEstimate
from telephone.control.selection import (
    DEFAULT_CONTROLLER,
    build_arm_controller,
    controller_metadata,
    validate_controller_id,
)
from telephone.envs.base.environment import Observation, StepResult, TelephoneEnvironment
from telephone.envs.base.mujoco_cameras import MujocoCameraMixin
from telephone.envs.base.observation import select_observations, validate_observation
from telephone.envs.base.rendering import RendererManager
from telephone.envs.base.specs import ActionSpec
from telephone.envs.base.validation import validate_action, validate_render_mode
from telephone.envs.task.lift_cube.layout import layout_for
from telephone.envs.task.lift_cube.observations import (
    CAMERA_OPTION_BY_ID,
    build_robot_state,
    joints_per_arm,
    lift_cube_observations,
    state_schema,
)
from telephone.envs.task.lift_cube.scene import LiftCubeScene
from telephone.errors import ConfigurationError
from telephone.haptics.contact import MujocoContactMonitor
from telephone.haptics.state import ContactForces
from telephone.robots.base import MujocoRobotRuntime, robot_arms
from telephone.robots.registry import RobotRegistry


class LiftCubeEnvironment(MujocoCameraMixin, TelephoneEnvironment):
    camera_option_by_id = CAMERA_OPTION_BY_ID
    camera_owner_name = "LiftCube"
    environment_id = "LiftCube-v0"

    def __init__(
        self,
        *,
        robot_id: str,
        robot_registry: RobotRegistry,
        observations: list[str] | tuple[str, ...] | None = None,
        render_mode: str | None = None,
        max_episode_steps: int | None = 250,
        terminate_on_success: bool = True,
        controller: str = DEFAULT_CONTROLLER,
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
        registration = robot_registry.get(robot_id)
        if registration.model is None:
            raise TypeError(
                f"LiftCube needs a MuJoCo-backed robot runtime; {robot_id!r} registers no MuJoCo model."
            )
        description = registration.description
        catalog = lift_cube_observations(description)
        self.state_option = catalog[0]
        self.observation_spec = select_observations(catalog, observations)
        self.layout = layout_for(robot_id)
        self.scene = LiftCubeScene(
            render_mode=self.render_mode, layout=self.layout, robot=registration.model()
        )
        robot = robot_registry.create(robot_id, model=self.scene.model, data=self.scene.data)
        try:
            arms = robot_arms(robot)
        except TypeError as error:
            raise TypeError(
                f"LiftCube needs a MuJoCo-backed robot runtime; {robot_id!r} created "
                f"{type(robot).__name__}."
            ) from error
        self.robot = robot
        #: Each arm by name, in action order. A single-arm robot has one, ``arm``.
        self.arms: dict[str, MujocoRobotRuntime] = arms
        self.action_spec = ActionSpec.for_arms(tuple(arms))
        self._state_schema = state_schema(tuple(arms), joints_per_arm(description))
        self.contact_monitors = {
            name: MujocoContactMonitor.for_geometry(
                model=self.scene.model,
                data=self.scene.data,
                geometry=arm.contact_geometry,
                graspable_body_ids={self.scene.cube_body_id},
            )
            for name, arm in arms.items()
        }
        self.contact_monitor = next(iter(self.contact_monitors.values()))
        self.controller_id = validate_controller_id(controller)
        self.controllers = {
            name: build_arm_controller(self.controller_id, arm) for name, arm in arms.items()
        }
        self.controller = next(iter(self.controllers.values()))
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
        self._resolve_camera_marker()
        self._episode_steps = 0
        self._episode_index = -1
        self._cube_initial_position = np.zeros(3, dtype=np.float64)
        self._contact_forces = {name: ContactForces() for name in arms}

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
        for arm_controller in self.controllers.values():
            arm_controller.reset()
        layout = self.layout
        cube_position = (
            np.array(
                [
                    rng.uniform(*layout.spawn_x),
                    rng.uniform(*layout.spawn_y),
                    layout.cube_rest_z,
                ],
                dtype=np.float64,
            )
            if validated_cube_position is None
            else validated_cube_position
        )
        self.scene.set_cube_pose(cube_position)
        self.scene.forward()
        self._cube_initial_position = cube_position.copy()
        for monitor in self.contact_monitors.values():
            monitor.begin_control_step()
        self._contact_forces = {name: ContactForces() for name in self.arms}
        self._episode_steps = 0
        self._episode_index += 1
        observation = self._observation()
        return observation, self._info()

    def _validate_cube_position(self, requested: Any) -> np.ndarray:
        layout = self.layout
        position = np.asarray(requested, dtype=np.float64)
        if position.shape != (3,) or not np.all(np.isfinite(position)):
            raise ConfigurationError("cube_position must be three finite XYZ values.")
        (x_min, x_max), (y_min, y_max) = layout.allowed_x, layout.allowed_y
        if not (x_min <= position[0] <= x_max and y_min <= position[1] <= y_max):
            raise ConfigurationError("cube_position must remain on the LiftCube table workspace.")
        if not np.isclose(position[2], layout.cube_rest_z, atol=1e-6):
            raise ConfigurationError(
                f"cube_position z must be {layout.cube_rest_z:.3f} m on the table surface."
            )
        return position.copy()

    def step(self, action: Any) -> StepResult:
        self._ensure_can_step()
        validated = validate_action(action, self.action_spec)
        controller_info = self._drive_arms(validated)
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

    def _drive_arms(self, validated: Any) -> dict[str, Any]:
        """Run one control step on every arm and collect each arm's contacts."""
        import mujoco

        for monitor in self.contact_monitors.values():
            monitor.begin_control_step()

        def observe_contacts() -> None:
            for monitor in self.contact_monitors.values():
                monitor.observe_physics_step()

        if len(self.controllers) == 1:
            info = self.controller.apply(validated, physics_step_callback=observe_contacts)
        else:
            controllers = list(self.controllers.values())
            for arm_controller, arm_action in zip(controllers, validated.arm_actions(), strict=True):
                arm_controller.begin(arm_action)
            for step_index in range(self.controller.config.physics_steps_per_action):
                for arm_controller in controllers:
                    arm_controller.physics_step(step_index)
                mujoco.mj_step(self.scene.model, self.scene.data)
                for arm_controller in controllers:
                    arm_controller.after_physics_step(step_index)
                observe_contacts()
            info = {}
            warnings = []
            for name, arm_controller in self.controllers.items():
                arm_info = arm_controller.finish()
                warnings.append(arm_info.get("controller_warning", "none"))
                info.update({f"{name}.{key}": value for key, value in arm_info.items()})
            # The first arm in trouble, for consumers that read one warning.
            info["controller_warning"] = next((item for item in warnings if item != "none"), "none")
            info["physics_steps"] = self.controller.config.physics_steps_per_action
        self._contact_forces = {
            name: monitor.finish_control_step() for name, monitor in self.contact_monitors.items()
        }
        return info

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
        """The tool pose; a bimanual robot's arms are concatenated in arm order."""
        self._ensure_observable()
        return {
            "position": self.robot.ee_position().astype(np.float32),
            "quaternion_xyzw": self.robot.ee_quaternion_xyzw().astype(np.float32),
        }

    def get_arm_ee_pose(self, arm: str) -> dict[str, np.ndarray]:
        self._ensure_observable()
        runtime = self._arm(arm)
        return {
            "position": runtime.ee_position().astype(np.float32),
            "quaternion_xyzw": runtime.ee_quaternion_xyzw().astype(np.float32),
        }

    def _arm(self, arm: str) -> MujocoRobotRuntime:
        try:
            return self.arms[arm]
        except KeyError as error:
            raise ConfigurationError(
                f"{self.robot_id} has no arm {arm!r}.", hint=f"Arms: {list(self.arms)}."
            ) from error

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

    def get_contact_forces(self, arm: str | None = None) -> ContactForces:
        """Contacts of one arm, or of all arms merged (peak body force) when ``arm`` is None."""
        self._ensure_observable()
        if arm is not None:
            self._arm(arm)
            return self._contact_forces[arm]
        if len(self._contact_forces) == 1:
            return next(iter(self._contact_forces.values()))
        forces = tuple(self._contact_forces.values())
        return ContactForces(
            body_force_n=max(item.body_force_n for item in forces),
            grasp_contacts=tuple(contact for item in forces for contact in item.grasp_contacts),
        )

    def get_disturbance(self, arm: str | None = None) -> DisturbanceEstimate:
        """One arm's external-force estimate, or the largest valid one when ``arm`` is None."""
        self._ensure_observable()
        if arm is not None:
            self._arm(arm)
            return self.controllers[arm].disturbance
        estimates = [item.disturbance for item in self.controllers.values()]
        valid = [item for item in estimates if item.valid]
        return max(valid, key=lambda item: item.force_n) if valid else estimates[0]

    def zero_action(self) -> np.ndarray:
        """Hold every arm where it is, with each gripper at its current state."""
        self._ensure_observable()
        action = np.zeros(self.action_spec.shape, dtype=np.float32)
        for index, arm in zip(self.action_spec.gripper_indices, self.arms.values(), strict=True):
            action[index] = arm.gripper_state()
        return action

    def arm_names(self) -> tuple[str, ...]:
        return tuple(self.arms)

    @property
    def state_gripper_indices(self) -> tuple[int, ...]:
        """Where each arm's gripper state sits in ``observation.state``, in arm order."""
        return tuple(
            field.start for field in self._state_schema if field.name.endswith("gripper_state")
        )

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
            "arms": list(self.arms),
            "controller": controller_metadata(self.controller_id, self.controller),
            "initial_robot_qpos": self.robot.pinocchio_configuration().tolist(),
            "initial_cube_position": self._cube_initial_position.tolist(),
            "action_spec": {
                "id": self.action_spec.id,
                "shape": list(self.action_spec.shape),
                "dtype": self.action_spec.dtype.name,
                "fields": list(self.action_spec.fields),
                "arms": list(self.action_spec.arms),
                "max_translation_norm_m": self.action_spec.max_translation_norm_m,
                "max_rotation_norm_rad": self.action_spec.max_rotation_norm_rad,
            },
            "observations": [option.as_dict() for option in self.observation_spec],
            "state_schema": [field.__dict__.copy() for field in self._state_schema],
            "cameras": cameras,
            **({"camera": cameras[0]} if cameras else {}),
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
        for _ in range(3):
            self._drive_arms(action)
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

