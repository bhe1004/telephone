"""Shaping of the operator's pose stream before it becomes a robot setpoint.

Three stages run in order on the clutch-relative phone motion:

1. :class:`OneEuroFilter` removes tracking jitter while the hand is slow and
   gets out of the way when it moves fast, so smoothing costs little latency.
2. :class:`Deadband` ignores the residual sub-millimetre wander of a hand held
   still, without the stair-stepping a hard threshold would introduce.
3. :class:`SetpointLimiter` moves the commanded setpoint toward the operator's
   goal under speed and acceleration limits, so a flick of the phone becomes a
   bounded, smooth robot motion instead of a step.
"""

from __future__ import annotations

import math

import numpy as np

from telephone.control.pose_utils import rotation_matrix_to_vector, rotation_vector_to_matrix


def _smoothing_factor(cutoff_hz: float, dt_s: float) -> float:
    tau = 1.0 / (2.0 * math.pi * cutoff_hz)
    return 1.0 / (1.0 + tau / dt_s)


class OneEuroFilter:
    """Speed-adaptive low-pass filter for a vector signal (Casiez et al., 2012)."""

    def __init__(
        self,
        *,
        min_cutoff_hz: float,
        beta: float,
        derivative_cutoff_hz: float = 1.0,
        max_gap_s: float = 0.5,
    ) -> None:
        for name, value in (
            ("min_cutoff_hz", min_cutoff_hz),
            ("derivative_cutoff_hz", derivative_cutoff_hz),
            ("max_gap_s", max_gap_s),
        ):
            if not math.isfinite(value) or value <= 0.0:
                raise ValueError(f"{name} must be finite and positive.")
        if not math.isfinite(beta) or beta < 0.0:
            raise ValueError("beta must be finite and non-negative.")
        self.min_cutoff_hz = float(min_cutoff_hz)
        self.beta = float(beta)
        self.derivative_cutoff_hz = float(derivative_cutoff_hz)
        self.max_gap_s = float(max_gap_s)
        self.reset()

    def reset(self) -> None:
        self._value: np.ndarray | None = None
        self._derivative: np.ndarray | None = None
        self._timestamp_s: float | None = None

    def __call__(self, value: np.ndarray, timestamp_s: float) -> np.ndarray:
        sample = np.asarray(value, dtype=np.float64)
        previous_time = self._timestamp_s
        dt_s = None if previous_time is None else timestamp_s - previous_time
        if self._value is None or dt_s is None or not 0.0 < dt_s <= self.max_gap_s:
            # First sample, a non-increasing clock or a long gap: there is no
            # meaningful derivative, so restart from the sample itself.
            self._value = sample.copy()
            self._derivative = np.zeros_like(sample)
            self._timestamp_s = timestamp_s
            return self._value.copy()
        assert self._derivative is not None
        raw_derivative = (sample - self._value) / dt_s
        derivative_alpha = _smoothing_factor(self.derivative_cutoff_hz, dt_s)
        self._derivative = self._derivative + derivative_alpha * (raw_derivative - self._derivative)
        cutoff_hz = self.min_cutoff_hz + self.beta * float(np.linalg.norm(self._derivative))
        alpha = _smoothing_factor(cutoff_hz, dt_s)
        self._value = self._value + alpha * (sample - self._value)
        self._timestamp_s = timestamp_s
        return self._value.copy()


class Deadband:
    """Backlash-style deadband: the output moves only by the excess beyond a radius.

    The output is continuous in the input, so slow motion is delayed by at most
    the radius instead of being quantized into radius-sized jumps.
    """

    def __init__(self, radius: float) -> None:
        if not math.isfinite(radius) or radius < 0.0:
            raise ValueError("Deadband radius must be finite and non-negative.")
        self.radius = float(radius)
        self.reset()

    def reset(self) -> None:
        self._output: np.ndarray | None = None

    def __call__(self, value: np.ndarray) -> np.ndarray:
        sample = np.asarray(value, dtype=np.float64)
        if self._output is None or self.radius == 0.0:
            self._output = sample.copy()
            return self._output.copy()
        offset = sample - self._output
        distance = float(np.linalg.norm(offset))
        if distance > self.radius:
            self._output = sample - offset * (self.radius / distance)
        return self._output.copy()


def _limited_velocity(
    error: np.ndarray,
    velocity: np.ndarray,
    *,
    max_speed: float,
    max_acceleration: float,
    dt_s: float,
) -> tuple[np.ndarray, np.ndarray, bool]:
    """Return (step, new_velocity, limited) toward ``error`` under the limits."""
    distance = float(np.linalg.norm(error))
    if distance <= 1e-12:
        desired = np.zeros_like(error)
    else:
        # The fastest speed from which the setpoint can still stop at the goal
        # when it sheds max_acceleration*dt per step: stopping from n such
        # decrements covers a*dt^2*n(n+1)/2, solved here for the speed n*a*dt.
        quantum = max_acceleration * dt_s
        stopping_speed = quantum * (math.sqrt(0.25 + 2.0 * distance / (quantum * dt_s)) - 0.5)
        speed = min(max_speed, stopping_speed, distance / dt_s)
        desired = error * (speed / distance)
    change = desired - velocity
    change_norm = float(np.linalg.norm(change))
    max_change = max_acceleration * dt_s
    acceleration_limited = change_norm > max_change
    if acceleration_limited:
        change *= max_change / change_norm
    new_velocity = velocity + change
    step = new_velocity * dt_s
    if float(np.linalg.norm(step)) >= distance:
        # Arriving within this step: land on the goal and stop rather than
        # overshooting and oscillating around it.
        return error.copy(), np.zeros_like(error), False
    speed_limited = float(np.linalg.norm(new_velocity)) >= max_speed * (1.0 - 1e-9)
    return step, new_velocity, acceleration_limited or speed_limited


class SetpointLimiter:
    """Move a pose setpoint toward a goal under linear and angular speed/acceleration limits."""

    def __init__(
        self,
        *,
        max_linear_speed_m_s: float,
        max_linear_acceleration_m_s2: float,
        max_angular_speed_rad_s: float,
        max_angular_acceleration_rad_s2: float,
    ) -> None:
        for name, value in (
            ("max_linear_speed_m_s", max_linear_speed_m_s),
            ("max_linear_acceleration_m_s2", max_linear_acceleration_m_s2),
            ("max_angular_speed_rad_s", max_angular_speed_rad_s),
            ("max_angular_acceleration_rad_s2", max_angular_acceleration_rad_s2),
        ):
            if not math.isfinite(value) or value <= 0.0:
                raise ValueError(f"{name} must be finite and positive.")
        self.max_linear_speed_m_s = float(max_linear_speed_m_s)
        self.max_linear_acceleration_m_s2 = float(max_linear_acceleration_m_s2)
        self.max_angular_speed_rad_s = float(max_angular_speed_rad_s)
        self.max_angular_acceleration_rad_s2 = float(max_angular_acceleration_rad_s2)
        self.position: np.ndarray | None = None
        self.rotation: np.ndarray | None = None
        self.limited = False
        self._linear_velocity = np.zeros(3, dtype=np.float64)
        self._angular_velocity = np.zeros(3, dtype=np.float64)

    def reset(self, position: np.ndarray | None = None, rotation: np.ndarray | None = None) -> None:
        """Start from ``position``/``rotation`` at rest, or clear the setpoint."""
        self.position = None if position is None else np.asarray(position, dtype=np.float64).copy()
        self.rotation = None if rotation is None else np.asarray(rotation, dtype=np.float64).copy()
        self.limited = False
        self._linear_velocity = np.zeros(3, dtype=np.float64)
        self._angular_velocity = np.zeros(3, dtype=np.float64)

    def advance(
        self,
        goal_position: np.ndarray,
        goal_rotation: np.ndarray,
        dt_s: float,
    ) -> tuple[np.ndarray, np.ndarray]:
        if self.position is None or self.rotation is None:
            raise RuntimeError("SetpointLimiter.advance requires reset() with a start pose.")
        if not math.isfinite(dt_s) or dt_s <= 0.0:
            raise ValueError("dt_s must be finite and positive.")
        step, self._linear_velocity, linear_limited = _limited_velocity(
            np.asarray(goal_position, dtype=np.float64) - self.position,
            self._linear_velocity,
            max_speed=self.max_linear_speed_m_s,
            max_acceleration=self.max_linear_acceleration_m_s2,
            dt_s=dt_s,
        )
        self.position = self.position + step
        rotation_error = rotation_matrix_to_vector(
            np.asarray(goal_rotation, dtype=np.float64) @ self.rotation.T
        )
        angular_step, self._angular_velocity, angular_limited = _limited_velocity(
            rotation_error,
            self._angular_velocity,
            max_speed=self.max_angular_speed_rad_s,
            max_acceleration=self.max_angular_acceleration_rad_s2,
            dt_s=dt_s,
        )
        self.rotation = rotation_vector_to_matrix(angular_step) @ self.rotation
        self.limited = linear_limited or angular_limited
        return self.position.copy(), self.rotation.copy()
