from __future__ import annotations

import numpy as np
import pytest

from telephone.control.kinematics import _limit_repulsion_term
from telephone.environment import make
from telephone.robots.franka import FRANKA_HOME_Q
from telephone.teleop.action_adapter import PhoneActionAdapter
from telephone.teleop.safety import SafetyState


@pytest.fixture
def lift_cube():
    env = make(environment="LiftCube-v0", robot="Franka-v0", observations=["state"])
    env.reset(seed=0)
    yield env
    env.close()


def test_joint_targets_ramp_across_physics_steps(lift_cube) -> None:
    controller = lift_cube.controller
    commanded: list[np.ndarray] = []
    original = controller.joint_controller.apply

    def capture(target, velocity=None):
        commanded.append(np.asarray(target, dtype=np.float64).copy())
        original(target, velocity)

    controller.joint_controller.apply = capture
    action = lift_cube.zero_action()
    action[0] = 0.02
    lift_cube.step(action)
    lift_cube.step(action)

    steps = controller.config.physics_steps_per_action
    second = np.asarray(commanded[steps:])
    increments = np.diff(second, axis=0)
    # Evenly spaced points on one line: no single physics step carries the jump.
    np.testing.assert_allclose(increments, np.broadcast_to(increments[0], increments.shape), atol=1e-9)
    np.testing.assert_allclose(second[-1], controller._commanded_joint_target, atol=1e-12)


def test_reset_forgets_the_previous_episode_target(lift_cube) -> None:
    action = lift_cube.zero_action()
    action[0] = 0.02
    lift_cube.step(action)
    assert lift_cube.controller._commanded_joint_target is not None

    lift_cube.reset(seed=1)

    assert lift_cube.controller._commanded_joint_target is None
    assert lift_cube.controller._last_joint_target is None


def test_step_info_reports_kinematic_margins(lift_cube) -> None:
    _, _, _, _, info = lift_cube.step(lift_cube.zero_action())

    assert info["controller_warning"] == "none"
    assert info["controller_self_collision"] is False
    assert info["controller_joint_limit_margin_rad"] > 0.05
    assert info["controller_min_singular_value"] > 0.02


def test_self_collision_ignores_the_gripper_but_catches_a_folded_arm(lift_cube) -> None:
    kinematics = lift_cube.controller.kinematics

    assert kinematics.self_collision(FRANKA_HOME_Q) is False
    assert kinematics.self_collision(np.array([0.0, 1.7, 0.0, -3.0, 2.8, 0.5, 0.0])) is True


def test_controller_holds_the_last_safe_target_instead_of_a_self_colliding_one(lift_cube) -> None:
    controller = lift_cube.controller
    lift_cube.step(lift_cube.zero_action())
    safe = controller._last_joint_target.copy()
    controller.kinematics.self_collision = lambda _q: True

    _, _, _, _, info = lift_cube.step(lift_cube.zero_action())

    assert info["controller_warning"] == "self_collision"
    np.testing.assert_allclose(controller._commanded_joint_target, safe)


def test_limit_repulsion_pushes_only_near_a_limit() -> None:
    lower = np.full(7, -1.0)
    upper = np.full(7, 1.0)
    q = np.array([-0.95, 0.0, 0.95, -1.0, 1.0, 0.5, -0.8])
    push = _limit_repulsion_term(q, lower, upper, margin=0.15, gain=0.5)

    assert push[0] > 0.0 and push[3] > push[0]
    assert push[2] < 0.0 and push[4] < push[2]
    assert push[1] == 0.0 and push[5] == 0.0 and push[6] == 0.0


def test_adapter_explains_controller_warnings_only_while_controlling(lift_cube) -> None:
    adapter = PhoneActionAdapter()
    adapter.state = SafetyState.CONTROLLING
    adapter.reason = "tracking"

    adapter.annotate_controller_warning("joint_limit")
    assert adapter.reason == "tracking_joint_limit"
    adapter.reason = "tracking"
    adapter.annotate_controller_warning("none")
    adapter.annotate_controller_warning(None)
    assert adapter.reason == "tracking"

    adapter.state = SafetyState.PAUSED
    adapter.reason = "release_clutch_to_resume"
    adapter.annotate_controller_warning("near_singularity")
    assert adapter.reason == "release_clutch_to_resume"
