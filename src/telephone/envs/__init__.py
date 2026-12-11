"""Environment composition root."""

from telephone.envs.base.registry import EnvironmentRegistry


def build_environment_registry() -> EnvironmentRegistry:
    """Build a fresh registry without mutable module-level state."""
    from telephone.envs.task.lift_cube import register as register_lift_cube

    registry = EnvironmentRegistry()
    register_lift_cube(registry)
    return registry


__all__ = ["build_environment_registry"]
