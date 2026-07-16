"""Map stable contact state to rate-bounded haptic commands."""

from __future__ import annotations

import math
from dataclasses import dataclass

from telephone.haptics.state import RobotContactState


@dataclass(frozen=True)
class HapticMapperConfig:
    heartbeat_s: float = 0.10
    ttl_ms: int = 250
    intensity_delta: float = 0.10
    minimum_update_interval_s: float = 0.05
    smoothing_alpha: float = 0.25
    body_on_force_n: float = 8.0
    grasp_on_force_n: float = 2.0
    body_saturation_force_n: float = 80.0
    grasp_saturation_force_n: float = 20.0
    body_min_intensity: float = 0.35
    grasp_min_intensity: float = 0.25
    grasp_max_intensity: float = 0.70

    def __post_init__(self) -> None:
        if self.heartbeat_s <= 0.0 or not 1 <= self.ttl_ms <= 1000:
            raise ValueError("Haptic heartbeat and TTL must be positive.")
        if self.heartbeat_s >= self.ttl_ms / 1000.0:
            raise ValueError("Haptic heartbeat must be shorter than TTL.")
        if not 0.0 < self.intensity_delta <= 1.0 or self.minimum_update_interval_s < 0.0:
            raise ValueError("Invalid haptic update rate configuration.")
        if not 0.0 < self.smoothing_alpha <= 1.0:
            raise ValueError("smoothing_alpha must be within (0, 1].")
        if (
            self.body_on_force_n < 0.0
            or self.grasp_on_force_n < 0.0
            or self.body_saturation_force_n <= self.body_on_force_n
            or self.grasp_saturation_force_n <= self.grasp_on_force_n
        ):
            raise ValueError("Saturation forces must exceed detector on-threshold defaults.")
        if not 0.0 < self.body_min_intensity <= 1.0:
            raise ValueError("body_min_intensity must be within (0, 1].")
        if not 0.0 < self.grasp_min_intensity <= self.grasp_max_intensity <= 1.0:
            raise ValueError("Invalid grasp intensity range.")


@dataclass(frozen=True)
class HapticCommand:
    mode: str
    intensity: float
    ttl_ms: int


class HapticMapper:
    def __init__(self, config: HapticMapperConfig | None = None) -> None:
        self.config = HapticMapperConfig() if config is None else config
        self.reset()

    def reset(self) -> None:
        self._mode: str | None = None
        self._smoothed_intensity = 0.0
        self._last_sent_intensity = 0.0
        self._last_sent_at: float | None = None

    @staticmethod
    def _force_intensity(
        force_n: float,
        *,
        on_force_n: float,
        saturation_force_n: float,
        minimum: float,
        maximum: float,
    ) -> float:
        normalized = (force_n - on_force_n) / (saturation_force_n - on_force_n)
        normalized = min(1.0, max(0.0, normalized))
        return minimum + (maximum - minimum) * math.sqrt(normalized)

    def update(self, contact: RobotContactState, *, now: float) -> HapticCommand | None:
        if contact.body_collision:
            mode = "BODY_COLLISION"
            target = self._force_intensity(
                contact.body_force_n,
                on_force_n=self.config.body_on_force_n,
                saturation_force_n=self.config.body_saturation_force_n,
                minimum=self.config.body_min_intensity,
                maximum=1.0,
            )
        elif contact.grasp_hold:
            mode = "GRASP_HOLD"
            target = self._force_intensity(
                contact.grasp_force_n,
                on_force_n=self.config.grasp_on_force_n,
                saturation_force_n=self.config.grasp_saturation_force_n,
                minimum=self.config.grasp_min_intensity,
                maximum=self.config.grasp_max_intensity,
            )
        else:
            mode = "NONE"
            target = 0.0

        transition = mode != self._mode
        if transition:
            self._mode = mode
            self._smoothed_intensity = target
        elif mode == "NONE":
            self._smoothed_intensity = 0.0
        else:
            alpha = self.config.smoothing_alpha
            self._smoothed_intensity += alpha * (target - self._smoothed_intensity)

        elapsed = math.inf if self._last_sent_at is None else now - self._last_sent_at
        intensity_changed = (
            abs(self._smoothed_intensity - self._last_sent_intensity) >= self.config.intensity_delta
            and elapsed >= self.config.minimum_update_interval_s
        )
        heartbeat_due = elapsed >= self.config.heartbeat_s
        if not (transition or intensity_changed or heartbeat_due):
            return None
        self._last_sent_at = now
        self._last_sent_intensity = self._smoothed_intensity
        return HapticCommand(
            mode=mode,
            intensity=float(min(1.0, max(0.0, self._smoothed_intensity))),
            ttl_ms=self.config.ttl_ms,
        )
