"""Telephone public package.

Importing this module must not start servers, load MuJoCo models, or import
LeRobot/Pinocchio runtime integrations.
"""

from telephone.envs import build_environment_registry
from telephone.robots import build_robot_registry
from telephone.version import __version__


def list_environments() -> tuple[str, ...]:
    """Return registered environment IDs without constructing a simulation."""
    return build_environment_registry().ids()


def list_robots(*, environment: str | None = None) -> tuple[str, ...]:
    """Return all robot IDs, or only robots compatible with an environment."""
    robot_registry = build_robot_registry()
    if environment is None:
        return robot_registry.ids()
    registration = build_environment_registry().get(environment)
    return tuple(
        robot_id for robot_id in robot_registry.ids() if robot_id in registration.compatible_robot_ids
    )


def list_observations(*, environment: str, robot: str) -> tuple[dict[str, object], ...]:
    """Return the immutable observation catalog for a compatible pair."""
    environment_registration = build_environment_registry().get(environment)
    robot_registration = build_robot_registry().get(robot)
    if robot not in environment_registration.compatible_robot_ids:
        from telephone.errors import RegistryError

        raise RegistryError(f"Robot {robot!r} is not compatible with environment {environment!r}.")
    missing = (
        environment_registration.required_robot_capabilities - robot_registration.description.capabilities
    )
    if missing:
        from telephone.errors import RegistryError

        raise RegistryError(f"Robot {robot!r} lacks required capabilities: {sorted(missing)}.")
    options = environment_registration.observations_for(robot_registration.description)
    return tuple(option.as_dict() for option in options)


__all__ = ["__version__", "list_environments", "list_observations", "list_robots"]
