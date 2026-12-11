"""Built-in robot composition root."""

from telephone.robots.base import MujocoRobotRuntime, RobotDescription, RobotRuntime
from telephone.robots.registry import RobotRegistry


def build_robot_registry() -> RobotRegistry:
    from telephone.plugins import ROBOT_ENTRY_POINT_GROUP, load_plugins
    from telephone.robots.franka import register_franka

    registry = RobotRegistry()
    register_franka(registry)
    load_plugins(ROBOT_ENTRY_POINT_GROUP, registry)
    return registry


__all__ = [
    "MujocoRobotRuntime",
    "RobotDescription",
    "RobotRuntime",
    "build_robot_registry",
]
