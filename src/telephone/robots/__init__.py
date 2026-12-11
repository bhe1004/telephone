"""Built-in robot composition root."""

from telephone.robots.base import MujocoRobotRuntime, RobotDescription, RobotRuntime
from telephone.robots.registry import RobotRegistry


def build_robot_registry() -> RobotRegistry:
    from telephone.plugins import ROBOT_ENTRY_POINT_GROUP, load_plugins
    from telephone.robots.franka import register_franka
    from telephone.robots.openarm import register_openarm
    from telephone.robots.so101 import register_so101
    from telephone.robots.ur5e import register_ur5e

    registry = RobotRegistry()
    register_franka(registry)
    register_ur5e(registry)
    register_so101(registry)
    register_openarm(registry)
    load_plugins(ROBOT_ENTRY_POINT_GROUP, registry)
    return registry


__all__ = [
    "MujocoRobotRuntime",
    "RobotDescription",
    "RobotRuntime",
    "build_robot_registry",
]
