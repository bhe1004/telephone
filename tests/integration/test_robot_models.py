"""Every built-in robot composes into LiftCube, holds still and can lift the cube."""

from __future__ import annotations

import numpy as np
import pytest

from telephone.control.pose_utils import rotation_matrix_to_vector
from telephone.environment import make
from telephone.errors import ActionValidationError

#: (robot, joints per arm, arms)
ROBOTS = (
    ("Franka-v0", 7, ("arm",)),
    ("UR5e-v0", 6, ("arm",)),
    ("SO101-v0", 5, ("arm",)),
    ("OpenArm-v0", 7, ("left", "right")),
)
#: Where to put the tool relative to the cube, in the tool's home frame: SO-101's
#: fixed jaw sits below its tool point, so the cube goes a few millimetres
#: towards the moving jaw.
GRASP_OFFSET = {"SO101-v0": np.array([0.0, 0.0, 0.006])}


@pytest.mark.parametrize(("robot", "joints", "arms"), ROBOTS)
def test_robot_state_and_action_follow_the_per_arm_layout(robot, joints, arms) -> None:
    env = make(environment="LiftCube-v0", robot=robot, observations=["state"])
    try:
        observation, _ = env.reset(seed=1)
        state = observation["observation.state"]
        assert state.shape == ((2 * joints + 8) * len(arms),)
        assert env.action_spec.shape == (7 * len(arms),)
        assert env.arm_names() == arms
        assert env.observation_spec[0].shape == state.shape
        block = 2 * joints + 8
        for index in range(len(arms)):
            quaternion = state[index * block + 2 * joints + 3 : index * block + 2 * joints + 7]
            assert np.linalg.norm(quaternion) == pytest.approx(1.0, abs=1e-5)
        assert env.state_gripper_indices == tuple(
            index * block + block - 1 for index in range(len(arms))
        )
        with pytest.raises(ActionValidationError):
            env.step(np.zeros(7 * len(arms) + 1, dtype=np.float32))
    finally:
        env.close()


@pytest.mark.parametrize("controller", ["ik_pd", "cartesian_impedance"])
@pytest.mark.parametrize(("robot", "joints", "arms"), ROBOTS)
def test_zero_action_holds_every_arm_still(robot, joints, arms, controller) -> None:
    del joints
    env = make(environment="LiftCube-v0", robot=robot, observations=["state"], controller=controller)
    try:
        env.reset(seed=1)
        start = {arm: env.get_arm_ee_pose(arm)["position"].copy() for arm in arms}
        for _ in range(30):
            _, _, _, _, info = env.step(env.zero_action())
        for arm in arms:
            drift = np.linalg.norm(env.get_arm_ee_pose(arm)["position"] - start[arm])
            assert drift < 2e-3, (arm, drift)
        assert info["controller_warning"] == "none"
    finally:
        env.close()


@pytest.mark.parametrize(("robot", "joints", "arms"), ROBOTS)
def test_scripted_pick_lifts_the_cube(robot, joints, arms) -> None:
    del joints
    env = make(environment="LiftCube-v0", robot=robot, observations=["state"])
    try:
        env.reset(seed=3)
        cube = env.scene.cube_position().copy()
        # A two-armed robot reaches with the arm on the cube's side.
        arm = arms[0] if len(arms) == 1 else ("left" if cube[1] >= 0 else "right")
        runtime = env.arms[arm]
        home_rotation = runtime.ee_rotation().copy()
        offset = home_rotation @ GRASP_OFFSET.get(robot, np.zeros(3))
        block = env.action_spec.arm_slice(arm)

        def move(target: np.ndarray, gripper: float, steps: int) -> bool:
            for _ in range(steps):
                action = env.zero_action()
                action[block] = np.concatenate(
                    (
                        target - runtime.ee_position(),
                        rotation_matrix_to_vector(home_rotation @ runtime.ee_rotation().T),
                        [gripper],
                    )
                )
                _, _, terminated, _, _ = env.step(action)
                if terminated:
                    return True
            return False

        grasp = cube - offset
        move(grasp + np.array([0.0, 0.0, 0.08]), 0.0, 45)
        move(grasp, 0.0, 45)
        move(grasp, 1.0, 30)
        lifted = move(grasp + np.array([0.0, 0.0, 0.15]), 1.0, 90)
        assert lifted or env.is_success(), env.scene.cube_position()
    finally:
        env.close()


def test_bimanual_action_moves_each_arm_by_its_own_block() -> None:
    env = make(environment="LiftCube-v0", robot="OpenArm-v0", observations=["state"])
    try:
        env.reset(seed=1)
        left = env.get_arm_ee_pose("left")["position"].copy()
        right = env.get_arm_ee_pose("right")["position"].copy()
        for _ in range(20):
            action = env.zero_action()
            action[env.action_spec.arm_slice("left")][:3] = (
                left + np.array([0.0, 0.0, 0.04]) - env.get_arm_ee_pose("left")["position"]
            )
            _, _, _, _, info = env.step(action)
        assert env.get_arm_ee_pose("left")["position"][2] > left[2] + 0.03
        assert np.linalg.norm(env.get_arm_ee_pose("right")["position"] - right) < 2e-3
        assert info["left.controller_warning"] == "none"
        assert info["right.controller_warning"] == "none"
        metadata = env.get_episode_metadata()
        assert metadata["arms"] == ["left", "right"]
    finally:
        env.close()
