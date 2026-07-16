"""Immutable normalized teleoperation snapshot shared by all transports."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

import numpy as np

from telephone.protocol.constants import PROTOCOL_VERSION


class TrackingState(str, Enum):
    TRACKING = "TRACKING"
    PAUSED = "PAUSED"
    STOPPED = "STOPPED"
    ERROR = "ERROR"
    ARCORE_UNSUPPORTED = "ARCORE_UNSUPPORTED"
    CAMERA_PERMISSION_REQUIRED = "CAMERA_PERMISSION_REQUIRED"


class TeleopEvent(str, Enum):
    POSE = "POSE"
    SESSION_STARTED = "SESSION_STARTED"
    SESSION_STOPPED = "SESSION_STOPPED"
    CLUTCH_PRESSED = "CLUTCH_PRESSED"
    CLUTCH_RELEASED = "CLUTCH_RELEASED"
    GRIPPER_CHANGED = "GRIPPER_CHANGED"
    ORIGIN_RESET = "ORIGIN_RESET"
    TRACKING_LOST = "TRACKING_LOST"
    EMERGENCY_STOP = "EMERGENCY_STOP"
    APP_BACKGROUND = "APP_BACKGROUND"


def _readonly_vector(value: np.ndarray, shape: tuple[int, ...], name: str) -> np.ndarray:
    result = np.asarray(value, dtype=np.float64).copy()
    if result.shape != shape or not np.all(np.isfinite(result)):
        raise ValueError(f"{name} must contain finite values with shape {shape}.")
    result.setflags(write=False)
    return result


@dataclass(frozen=True)
class TeleopSnapshot:
    packet_seq: int
    pose_seq: int
    received_timestamp_ns: int
    source_timestamp_ns: int | None
    session_id: str
    session_active: bool
    clutch: bool
    emergency_stop: bool
    position_m: np.ndarray = field(repr=False)
    orientation_xyzw: np.ndarray = field(repr=False)
    gripper: float
    tracking_state: TrackingState
    event: TeleopEvent
    protocol_version: int = PROTOCOL_VERSION

    def __post_init__(self) -> None:
        if self.protocol_version != PROTOCOL_VERSION:
            raise ValueError(f"Unsupported protocol version {self.protocol_version}.")
        if self.packet_seq < 0 or self.pose_seq < 0:
            raise ValueError("packet_seq and pose_seq must be non-negative.")
        if self.received_timestamp_ns < 0 or (
            self.source_timestamp_ns is not None and self.source_timestamp_ns < 0
        ):
            raise ValueError("Snapshot timestamps must be non-negative.")
        if not isinstance(self.session_id, str) or not self.session_id:
            raise ValueError("session_id must be a non-empty string.")
        position = _readonly_vector(self.position_m, (3,), "position_m")
        quaternion = _readonly_vector(self.orientation_xyzw, (4,), "orientation_xyzw")
        norm = float(np.linalg.norm(quaternion))
        if not 0.9 <= norm <= 1.1:
            raise ValueError("orientation_xyzw norm must be within [0.9, 1.1].")
        quaternion = quaternion / norm
        quaternion.setflags(write=False)
        if not np.isfinite(self.gripper) or not 0.0 <= self.gripper <= 1.0:
            raise ValueError("gripper must be finite and within [0, 1].")
        object.__setattr__(self, "position_m", position)
        object.__setattr__(self, "orientation_xyzw", quaternion)
        object.__setattr__(self, "tracking_state", TrackingState(self.tracking_state))
        object.__setattr__(self, "event", TeleopEvent(self.event))

    def as_dict(self) -> dict[str, object]:
        return {
            "type": "teleop_snapshot",
            "protocol_version": self.protocol_version,
            "packet_seq": self.packet_seq,
            "pose_seq": self.pose_seq,
            "received_timestamp_ns": self.received_timestamp_ns,
            "source_timestamp_ns": self.source_timestamp_ns,
            "session_id": self.session_id,
            "session_active": self.session_active,
            "clutch": self.clutch,
            "emergency_stop": self.emergency_stop,
            "position_m": self.position_m.tolist(),
            "orientation_xyzw": self.orientation_xyzw.tolist(),
            "gripper": self.gripper,
            "tracking_state": self.tracking_state.value,
            "event": self.event.value,
        }
