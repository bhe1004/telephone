"""SurfaceTrace-v0: follow a curved panel while holding a target contact force."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from telephone.control.cartesian_impedance import CartesianImpedanceController
from telephone.control.disturbance import DisturbanceEstimate
from telephone.control.kinematics import MujocoKinematics
from telephone.envs.base.environment import Observation, StepResult, TelephoneEnvironment
from telephone.envs.base.mujoco_cameras import MujocoCameraMixin
from telephone.envs.base.observation import select_observations, validate_observation
from telephone.envs.base.rendering import RendererManager
from telephone.envs.base.specs import ActionSpec
from telephone.envs.base.validation import validate_action, validate_render_mode
from telephone.envs.task.surface_trace.observations import (
    CAMERA_OPTION_BY_ID,
    STATE_OPTION,
    STATE_SCHEMA,
    SURFACE_TRACE_OBSERVATIONS,
    build_robot_state,
)
from telephone.envs.task.surface_trace.scene import SurfaceProfile, SurfaceTraceScene
from telephone.errors import ConfigurationError
from telephone.haptics.contact import MujocoContactMonitor
from telephone.haptics.state import ContactForces
from telephone.robots.registry import RobotRegistry


@dataclass(frozen=True)
class ForceBand:
    """The contact force the operator is asked to hold.

    The lower edge has to clear the estimator's motion bias if the band is ever
    driven by the compliance residual instead of the panel sensor, so it is kept
    well above the few newtons that joint friction alone produces.
    """

    lower_n: float = 8.0
    upper_n: float = 20.0

    def __post_init__(self) -> None:
        for name in ("lower_n", "upper_n"):
            value = float(getattr(self, name))
            if not math.isfinite(value) or value <= 0.0:
                raise ValueError(f"{name} must be finite and positive.")
            object.__setattr__(self, name, value)
        if self.upper_n <= self.lower_n:
            raise ValueError("upper_n must exceed lower_n.")

    @property
    def center_n(self) -> float:
        return 0.5 * (self.lower_n + self.upper_n)

    def contains(self, force_n: float) -> bool:
        return self.lower_n <= float(force_n) <= self.upper_n


class SurfaceTraceEnvironment(MujocoCameraMixin, TelephoneEnvironment):
    environment_id = "SurfaceTrace-v0"
    camera_option_by_id = CAMERA_OPTION_BY_ID
    camera_owner_name = "SurfaceTrace"
    state_option = STATE_OPTION
    action_spec = ActionSpec()

    def __init__(
        self,
        *,
        robot_id: str,
        robot_registry: RobotRegistry,
        observations: list[str] | tuple[str, ...] | None = None,
        render_mode: str | None = None,
        max_episode_steps: int | None = 900,
        terminate_on_success: bool = True,
        profile: SurfaceProfile | None = None,
        path: str = "axial",
        force_band: ForceBand | None = None,
        goal_radius_m: float = 0.03,
        approach_height_m: float = 0.05,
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
        if not math.isfinite(goal_radius_m) or goal_radius_m <= 0.0:
            raise ConfigurationError("goal_radius_m must be finite and positive.")
        self.goal_radius_m = float(goal_radius_m)
        if not math.isfinite(approach_height_m) or approach_height_m <= 0.0:
            raise ConfigurationError("approach_height_m must be finite and positive.")
        self.approach_height_m = float(approach_height_m)
        self.force_band = ForceBand() if force_band is None else force_band

        self.observation_spec = select_observations(SURFACE_TRACE_OBSERVATIONS, observations)
        self.scene = SurfaceTraceScene(render_mode=self.render_mode, profile=profile, path=path)
        self.robot = robot_registry.create(robot_id, model=self.scene.model, data=self.scene.data)
        geometry = self.robot.contact_geometry
        self.contact_monitor = MujocoContactMonitor(
            model=self.scene.model,
            data=self.scene.data,
            robot_base_body_id=geometry.robot_base_body_id,
            left_finger_body_id=geometry.left_finger_body_id,
            right_finger_body_id=geometry.right_finger_body_id,
            graspable_body_ids=frozenset(),
        )
        # A plate under the panel sums every contact it receives, including a
        # forearm brushing past. Restricting the reading to the stylus tip gives the
        # coverage a wrist-mounted F/T sensor has, and makes a finger or wrist
        # touching the panel read as a fault rather than as tracing force.
        self._tool_geom_ids = frozenset({self.scene.stylus_tip_geom_id})
        # Distance from the pose the controller commands to the point that traces.
        self._tool_offset_m = float(
            self.scene.weld_offset_m[2]
            + self.scene.model.geom_pos[self.scene.stylus_tip_geom_id][2]
            - self.scene.model.body_pos[self.robot.ee_body_id][2]
        )
        if self._tool_offset_m <= 0.0:
            raise ConfigurationError("The stylus tip must sit beyond the commanded tool frame.")
        self.controller = CartesianImpedanceController(self.robot)
        # Reset places the arm once from a known-good seed, which inverse
        # kinematics handles fine; only the tracking loop needed replacing.
        self.reset_kinematics = MujocoKinematics(self.robot)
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
        self._contact_forces = ContactForces()
        self._contact_force_n = 0.0
        self._plate_force_n = 0.0
        self._off_tool_contact = False
        self._contact_wrench = (np.zeros(3), np.zeros(3))
        self._in_band_steps = 0
        self._contact_steps = 0
        self._reached_goal = False

    # ------------------------------------------------------------------ lifecycle

    def reset(
        self,
        *,
        seed: int | None = None,
        options: dict[str, Any] | None = None,
    ) -> tuple[Observation, dict[str, Any]]:
        options = {} if options is None else dict(options)
        unknown_options = set(options) - set()
        if unknown_options:
            raise ConfigurationError(
                f"Unsupported reset options: {sorted(unknown_options)}.",
                hint="SurfaceTrace-v0 takes no reset options.",
            )

        self._begin_reset(seed)
        self.scene.reset()
        self.robot.reset()
        self._pose_tool_over_start()
        self.scene.forward()
        # Zero the plate while nothing touches it, so the panel's own weight does
        # not show up as contact force for the whole episode.
        self.scene.tare()
        self.contact_monitor.begin_control_step()
        self._contact_forces = ContactForces()
        self._contact_force_n = 0.0
        self._plate_force_n = 0.0
        self._off_tool_contact = False
        self._contact_wrench = (np.zeros(3), np.zeros(3))
        self._in_band_steps = 0
        self._contact_steps = 0
        self._reached_goal = False
        self._episode_steps = 0
        self._episode_index += 1
        return self._observation(), self._info()

    def step(self, action: Any) -> StepResult:
        self._ensure_can_step()
        validated = validate_action(action, self.action_spec)
        self.contact_monitor.begin_control_step()
        controller_info = self.controller.apply(
            validated,
            physics_step_callback=self.contact_monitor.observe_physics_step,
        )
        self._contact_forces = self.contact_monitor.finish_control_step()
        plate_force, plate_torque = self.scene.contact_wrench()
        self._plate_force_n = float(np.linalg.norm(plate_force))
        self._contact_wrench = (plate_force.copy(), plate_torque.copy())
        self._contact_force_n, self._off_tool_contact = self._tool_panel_force_n()
        if self._contact_force_n > 0.0:
            self._contact_steps += 1
        if self.force_band.contains(self._contact_force_n):
            self._in_band_steps += 1
        if self._goal_distance_m() <= self.goal_radius_m:
            self._reached_goal = True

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

    def render(self) -> np.ndarray | None:
        self._ensure_open()
        return self.renderer.render()

    def close(self) -> None:
        if self._closed:
            return
        self.renderer.close()
        self._mark_closed()

    # ------------------------------------------------------------------ accessors

    #: Tool frame pointing straight into the panel, so the fingertips lead and the
    #: hand stays clear. Approaching with the arm's default wrist angle makes the
    #: hand foul the surface before the tool ever touches it.
    _TOOL_DOWN_ROTATION = np.array(
        [
            [1.0, 0.0, 0.0],
            [0.0, -1.0, 0.0],
            [0.0, 0.0, -1.0],
        ],
        dtype=np.float64,
    )

    def _pose_tool_over_start(self) -> None:
        """Place the arm just above the start waypoint with the tool facing down."""
        # The controller commands the fingertip frame, so the solve has to aim it
        # a tool length higher for the stylus tip to land where it is wanted.
        approach = self.scene.start_position() + np.array(
            [0.0, 0.0, self.approach_height_m + self._tool_offset_m]
        )
        joint_target, info = self.reset_kinematics.solve_pose(
            self.robot.pinocchio_configuration(),
            approach,
            self._TOOL_DOWN_ROTATION,
        )
        if not bool(info["ik_converged"]):
            raise ConfigurationError(
                "SurfaceTrace could not place the tool above the start waypoint.",
                hint="Move the panel into the arm's workspace or lower approach_height_m.",
            )
        self.robot.data.qpos[self.robot.arm_qpos_indices] = joint_target
        self.robot.data.qvel[self.robot.arm_dof_indices] = 0.0
        self.scene.forward()
        self.scene.place_stylus()
        self.controller.capture_rest_posture()

    def _goal_distance_m(self) -> float:
        return float(np.linalg.norm(self.scene.tool_tip_position() - self.scene.goal_position()))

    def _tool_panel_force_n(self) -> tuple[float, bool]:
        """Normal force the tool presses into the panel, and whether anything else did.

        Anything but the tool touching the panel means the arm is fouling the
        workpiece: the reading is no longer a tool force, and the trial should be
        treated as contaminated rather than silently averaged in.
        """
        import mujoco

        data = self.scene.data
        panel_geom = self.scene.panel_geom_id
        wrench = np.zeros(6, dtype=np.float64)
        tool_force = 0.0
        off_tool = False
        for index in range(int(data.ncon)):
            contact = data.contact[index]
            geom1, geom2 = int(contact.geom1), int(contact.geom2)
            if panel_geom not in (geom1, geom2):
                continue
            other = geom2 if geom1 == panel_geom else geom1
            wrench.fill(0.0)
            mujoco.mj_contactForce(self.scene.model, data, index, wrench)
            normal = abs(float(wrench[0]))
            if normal <= 0.0:
                continue
            if other in self._tool_geom_ids:
                tool_force += normal
            else:
                off_tool = True
        return tool_force, off_tool

    def _observation(self) -> Observation:
        observation: Observation = {}
        for option in self.observation_spec:
            if option.id == "state":
                observation[option.dataset_key] = build_robot_state(self.robot)
            elif option.id in CAMERA_OPTION_BY_ID:
                observation[option.dataset_key] = self.renderer.camera_frame(option.id)
            else:  # pragma: no cover - registration and selection prevent this
                raise RuntimeError(f"No observation builder for {option.id!r}.")
        validate_observation(observation, self.observation_spec)
        return observation

    def _info(self) -> dict[str, Any]:
        force, torque = self._contact_wrench
        steps = max(self._episode_steps, 1)
        return {
            "contact_force_n": self._contact_force_n,
            "plate_force_n": self._plate_force_n,
            "off_tool_panel_contact": self._off_tool_contact,
            "plate_force_xyz": force.astype(np.float32),
            "plate_torque_xyz": torque.astype(np.float32),
            "force_band_lower_n": self.force_band.lower_n,
            "force_band_upper_n": self.force_band.upper_n,
            "force_band_error_n": self._contact_force_n - self.force_band.center_n,
            "in_force_band": self.force_band.contains(self._contact_force_n),
            "in_band_fraction": self._in_band_steps / steps,
            "contact_fraction": self._contact_steps / steps,
            "goal_distance_m": self._goal_distance_m(),
            "tool_tip_position": self.scene.tool_tip_position().astype(np.float32),
            "success": self.is_success(),
        }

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
        return {
            "start_position": self.scene.start_position().astype(np.float32),
            "goal_position": self.scene.goal_position().astype(np.float32),
            **self._info(),
        }

    def get_contact_forces(self) -> ContactForces:
        self._ensure_observable()
        return self._contact_forces

    def get_disturbance(self) -> DisturbanceEstimate:
        """External force on the tool, measured rather than inferred.

        The haptic path consumes whatever this reports, so the task hands it the
        panel sensor instead of the compliance residual. The residual carries a
        few newtons of joint-friction bias and is rejected outright whenever the
        solve or the motion falls outside its assumptions, which is the same
        order as the force band the operator is asked to hold.

        A reading taken while something other than the tool is on the panel is
        not a tool force, so it is reported as unusable and the renderer holds
        its last level rather than rendering the fault.
        """
        self._ensure_observable()
        if self._off_tool_contact:
            return DisturbanceEstimate(
                force_n=0.0,
                joint_torque_nm=self.controller.disturbance.joint_torque_nm,
                reason="off_tool_contact",
            )
        return DisturbanceEstimate(force_n=self._contact_force_n, valid=True, reason="ok")

    def get_compliance_estimate(self) -> DisturbanceEstimate:
        """Sensor-free estimate of the same force, kept for comparison."""
        self._ensure_observable()
        return self.controller.disturbance

    def get_measured_force_n(self) -> float:
        """Panel-sensor contact force, the signal the haptic channel renders."""
        self._ensure_observable()
        return self._contact_force_n

    def zero_action(self) -> np.ndarray:
        self._ensure_observable()
        action = np.zeros(7, dtype=np.float32)
        action[6] = self.robot.gripper_state()
        return action

    def is_success(self) -> bool:
        self._ensure_observable()
        return self._reached_goal

    def get_episode_metadata(self) -> dict[str, Any]:
        self._ensure_observable()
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
            "surface_profile": {
                "amplitude_m": self.scene.profile.amplitude_m,
                "cycles_x": self.scene.profile.cycles_x,
                "cycles_y": self.scene.profile.cycles_y,
                "elevation_scale_m": self.scene.elevation_scale_m,
            },
            "force_band": {
                "lower_n": self.force_band.lower_n,
                "upper_n": self.force_band.upper_n,
            },
            "goal_radius_m": self.goal_radius_m,
            "trace_path": self.scene.path,
            "tool_offset_m": self._tool_offset_m,
            "approach_height_m": self.approach_height_m,
            "action_spec": {
                "id": self.action_spec.id,
                "shape": list(self.action_spec.shape),
                "dtype": self.action_spec.dtype.name,
                "fields": list(self.action_spec.fields),
                "max_translation_norm_m": self.action_spec.max_translation_norm_m,
                "max_rotation_norm_rad": self.action_spec.max_rotation_norm_rad,
            },
            "cameras": [self._camera_metadata(c) for c in self._camera_ids],
            "observations": [option.as_dict() for option in self.observation_spec],
            "state_schema": [field.__dict__.copy() for field in STATE_SCHEMA],
        }

    def prepare_for_thread_transfer(self) -> None:
        self.renderer.release_offscreen()

    def release_thread_resources(self) -> None:
        self.renderer.release_offscreen()
