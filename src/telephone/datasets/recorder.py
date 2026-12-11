"""Active-time episode state machine shared by transports."""

from __future__ import annotations

import secrets
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

import numpy as np

from telephone.datasets.writer import DatasetWriter
from telephone.envs.base.environment import Observation, TelephoneEnvironment
from telephone.errors import RecordingError, RecordingIntegrityError
from telephone.protocol.snapshot import TeleopSnapshot, TrackingState


class RecordingState(str, Enum):
    READY = "READY"
    ARMED = "ARMED"
    CAPTURING = "CAPTURING"
    PAUSED = "PAUSED"
    REVIEW = "REVIEW"
    COMPLETE = "COMPLETE"
    FAILED = "FAILED"
    CLOSED = "CLOSED"


@dataclass(frozen=True)
class RecordingMetrics:
    state: RecordingState
    episode_index: int
    target_episodes: int
    completed_episodes: int
    frames: int
    segment_index: int
    success: bool
    failure: str | None


@dataclass(frozen=True)
class RecordingStep:
    stepped: bool
    terminated: bool = False
    truncated: bool = False
    info: Mapping[str, Any] = field(default_factory=dict)


class ActiveTimeRecorder:
    """Freeze physics outside intentional control and write contiguous active frames."""

    def __init__(
        self,
        *,
        environment: TelephoneEnvironment,
        writer: DatasetWriter,
        task: str,
        target_episodes: int,
        base_seed: int | None = None,
        session_metadata: dict[str, object] | None = None,
        gripper_target_tolerance: float = 0.02,
        gripper_motion_tolerance: float = 0.002,
        gripper_stable_frames: int = 3,
        gripper_timeout_frames: int = 60,
    ) -> None:
        if target_episodes <= 0:
            raise ValueError("target_episodes must be positive.")
        self.environment = environment
        self.writer = writer
        self.task = task
        self.target_episodes = int(target_episodes)
        self.base_seed = secrets.randbits(31) if base_seed is None else int(base_seed)
        self.session_metadata = {} if session_metadata is None else dict(session_metadata)
        self.gripper_target_tolerance = float(gripper_target_tolerance)
        self.gripper_motion_tolerance = float(gripper_motion_tolerance)
        self.gripper_stable_frames = int(gripper_stable_frames)
        self.gripper_timeout_frames = int(gripper_timeout_frames)
        self.state = RecordingState.READY
        self._observation: Observation | None = None
        self._pause_fingerprint: np.ndarray | None = None
        self._frames = 0
        self._segment_index = -1
        self._last_active = False
        # One entry per gripper: a bimanual robot captures each hand's motion.
        self._last_gripper_target: np.ndarray | None = None
        self._last_gripper_state: np.ndarray | None = None
        self._gripper_capture = np.zeros(0, dtype=bool)
        self._gripper_stable_count = np.zeros(0, dtype=np.int64)
        self._gripper_capture_frames = np.zeros(0, dtype=np.int64)
        self._failure: str | None = None
        self._last_success = False

    def metrics(self) -> RecordingMetrics:
        return RecordingMetrics(
            state=self.state,
            episode_index=self.writer.episodes_written,
            target_episodes=self.target_episodes,
            completed_episodes=self.writer.episodes_written,
            frames=self._frames,
            segment_index=self._segment_index,
            success=self._last_success,
            failure=self._failure,
        )

    def begin_episode(self) -> None:
        self._expect(RecordingState.READY)
        seed = self.base_seed + self.writer.episodes_written
        self.environment.reset(seed=seed)
        self._observation = self.environment.settle()
        metadata = {
            **self.environment.get_episode_metadata(),
            **self.session_metadata,
            "recording_fps": 30,
            "episode_seed": seed,
            "started_monotonic_ns": time.monotonic_ns(),
        }
        self.writer.start_episode(self.task, metadata)
        self._frames = 0
        self._segment_index = -1
        self._last_active = False
        self._last_gripper_target = None
        self._last_gripper_state = self._gripper_state()
        self._reset_gripper_capture()
        self._pause_fingerprint = self.environment.get_state_fingerprint()
        self._failure = None
        self._last_success = self.environment.is_success()
        self.state = RecordingState.ARMED

    def process(
        self,
        snapshot: TeleopSnapshot | None,
        action: np.ndarray,
        *,
        control_active: bool,
        control_timestamp_ns: int,
        control_safe: bool = True,
    ) -> RecordingStep:
        if self.state not in {
            RecordingState.ARMED,
            RecordingState.CAPTURING,
            RecordingState.PAUSED,
        }:
            return RecordingStep(stepped=False)
        assert self._observation is not None
        try:
            self._check_paused_integrity()
            if not control_safe:
                self._cancel_gripper_capture()
                self._last_active = False
                self._pause()
                return RecordingStep(stepped=False)

            applied = self.environment.canonicalize_action(action)
            gripper_target = self._binary_gripper_target(applied)
            clutch_active = control_active and _clutch_held(snapshot)
            gripper_active = self._update_gripper_capture(gripper_target)
            if not clutch_active and not gripper_active:
                self._last_active = False
                self._pause()
                return RecordingStep(stepped=False)
            if not self._last_active:
                self._segment_index += 1
            self._last_active = True

            if gripper_active and not clutch_active:
                applied = self.environment.zero_action()
                applied[list(self._gripper_action_indices())] = gripper_target.astype(np.float32)
                applied = self.environment.canonicalize_action(applied)

            previous_observation = self._copy_observation(self._observation)
            next_observation, reward, terminated, truncated, info = self.environment.step(applied)
            success = bool(info.get("success", self.environment.is_success()))
            self._last_success = success
            self.writer.add_frame(
                previous_observation,
                applied,
                control_timestamp_ns=control_timestamp_ns,
                segment_index=max(0, self._segment_index),
                reward=reward,
                terminated=terminated,
                truncated=truncated,
                success=success,
            )
            self._observation = next_observation
            self._frames += 1
            self._pause_fingerprint = None
            self.state = RecordingState.CAPTURING
            return RecordingStep(stepped=True, terminated=terminated, truncated=truncated, info=info)
        except Exception as error:
            self._failure = type(error).__name__
            self.state = RecordingState.FAILED
            try:
                self.writer.abort_episode()
            except Exception:
                pass
            if isinstance(error, RecordingError):
                raise
            raise RecordingError("Active-time recording failed.") from error

    def finish_episode(self) -> None:
        if self.state not in {
            RecordingState.ARMED,
            RecordingState.CAPTURING,
            RecordingState.PAUSED,
        }:
            raise RecordingError(f"Cannot finish an episode from {self.state.value}.")
        if self._frames == 0:
            raise RecordingError("An empty episode cannot enter review.")
        self._pause()
        self.state = RecordingState.REVIEW

    def save_episode(self) -> None:
        self._expect(RecordingState.REVIEW)
        assert self._observation is not None
        final_state = self._observation.get("observation.state")
        if final_state is None:
            raise RecordingIntegrityError("Cannot save an episode without its final observation.state.")
        result = {
            "finished_monotonic_ns": time.monotonic_ns(),
            "frames": self._frames,
            "segments": self._segment_index + 1,
            "success": self.environment.is_success(),
            "task_state": self.environment.get_task_state(),
            "final_observation_state": np.asarray(final_state, dtype=np.float32).tolist(),
            "termination_reason": "user_finished",
        }
        self.writer.finish_episode(result)
        self._clear_episode_state()
        self.state = (
            RecordingState.COMPLETE
            if self.writer.episodes_written >= self.target_episodes
            else RecordingState.READY
        )

    def retry_episode(self) -> None:
        self._expect(RecordingState.REVIEW)
        self.writer.abort_episode()
        self._clear_episode_state()
        self.state = RecordingState.READY
        self.begin_episode()

    def discard_episode(self) -> None:
        if self.state not in {
            RecordingState.ARMED,
            RecordingState.CAPTURING,
            RecordingState.PAUSED,
            RecordingState.REVIEW,
            RecordingState.FAILED,
        }:
            raise RecordingError(f"Cannot discard an episode from {self.state.value}.")
        self.writer.abort_episode()
        self._clear_episode_state()
        self.state = RecordingState.READY

    def fail_episode(self, message: str) -> None:
        if self.state not in {
            RecordingState.ARMED,
            RecordingState.CAPTURING,
            RecordingState.PAUSED,
        }:
            return
        try:
            self.writer.abort_episode()
        finally:
            self._failure = message
            self._last_active = False
            self.state = RecordingState.FAILED

    def close(self) -> None:
        if self.state is RecordingState.CLOSED:
            return
        self.writer.close()
        self._clear_episode_state()
        self.state = RecordingState.CLOSED

    def _update_gripper_capture(self, target: np.ndarray) -> bool:
        current = self._gripper_state()
        if self._gripper_capture.shape != current.shape:
            self._reset_gripper_capture(len(current))
        if self._last_gripper_target is None:
            target_changed = np.abs(target - current) > self.gripper_target_tolerance
        else:
            target_changed = np.abs(target - self._last_gripper_target) > self.gripper_target_tolerance
        self._gripper_capture[target_changed] = True
        self._gripper_stable_count[target_changed] = 0
        self._gripper_capture_frames[target_changed] = 0

        movement = (
            np.zeros_like(current)
            if self._last_gripper_state is None
            else np.abs(current - self._last_gripper_state)
        )
        capturing = self._gripper_capture.copy()
        still = movement < self.gripper_motion_tolerance
        self._gripper_stable_count[capturing & still] += 1
        self._gripper_stable_count[capturing & ~still] = 0
        reached = np.abs(target - current) <= self.gripper_target_tolerance
        timed_out = self._gripper_capture_frames >= self.gripper_timeout_frames
        stalled = self._gripper_stable_count >= self.gripper_stable_frames
        done = capturing & (reached | timed_out | stalled)
        self._gripper_capture[done] = False
        self._gripper_capture_frames[capturing & ~done] += 1

        self._last_gripper_target = target.copy()
        self._last_gripper_state = current
        return bool(np.any(self._gripper_capture))

    def _gripper_action_indices(self) -> tuple[int, ...]:
        spec = getattr(self.environment, "action_spec", None)
        return tuple(getattr(spec, "gripper_indices", (6,)))

    def _binary_gripper_target(self, action: np.ndarray) -> np.ndarray:
        values = np.asarray(action, dtype=np.float64).reshape(-1)[list(self._gripper_action_indices())]
        targets = np.empty_like(values)
        for index, target in enumerate(values):
            if np.isclose(target, 0.0, rtol=0.0, atol=1e-6):
                targets[index] = 0.0
            elif np.isclose(target, 1.0, rtol=0.0, atol=1e-6):
                targets[index] = 1.0
            else:
                raise RecordingIntegrityError(
                    "Record mode accepts only binary gripper targets 0 (open) or 1 (closed)."
                )
        return targets

    def _reset_gripper_capture(self, count: int | None = None) -> None:
        if count is None:
            count = len(self._gripper_capture)
        self._gripper_capture = np.zeros(count, dtype=bool)
        self._gripper_stable_count = np.zeros(count, dtype=np.int64)
        self._gripper_capture_frames = np.zeros(count, dtype=np.int64)

    def _cancel_gripper_capture(self) -> None:
        self._reset_gripper_capture()
        self._last_gripper_state = self._gripper_state()

    def _gripper_state(self) -> np.ndarray:
        assert self._observation is not None
        state = self._observation.get("observation.state")
        if state is None:
            raise RecordingIntegrityError("Active-time recording requires observation.state.")
        indices = list(getattr(self.environment, "state_gripper_indices", (-1,)))
        return np.asarray(state, dtype=np.float64).reshape(-1)[indices].copy()

    def _pause(self) -> None:
        if self._pause_fingerprint is None:
            self._pause_fingerprint = self.environment.get_state_fingerprint()
        self.state = RecordingState.ARMED if self._frames == 0 else RecordingState.PAUSED

    def _check_paused_integrity(self) -> None:
        if self._pause_fingerprint is None:
            return
        current = self.environment.get_state_fingerprint()
        if current.shape != self._pause_fingerprint.shape or not np.allclose(
            current, self._pause_fingerprint, rtol=0.0, atol=1e-10
        ):
            raise RecordingIntegrityError(
                "Environment state changed while recording physics was paused.",
                hint="Retry the episode and adjust only the viewer camera while paused.",
            )

    def _clear_episode_state(self) -> None:
        self._observation = None
        self._pause_fingerprint = None
        self._frames = 0
        self._segment_index = -1
        self._last_active = False
        self._last_gripper_target = None
        self._last_gripper_state = None
        self._reset_gripper_capture(0)
        self._last_success = False

    @staticmethod
    def _copy_observation(observation: Observation) -> Observation:
        return {key: np.asarray(value).copy() for key, value in observation.items()}

    def _expect(self, state: RecordingState) -> None:
        if self.state is not state:
            raise RecordingError(f"Expected recording state {state.value}, got {self.state.value}.")


def _clutch_held(snapshot: Any) -> bool:
    """True while the operator holds a clutch; for several phones, any of them."""
    arms = getattr(snapshot, "arms", None)
    if arms is not None:
        return any(_clutch_held(item) for item in arms.values())
    return bool(
        snapshot is not None
        and snapshot.session_active
        and snapshot.tracking_state is TrackingState.TRACKING
        and snapshot.clutch
    )
