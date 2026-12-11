"""Environment composition root."""

from telephone.envs.base.registry import EnvironmentRegistry


def build_environment_registry() -> EnvironmentRegistry:
    """Build a fresh registry without mutable module-level state."""
    from telephone.envs.task.lift_cube import register as register_lift_cube
    from telephone.plugins import ENVIRONMENT_ENTRY_POINT_GROUP, load_plugins

    registry = EnvironmentRegistry()
    register_lift_cube(registry)
    load_plugins(ENVIRONMENT_ENTRY_POINT_GROUP, registry)
    return registry


__all__ = ["build_environment_registry"]
