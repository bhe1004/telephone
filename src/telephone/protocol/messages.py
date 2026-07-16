"""Immutable control-plane messages shared by coordinator and mock app."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Any

from telephone.protocol.constants import PROTOCOL_VERSION, SESSION_CONFIG_VERSION


def _freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    return deepcopy(value)


def _thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw(item) for item in value]
    return deepcopy(value)


class ControlEventType(str, Enum):
    COORDINATOR_READY = "COORDINATOR_READY"
    APP_PAIRED = "APP_PAIRED"
    CATALOG_SENT = "CATALOG_SENT"
    START_SESSION_REQUESTED = "START_SESSION_REQUESTED"
    SESSION_STARTING = "SESSION_STARTING"
    SESSION_RUNNING = "SESSION_RUNNING"
    SESSION_FINISHING = "SESSION_FINISHING"
    SESSION_STOPPED = "SESSION_STOPPED"
    SESSION_ERROR = "SESSION_ERROR"


@dataclass(frozen=True)
class ControlEvent:
    sequence: int
    event: ControlEventType
    timestamp_ns: int
    pairing_session_id: str
    session_id: str | None = None
    request_id: str | None = None
    detail: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    protocol_version: int = PROTOCOL_VERSION

    def __post_init__(self) -> None:
        object.__setattr__(self, "detail", _freeze(self.detail))

    def as_dict(self) -> dict[str, Any]:
        return {
            "type": "control_event",
            "protocol_version": self.protocol_version,
            "sequence": self.sequence,
            "event": self.event.value,
            "timestamp_ns": self.timestamp_ns,
            "pairing_session_id": self.pairing_session_id,
            "session_id": self.session_id,
            "request_id": self.request_id,
            "detail": _thaw(self.detail),
        }


@dataclass(frozen=True)
class SessionStarted:
    session_id: str
    request_id: str
    state: str
    environment: str
    robot: str
    mode: str
    transport: Mapping[str, Any] | None = None
    session_config_version: int = SESSION_CONFIG_VERSION

    def __post_init__(self) -> None:
        if self.transport is not None:
            object.__setattr__(self, "transport", _freeze(self.transport))

    def as_dict(self) -> dict[str, Any]:
        result = {
            "type": "session_started",
            "protocol_version": PROTOCOL_VERSION,
            "session_config_version": self.session_config_version,
            "session_id": self.session_id,
            "request_id": self.request_id,
            "state": self.state,
            "environment": self.environment,
            "robot": self.robot,
            "mode": self.mode,
        }
        if self.transport is not None:
            result["transport"] = _thaw(self.transport)
        return result
