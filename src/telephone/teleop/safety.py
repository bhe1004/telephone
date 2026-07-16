"""Observable teleoperation safety state."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

import numpy as np


class SafetyState(str, Enum):
    DISCONNECTED = "DISCONNECTED"
    CONNECTED = "CONNECTED"
    READY = "READY"
    CONTROLLING = "CONTROLLING"
    PAUSED = "PAUSED"
    TIMEOUT = "TIMEOUT"
    E_STOPPED = "E_STOPPED"


@dataclass(frozen=True)
class SafetyDecision:
    state: SafetyState
    reason: str
    action: np.ndarray
    pose_applied: bool
