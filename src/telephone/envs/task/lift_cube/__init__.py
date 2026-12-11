"""LiftCube-v0 task registration."""

from __future__ import annotations

from typing import Any

from telephone.control.selection import CONTROLLER_IDS
from telephone.envs.base.registry import (
    EnvironmentRegistration,
    EnvironmentRegistry,
)
from telephone.envs.task.lift_cube.layout import LIFT_CUBE_LAYOUTS
from telephone.envs.task.lift_cube.observations import lift_cube_observations
from telephone.robots.franka import FRANKA_DESCRIPTION


def _create_environment(**kwargs: Any):
    from telephone.envs.task.lift_cube.environment import LiftCubeEnvironment

    return LiftCubeEnvironment(**kwargs)


def register(registry: EnvironmentRegistry) -> None:
    registry.register(
        EnvironmentRegistration(
            id="LiftCube-v0",
            version=0,
            display_name="Lift Cube",
            factory=_create_environment,
            compatible_robot_ids=frozenset(LIFT_CUBE_LAYOUTS),
            required_robot_capabilities=frozenset({"cartesian_pose_control", "parallel_gripper"}),
            observations=lift_cube_observations(FRANKA_DESCRIPTION),
            controller_ids=frozenset(CONTROLLER_IDS),
            observation_builder=lift_cube_observations,
        )
    )
