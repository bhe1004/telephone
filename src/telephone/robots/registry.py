"""Robot registry with no process-global mutable state."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from telephone.errors import RegistryError
from telephone.robots.base import RobotDescription, RobotRuntime
from telephone.robots.models import RobotModelFactory

RobotFactory = Callable[..., RobotRuntime]


@dataclass(frozen=True)
class RobotRegistration:
    description: RobotDescription
    factory: RobotFactory
    #: Builds the robot-only MuJoCo spec a task scene attaches. None for a robot
    #: whose factory brings its own model (or drives hardware).
    model: RobotModelFactory | None = None


class RobotRegistry:
    def __init__(self) -> None:
        self._registrations: dict[str, RobotRegistration] = {}

    def register(self, registration: RobotRegistration) -> None:
        robot_id = registration.description.id
        if robot_id in self._registrations:
            raise RegistryError(f"Robot {robot_id!r} is already registered.")
        self._registrations[robot_id] = registration

    def get(self, robot_id: str) -> RobotRegistration:
        try:
            return self._registrations[robot_id]
        except KeyError as error:
            raise RegistryError(
                f"Unknown robot {robot_id!r}.",
                hint=f"Available robots: {list(self.ids())}.",
            ) from error

    def ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._registrations))

    def registrations(self) -> tuple[RobotRegistration, ...]:
        return tuple(self._registrations[item] for item in self.ids())

    def create(self, robot_id: str, **kwargs: Any) -> RobotRuntime:
        return self.get(robot_id).factory(**kwargs)
