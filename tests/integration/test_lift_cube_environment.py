from __future__ import annotations

import numpy as np
import pytest

from telephone.control.pose_utils import (
    rotation_matrix_to_vector,
    rotation_vector_to_matrix,
)
from telephone.environment import make
from telephone.errors import (
    ActionValidationError,
    ConfigurationError,
    EnvironmentLifecycleError,
    ObservationError,
    RegistryError,
)


def _state_environment(**kwargs):
    observations = kwargs.pop("observations", ["state"])
    return make(
        environment="LiftCube-v0",
        robot="Franka-v0",
        observations=observations,
        **kwargs,
    )


def test_reset_is_deterministic_and_matches_observation_contract() -> None:
    env = _state_environment()
    try:
        first_observation, first_info = env.reset(seed=42)
        first_task = env.get_task_state()
        second_observation, second_info = env.reset(seed=42)
        second_task = env.get_task_state()

        np.testing.assert_array_equal(
            first_observation["observation.state"],
            second_observation["observation.state"],
        )
        np.testing.assert_array_equal(first_task["cube_position"], second_task["cube_position"])
        assert first_info["episode_step"] == second_info["episode_step"] == 0
        assert env.observation_spec[0].dataset_key == "observation.state"
        assert env.observation_spec[0].shape == (22,)
        assert env.observation_spec[0].dtype == np.dtype(np.float32)
    finally:
        env.close()


def test_default_front_image_and_rgb_array_render_are_rgb_hwc() -> None:
    env = make(
        environment="LiftCube-v0",
        robot="Franka-v0",
        render_mode="rgb_array",
    )
    try:
        observation, _ = env.reset(seed=3)
        image = observation["observation.images.front"]
        rendered = env.render()

        assert image.shape == (256, 256, 3)
        assert image.dtype == np.uint8
        assert rendered is not None
        assert rendered.shape == image.shape
        assert rendered.dtype == image.dtype
        assert float(image.mean()) > 0.0
    finally:
        env.close()


def test_lifecycle_and_selection_errors_are_explicit() -> None:
    env = _state_environment(max_episode_steps=1)
    with pytest.raises(EnvironmentLifecycleError, match="reset"):
        env.step(np.zeros(7))
    with pytest.raises(EnvironmentLifecycleError, match="reset"):
        env.get_robot_state()

    env.reset(seed=0)
    _, _, _, truncated, _ = env.step(env.zero_action())
    assert truncated
    with pytest.raises(EnvironmentLifecycleError, match="ended"):
        env.step(env.zero_action())
    env.close()
    env.close()
    with pytest.raises(EnvironmentLifecycleError, match="closed"):
        env.reset()

    with pytest.raises(ObservationError, match="Unsupported"):
        _state_environment(observations=["wrist"])
    with pytest.raises(RegistryError, match="Unknown robot"):
        make(environment="LiftCube-v0", robot="Unknown-v0")


def test_reset_options_and_action_boundary_are_validated() -> None:
    env = _state_environment()
    try:
        with pytest.raises(ConfigurationError, match="Unsupported reset options"):
            env.reset(options={"difficulty": "hard"})
        with pytest.raises(ConfigurationError, match="table workspace"):
            env.reset(options={"cube_position": [2.0, 0.0, 0.431]})

        env.reset(seed=5)
        with pytest.raises(ActionValidationError, match="shape"):
            env.step(np.zeros(6))
        with pytest.raises(ActionValidationError, match="NaN"):
            env.step(np.array([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, np.nan]))

        _, _, _, _, info = env.step(np.array([0.1, 0.0, 0.0, 0.0, 0.0, 1.0, 3.0]))
        assert info["action_clipped"] is True
        assert info["action_translation_clipped"] is True
        assert info["action_rotation_clipped"] is True
        assert info["action_gripper_clipped"] is True
    finally:
        env.close()


def test_scripted_cartesian_corrections_track_position_and_orientation() -> None:
    env = _state_environment()
    try:
        env.reset(seed=9)
        target_position = env.robot.ee_position() + np.array([0.02, 0.01, 0.01])
        target_rotation = rotation_vector_to_matrix(np.array([0.0, 0.0, 0.08])) @ env.robot.ee_rotation()

        # 42 frames at 30 Hz preserve the 1.4 s tracking window used by the
        # previous 25 Hz environment contract.
        for _ in range(42):
            translation_error = target_position - env.robot.ee_position()
            rotation_error = rotation_matrix_to_vector(target_rotation @ env.robot.ee_rotation().T)
            action = np.concatenate((translation_error, rotation_error, [0.0]))
            _, _, terminated, truncated, info = env.step(action)
            assert not terminated
            assert not truncated

        position_error = np.linalg.norm(target_position - env.robot.ee_position())
        orientation_error = np.linalg.norm(
            rotation_matrix_to_vector(target_rotation @ env.robot.ee_rotation().T)
        )
        assert position_error < 0.003
        assert orientation_error < 0.006
        assert info["ik_backend"] == "mujoco"
        assert info["ik_converged"] is True
    finally:
        env.close()


def test_normalized_gripper_target_closes_and_reopens_fingers() -> None:
    env = _state_environment()
    try:
        env.reset(seed=10)
        close_action = np.array([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0])
        open_action = np.array([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0])

        for _ in range(30):
            env.step(close_action)
        assert env.robot.gripper_state() > 0.85

        for _ in range(30):
            env.step(open_action)
        assert env.robot.gripper_state() < 0.15
    finally:
        env.close()


def test_episode_metadata_preserves_public_schema() -> None:
    env = _state_environment()
    try:
        env.reset(seed=11, options={"cube_position": [0.52, 0.0, 0.431]})
        metadata = env.get_episode_metadata()

        assert metadata["environment"] == "LiftCube-v0"
        assert metadata["robot"] == "Franka-v0"
        assert metadata["seed"] == 11
        assert metadata["action_spec"]["shape"] == [7]
        assert metadata["action_spec"]["dtype"] == "float32"
        assert metadata["state_schema"][-1]["name"] == "gripper_state"
        assert metadata["state_schema"][-1]["stop"] == 22
        assert metadata["control_frequency_hz"] == 30
        assert metadata["physics_frequency_hz"] == 600
        assert metadata["physics_steps_per_action"] == 20
        assert metadata["cameras"] == []
        assert "camera" not in metadata
        assert env.get_ee_pose()["quaternion_xyzw"].shape == (4,)
        assert env.zero_action().shape == (7,)
    finally:
        env.close()


def test_up_to_three_camera_poses_drive_observations_and_episode_metadata() -> None:
    env = _state_environment(render_mode="rgb_array")
    try:
        env.configure_cameras(("front", "side", "top"))
        observation, _ = env.reset(seed=21)

        assert env.camera_ids() == ("front", "side", "top")
        for camera_id in env.camera_ids():
            image = observation[f"observation.images.{camera_id}"]
            assert image.shape == (256, 256, 3)
            assert image.dtype == np.uint8

        original = env.get_camera_pose("front")
        moved = type(original)(
            original.position_world_m + np.array([0.01, 0.0, 0.0]),
            original.quaternion_world_xyzw,
        )
        env.set_camera_pose("front", moved)
        np.testing.assert_allclose(env.get_camera_pose("front").position_world_m, moved.position_world_m)
        env.set_camera_setup_marker(moved)
        overview = env.camera_setup_overview_frame()
        assert overview.shape == (256, 256, 3)
        assert overview.dtype == np.uint8
        env.set_camera_setup_marker(None)

        metadata = env.get_episode_metadata()
        assert [camera["id"] for camera in metadata["cameras"]] == ["front", "side", "top"]
        assert metadata["camera"] == metadata["cameras"][0]
        assert np.asarray(metadata["camera"]["rotation_world_from_camera"]).shape == (3, 3)
        assert metadata["camera"]["intrinsics"]["fx"] > 0.0
    finally:
        env.close()


def test_environment_step_advances_exactly_one_thirtieth_second() -> None:
    env = _state_environment()
    try:
        env.reset(seed=13)
        start_time = float(env.scene.data.time)
        env.step(env.zero_action())
        assert float(env.scene.data.time) - start_time == pytest.approx(1.0 / 30.0)
    finally:
        env.close()


def test_continuous_session_mode_disables_task_success_and_step_horizon() -> None:
    env = _state_environment(max_episode_steps=None, terminate_on_success=False)
    try:
        env.reset(seed=12)
        for _ in range(300):
            _, _, terminated, truncated, _ = env.step(env.zero_action())
            assert not terminated
            assert not truncated
        metadata = env.get_episode_metadata()
        assert metadata["max_episode_steps"] is None
        assert metadata["terminate_on_success"] is False
    finally:
        env.close()
