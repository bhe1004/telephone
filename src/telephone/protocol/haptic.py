"""Transport-independent haptic feedback contract."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from telephone.protocol.constants import HAPTIC_MODES, PROTOCOL_VERSION

MAX_WIRE_INTEGER = (1 << 63) - 1


@dataclass(frozen=True)
class HapticState:
    """A normalized feedback command shared by every phone transport.

    ``intensity`` is a unitless hint, not a physical actuator amplitude. Native
    clients may map it to amplitude; browser clients map it to timing patterns.
    """

    session_id: str
    feedback_seq: int
    source_timestamp_ns: int
    mode: str
    intensity: float
    ttl_ms: int
    protocol_version: int = PROTOCOL_VERSION

    def as_payload(self) -> dict[str, Any]:
        if self.mode not in HAPTIC_MODES:
            raise ValueError(f"Unsupported haptic mode {self.mode!r}.")
        if not isinstance(self.session_id, str) or not 16 <= len(self.session_id) <= 256:
            raise ValueError("Haptic session_id must contain 16 to 256 characters.")
        if self.protocol_version != PROTOCOL_VERSION:
            raise ValueError(f"Runtime requires haptic protocol version {PROTOCOL_VERSION}.")
        if (
            isinstance(self.feedback_seq, bool)
            or not isinstance(self.feedback_seq, int)
            or not 0 <= self.feedback_seq <= MAX_WIRE_INTEGER
            or isinstance(self.source_timestamp_ns, bool)
            or not isinstance(self.source_timestamp_ns, int)
            or not 0 <= self.source_timestamp_ns <= MAX_WIRE_INTEGER
            or isinstance(self.ttl_ms, bool)
            or not isinstance(self.ttl_ms, int)
            or not 1 <= self.ttl_ms <= 1000
        ):
            raise ValueError("Invalid haptic sequence, timestamp, or TTL.")
        if isinstance(self.intensity, bool) or not isinstance(self.intensity, (int, float)):
            raise ValueError("Haptic intensity must be numeric.")
        intensity = float(self.intensity)
        if not math.isfinite(intensity) or not 0.0 <= intensity <= 1.0:
            raise ValueError("Haptic intensity must be finite and within [0, 1].")
        if self.mode == "NONE" and intensity != 0.0:
            raise ValueError("NONE haptic mode requires zero intensity.")
        if self.mode != "NONE" and intensity <= 0.0:
            raise ValueError("Active haptic modes require positive intensity.")
        return {
            "type": "haptic_state",
            "protocol_version": self.protocol_version,
            "session_id": self.session_id,
            "feedback_seq": self.feedback_seq,
            "source_timestamp_ns": self.source_timestamp_ns,
            "mode": self.mode,
            "intensity": intensity,
            "ttl_ms": self.ttl_ms,
        }
