"""Field-level START_SESSION validation and immutable session configuration."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Any

from telephone.coordinator.catalog import RuntimeCatalog
from telephone.errors import RequestValidationError
from telephone.protocol.constants import (
    MAX_DATASET_NAME_LENGTH,
    MAX_EPISODES,
    MAX_REQUEST_ID_LENGTH,
    MAX_TASK_LENGTH,
    PROTOCOL_VERSION,
    SESSION_CONFIG_VERSION,
    SESSION_MODES,
)

DATASET_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
BASE_FIELDS = {
    "type",
    "protocol_version",
    "session_config_version",
    "request_id",
    "environment",
    "robot",
    "mode",
    "haptics_enabled",
    "observations",
    "task",
    "episodes",
    "dataset_profile",
    "dataset_name",
}
RECORD_FIELDS = {"task", "episodes", "dataset_profile", "dataset_name"}


class SessionMode(str, Enum):
    TELEOP = "teleop"
    RECORD = "record"


@dataclass(frozen=True)
class FieldError:
    field: str
    code: str
    message: str
    allowed: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, object]:
        result: dict[str, object] = {
            "field": self.field,
            "code": self.code,
            "message": self.message,
        }
        if self.allowed:
            result["allowed"] = list(self.allowed)
        return result


@dataclass(frozen=True)
class SessionConfig:
    request_id: str
    environment: str
    robot: str
    mode: SessionMode
    haptics_enabled: bool
    observations: tuple[str, ...]
    task: str | None = None
    episodes: int | None = None
    dataset_profile: str | None = None
    dataset_name: str | None = None
    protocol_version: int = PROTOCOL_VERSION
    session_config_version: int = SESSION_CONFIG_VERSION

    def as_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "protocol_version": self.protocol_version,
            "session_config_version": self.session_config_version,
            "request_id": self.request_id,
            "environment": self.environment,
            "robot": self.robot,
            "mode": self.mode.value,
            "haptics_enabled": self.haptics_enabled,
            "observations": list(self.observations),
        }
        if self.mode is SessionMode.RECORD:
            result.update(
                {
                    "task": self.task,
                    "episodes": self.episodes,
                    "dataset_profile": self.dataset_profile,
                    "dataset_name": self.dataset_name,
                }
            )
        return result


def _field_string(
    payload: Mapping[str, Any],
    field: str,
    errors: list[FieldError],
    *,
    maximum: int | None = None,
) -> str | None:
    value = payload.get(field)
    if not isinstance(value, str) or not value.strip():
        errors.append(FieldError(field, "invalid_type", "Must be a non-empty string."))
        return None
    normalized = value.strip()
    if maximum is not None and len(normalized) > maximum:
        errors.append(FieldError(field, "too_long", f"Must contain at most {maximum} characters."))
        return None
    return normalized


def validate_start_session(payload: object, catalog: RuntimeCatalog) -> SessionConfig:
    errors: list[FieldError] = []
    if not isinstance(payload, Mapping):
        raise RequestValidationError(
            "START_SESSION must be a JSON object.",
            field_errors=(FieldError("$", "invalid_type", "Expected an object.").as_dict(),),
        )

    unknown_fields = sorted(
        (field for field in payload if not isinstance(field, str) or field not in BASE_FIELDS),
        key=str,
    )
    for field in unknown_fields:
        errors.append(
            FieldError(
                str(field),
                "unknown_field",
                "This field is not app-configurable.",
            )
        )
    if payload.get("type") != "start_session":
        errors.append(FieldError("type", "invalid_value", "Must be 'start_session'."))
    protocol_version = payload.get("protocol_version")
    if (
        isinstance(protocol_version, bool)
        or not isinstance(protocol_version, int)
        or protocol_version != PROTOCOL_VERSION
    ):
        errors.append(
            FieldError(
                "protocol_version",
                "unsupported_version",
                f"Runtime requires protocol version {PROTOCOL_VERSION}.",
                (str(PROTOCOL_VERSION),),
            )
        )
    session_config_version = payload.get("session_config_version")
    if (
        isinstance(session_config_version, bool)
        or not isinstance(session_config_version, int)
        or session_config_version != SESSION_CONFIG_VERSION
    ):
        errors.append(
            FieldError(
                "session_config_version",
                "unsupported_version",
                f"Runtime requires session config version {SESSION_CONFIG_VERSION}.",
                (str(SESSION_CONFIG_VERSION),),
            )
        )

    request_id = _field_string(payload, "request_id", errors, maximum=MAX_REQUEST_ID_LENGTH)
    environment = _field_string(payload, "environment", errors)
    robot = _field_string(payload, "robot", errors)
    mode_value = payload.get("mode")
    mode: SessionMode | None = None
    if mode_value not in SESSION_MODES:
        errors.append(
            FieldError(
                "mode",
                "invalid_choice",
                "Unsupported session mode.",
                SESSION_MODES,
            )
        )
    else:
        mode = SessionMode(mode_value)
    haptics_enabled = payload.get("haptics_enabled")
    if not isinstance(haptics_enabled, bool):
        errors.append(FieldError("haptics_enabled", "invalid_type", "Must be a boolean."))
    elif haptics_enabled and not catalog.capabilities.haptic_modes:
        errors.append(
            FieldError(
                "haptics_enabled",
                "unsupported_capability",
                "Haptic feedback is not available in this runtime.",
                ("false",),
            )
        )

    if environment is not None and environment not in catalog.environment_ids:
        errors.append(
            FieldError(
                "environment",
                "unknown_id",
                "Environment is not available.",
                catalog.environment_ids,
            )
        )
    if robot is not None and robot not in catalog.robot_ids:
        errors.append(FieldError("robot", "unknown_id", "Robot is not available.", catalog.robot_ids))
    pair_supported = (
        environment is not None
        and robot is not None
        and environment in catalog.environment_ids
        and robot in catalog.robot_ids
        and catalog.supports_pair(environment, robot)
    )
    if environment in catalog.environment_ids and robot in catalog.robot_ids and not pair_supported:
        compatible = tuple(item.robot for item in catalog.compatible_pairs if item.environment == environment)
        errors.append(
            FieldError(
                "robot",
                "incompatible_pair",
                f"Robot is not compatible with {environment}.",
                compatible,
            )
        )

    observations: tuple[str, ...] = ()
    task: str | None = None
    episodes: int | None = None
    dataset_profile: str | None = None
    dataset_name: str | None = None
    observations_provided = "observations" in payload
    raw_observations = payload.get("observations")
    if not observations_provided and pair_supported:
        observations = tuple(
            option.id
            for option in catalog.observations_for(environment, robot)
            if option.default or option.required
        )
    elif (
        not isinstance(raw_observations, list)
        or not raw_observations
        or any(not isinstance(item, str) or not item for item in raw_observations)
    ):
        errors.append(
            FieldError(
                "observations",
                "invalid_type",
                "Must be a non-empty list of observation IDs.",
            )
        )
    elif len(set(raw_observations)) != len(raw_observations):
        errors.append(FieldError("observations", "duplicate_value", "Observation IDs must be unique."))
    elif pair_supported:
        options = catalog.observations_for(environment, robot)
        available = tuple(item.id for item in options)
        unknown = sorted(set(raw_observations) - set(available))
        missing = sorted(item.id for item in options if item.required and item.id not in raw_observations)
        if unknown:
            errors.append(
                FieldError(
                    "observations",
                    "unknown_id",
                    f"Unsupported observations: {unknown}.",
                    available,
                )
            )
        if missing:
            errors.append(
                FieldError(
                    "observations",
                    "missing_required",
                    f"Required observations are missing: {missing}.",
                    available,
                )
            )
        if not unknown and not missing:
            selected = set(raw_observations)
            observations = tuple(item.id for item in options if item.id in selected)
    if mode is SessionMode.TELEOP:
        for field in sorted(RECORD_FIELDS & set(payload)):
            errors.append(
                FieldError(
                    field,
                    "not_available_in_mode",
                    "Teleoperation mode does not accept recording fields.",
                )
            )
    elif mode is SessionMode.RECORD:
        task = _field_string(payload, "task", errors, maximum=MAX_TASK_LENGTH)
        raw_episodes = payload.get("episodes")
        if (
            isinstance(raw_episodes, bool)
            or not isinstance(raw_episodes, int)
            or not 1 <= raw_episodes <= MAX_EPISODES
        ):
            errors.append(
                FieldError(
                    "episodes",
                    "out_of_range",
                    f"Must be an integer from 1 to {MAX_EPISODES}.",
                )
            )
        else:
            episodes = raw_episodes
        dataset_profile = _field_string(payload, "dataset_profile", errors)
        if dataset_profile is not None and dataset_profile not in catalog.dataset_profiles:
            errors.append(
                FieldError(
                    "dataset_profile",
                    "unknown_id",
                    "Dataset profile is not available.",
                    catalog.dataset_profiles,
                )
            )
        dataset_name = _field_string(payload, "dataset_name", errors, maximum=MAX_DATASET_NAME_LENGTH)
        if dataset_name is not None and DATASET_NAME_PATTERN.fullmatch(dataset_name) is None:
            errors.append(
                FieldError(
                    "dataset_name",
                    "invalid_format",
                    "Use letters, numbers, dot, underscore, or hyphen; start with a letter or number.",
                )
            )

    if errors:
        raise RequestValidationError(
            "START_SESSION request is invalid.",
            field_errors=tuple(item.as_dict() for item in errors),
        )
    assert request_id is not None
    assert environment is not None
    assert robot is not None
    assert mode is not None
    assert isinstance(haptics_enabled, bool)
    return SessionConfig(
        request_id=request_id,
        environment=environment,
        robot=robot,
        mode=mode,
        haptics_enabled=haptics_enabled,
        observations=observations,
        task=task,
        episodes=episodes,
        dataset_profile=dataset_profile,
        dataset_name=dataset_name,
    )
