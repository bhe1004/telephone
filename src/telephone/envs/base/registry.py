"""Environment registrations independent of concrete tasks."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from telephone.envs.base.environment import TelephoneEnvironment
from telephone.envs.base.specs import ObservationOption
from telephone.errors import RegistryError
from telephone.robots.base import RobotDescription

EnvironmentFactory = Callable[..., TelephoneEnvironment]


@dataclass(frozen=True)
class EnvironmentRegistration:
    id: str
    version: int
    display_name: str
    factory: EnvironmentFactory
    compatible_robot_ids: frozenset[str]
    required_robot_capabilities: frozenset[str]
    observations: tuple[ObservationOption, ...]
    #: Arm controllers the environment accepts through its ``controller`` keyword.
    #: Empty means the environment picks its own and takes no such keyword.
    controller_ids: frozenset[str] = frozenset()
    #: Observations for one robot, when they depend on it (the state vector
    #: grows with the arm's joint count). None means ``observations`` for all.
    observation_builder: Callable[[RobotDescription], tuple[ObservationOption, ...]] | None = None

    def observations_for(self, robot: RobotDescription) -> tuple[ObservationOption, ...]:
        if self.observation_builder is None:
            return self.observations
        return self.observation_builder(robot)


class EnvironmentRegistry:
    def __init__(self) -> None:
        self._registrations: dict[str, EnvironmentRegistration] = {}

    def register(self, registration: EnvironmentRegistration) -> None:
        if registration.id in self._registrations:
            raise RegistryError(f"Environment {registration.id!r} is already registered.")
        self._registrations[registration.id] = registration

    def get(self, environment_id: str) -> EnvironmentRegistration:
        try:
            return self._registrations[environment_id]
        except KeyError as error:
            raise RegistryError(
                f"Unknown environment {environment_id!r}.",
                hint=f"Available environments: {list(self.ids())}.",
            ) from error

    def ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._registrations))

    def registrations(self) -> tuple[EnvironmentRegistration, ...]:
        return tuple(self._registrations[item] for item in self.ids())

    def create(self, environment_id: str, **kwargs: Any) -> TelephoneEnvironment:
        return self.get(environment_id).factory(**kwargs)
