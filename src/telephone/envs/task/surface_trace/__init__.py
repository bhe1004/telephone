"""SurfaceTrace-v0 task registration."""

from __future__ import annotations

from typing import Any

from telephone.envs.base.registry import (
    EnvironmentRegistration,
    EnvironmentRegistry,
)
from telephone.envs.task.surface_trace.observations import SURFACE_TRACE_OBSERVATIONS


def _create_environment(**kwargs: Any):
    from telephone.envs.task.surface_trace.environment import SurfaceTraceEnvironment

    return SurfaceTraceEnvironment(**kwargs)


def make_surface_trace(*, robot: str = "Franka-v0", **kwargs: Any):
    """Build SurfaceTrace-v0 without putting it in the shipped catalog.

    The task exists for haptic-rendering experiments, not for onboarding, and the
    public catalog is part of the app pairing contract. Registering it there would
    change what every paired phone is offered, so research code asks for it by
    name instead.
    """
    from telephone.robots import build_robot_registry

    registry = EnvironmentRegistry()
    register(registry)
    return registry.create(
        "SurfaceTrace-v0",
        robot_id=robot,
        robot_registry=build_robot_registry(),
        **kwargs,
    )


def register(registry: EnvironmentRegistry) -> None:
    registry.register(
        EnvironmentRegistration(
            id="SurfaceTrace-v0",
            version=0,
            display_name="Surface Trace",
            factory=_create_environment,
            compatible_robot_ids=frozenset({"Franka-v0"}),
            required_robot_capabilities=frozenset({"cartesian_pose_control"}),
            observations=SURFACE_TRACE_OBSERVATIONS,
        )
    )
