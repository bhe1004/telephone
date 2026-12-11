"""Stable public environment factory for teleoperation and policy integration."""

from __future__ import annotations

from typing import Any

from telephone.control.selection import DEFAULT_CONTROLLER
from telephone.envs import build_environment_registry
from telephone.envs.base.environment import TelephoneEnvironment
from telephone.errors import RegistryError
from telephone.robots import build_robot_registry


def make(
    *,
    environment: str,
    robot: str,
    observations: list[str] | tuple[str, ...] | None = None,
    render_mode: str | None = None,
    controller: str | None = None,
    **kwargs: Any,
) -> TelephoneEnvironment:
    """Create one validated environment/robot pair without Gymnasium.

    ``controller`` selects the arm controller where the environment offers a
    choice. Environments that do not are created with their own controller, so
    asking them for the default is accepted and anything else is an error.
    """
    environment_registry = build_environment_registry()
    robot_registry = build_robot_registry()
    environment_registration = environment_registry.get(environment)
    robot_registration = robot_registry.get(robot)
    if robot not in environment_registration.compatible_robot_ids:
        raise RegistryError(
            f"Robot {robot!r} is not compatible with environment {environment!r}.",
            hint=f"Compatible robots: {sorted(environment_registration.compatible_robot_ids)}.",
        )
    missing_capabilities = (
        environment_registration.required_robot_capabilities - robot_registration.description.capabilities
    )
    if missing_capabilities:
        raise RegistryError(f"Robot {robot!r} lacks required capabilities: {sorted(missing_capabilities)}.")
    if controller is not None:
        if environment_registration.controller_ids:
            if controller not in environment_registration.controller_ids:
                raise RegistryError(
                    f"Environment {environment!r} does not support controller {controller!r}.",
                    hint=f"Supported controllers: {sorted(environment_registration.controller_ids)}.",
                )
            kwargs["controller"] = controller
        elif controller != DEFAULT_CONTROLLER:
            raise RegistryError(
                f"Environment {environment!r} does not offer a controller choice.",
                hint=f"Leave the controller at {DEFAULT_CONTROLLER!r} for this environment.",
            )
    return environment_registry.create(
        environment,
        robot_id=robot,
        robot_registry=robot_registry,
        observations=observations,
        render_mode=render_mode,
        **kwargs,
    )


__all__ = ["make", "TelephoneEnvironment"]
