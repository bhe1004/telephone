"""Built-in robot composition root."""

from telephone.robots.base import RobotDescription, RobotRuntime
from telephone.robots.registry import RobotRegistry


def build_robot_registry() -> RobotRegistry:
    from telephone.robots.franka import register_franka

    registry = RobotRegistry()
    register_franka(registry)
    return registry


__all__ = ["RobotDescription", "RobotRuntime", "build_robot_registry"]
