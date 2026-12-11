"""Build the app-visible catalog from actual environment and robot registries."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from telephone.envs import build_environment_registry
from telephone.envs.base.specs import ObservationOption
from telephone.protocol.constants import HAPTIC_MODES, PROTOCOL_VERSION, SESSION_CONFIG_VERSION, SESSION_MODES
from telephone.robots import build_robot_registry


@dataclass(frozen=True)
class EnvironmentDescriptor:
    id: str
    label: str
    version: int

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "label": self.label, "version": self.version}


@dataclass(frozen=True)
class RobotDescriptor:
    id: str
    label: str
    version: int
    capabilities: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "version": self.version,
            "capabilities": list(self.capabilities),
        }


@dataclass(frozen=True)
class CompatiblePair:
    environment: str
    robot: str

    def as_dict(self) -> dict[str, str]:
        return {"environment": self.environment, "robot": self.robot}


@dataclass(frozen=True)
class PairObservations:
    environment: str
    robot: str
    options: tuple[ObservationOption, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "environment": self.environment,
            "robot": self.robot,
            "options": [option.as_dict() for option in self.options],
        }


@dataclass(frozen=True)
class RuntimeCapabilities:
    modes: tuple[str, ...]
    transports: tuple[str, ...]
    haptic_modes: tuple[str, ...]

    def as_dict(self) -> dict[str, list[str]]:
        return {
            "modes": list(self.modes),
            "transports": list(self.transports),
            "haptic_modes": list(self.haptic_modes),
        }


@dataclass(frozen=True)
class RuntimeCatalog:
    environments: tuple[EnvironmentDescriptor, ...]
    robots: tuple[RobotDescriptor, ...]
    compatible_pairs: tuple[CompatiblePair, ...]
    observations_by_pair: tuple[PairObservations, ...]
    dataset_profiles: tuple[str, ...]
    capabilities: RuntimeCapabilities
    protocol_version: int = PROTOCOL_VERSION
    session_config_version: int = SESSION_CONFIG_VERSION

    def as_dict(self) -> dict[str, Any]:
        return {
            "type": "runtime_catalog",
            "protocol_version": self.protocol_version,
            "session_config_version": self.session_config_version,
            "environments": [item.as_dict() for item in self.environments],
            "robots": [item.as_dict() for item in self.robots],
            "compatible_pairs": [item.as_dict() for item in self.compatible_pairs],
            "observations_by_pair": [item.as_dict() for item in self.observations_by_pair],
            "dataset_profiles": list(self.dataset_profiles),
            "capabilities": self.capabilities.as_dict(),
        }

    @property
    def environment_ids(self) -> tuple[str, ...]:
        return tuple(item.id for item in self.environments)

    @property
    def robot_ids(self) -> tuple[str, ...]:
        return tuple(item.id for item in self.robots)

    def supports_pair(self, environment: str, robot: str) -> bool:
        return any(item.environment == environment and item.robot == robot for item in self.compatible_pairs)

    def observations_for(self, environment: str, robot: str) -> tuple[ObservationOption, ...]:
        for item in self.observations_by_pair:
            if item.environment == environment and item.robot == robot:
                return item.options
        return ()


def build_runtime_catalog(
    *,
    dataset_profiles: tuple[str, ...] = ("default",),
    transports: tuple[str, ...] = (),
    haptic_modes: tuple[str, ...] = (),
) -> RuntimeCatalog:
    environment_registry = build_environment_registry()
    robot_registry = build_robot_registry()
    pairs: list[CompatiblePair] = []
    observations: list[PairObservations] = []

    for environment in environment_registry.registrations():
        for robot_id in sorted(environment.compatible_robot_ids):
            if robot_id not in robot_registry.ids():
                continue
            robot = robot_registry.get(robot_id).description
            if not environment.required_robot_capabilities <= robot.capabilities:
                continue
            pairs.append(CompatiblePair(environment=environment.id, robot=robot_id))
            observations.append(
                PairObservations(
                    environment=environment.id,
                    robot=robot_id,
                    options=environment.observations_for(robot),
                )
            )

    environment_ids = {item.environment for item in pairs}
    robot_ids = {item.robot for item in pairs}
    environments = tuple(
        EnvironmentDescriptor(
            id=item.id,
            label=item.display_name,
            version=item.version + 1,
        )
        for item in environment_registry.registrations()
        if item.id in environment_ids
    )
    robots = tuple(
        RobotDescriptor(
            id=item.description.id,
            label=item.description.display_name,
            version=item.description.version + 1,
            capabilities=tuple(sorted(item.description.capabilities)),
        )
        for item in robot_registry.registrations()
        if item.description.id in robot_ids
    )
    if not pairs:
        raise RuntimeError("Telephone has no constructible environment/robot pairs.")
    if not dataset_profiles or any(not item for item in dataset_profiles):
        raise ValueError("At least one non-empty dataset profile is required.")
    if len(set(dataset_profiles)) != len(dataset_profiles):
        raise ValueError("Dataset profile IDs must be unique.")
    if len(set(haptic_modes)) != len(haptic_modes) or any(mode not in HAPTIC_MODES for mode in haptic_modes):
        raise ValueError("Haptic modes must be unique supported protocol modes.")
    return RuntimeCatalog(
        environments=environments,
        robots=robots,
        compatible_pairs=tuple(pairs),
        observations_by_pair=tuple(observations),
        dataset_profiles=tuple(dataset_profiles),
        capabilities=RuntimeCapabilities(
            modes=SESSION_MODES,
            transports=tuple(transports),
            haptic_modes=tuple(haptic_modes),
        ),
    )
