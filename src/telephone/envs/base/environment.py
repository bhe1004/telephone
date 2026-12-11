"""Task-independent environment lifecycle contract."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

import numpy as np

from telephone.control.disturbance import DisturbanceEstimate
from telephone.envs.base.specs import ActionSpec, ObservationOption
from telephone.errors import EnvironmentLifecycleError
from telephone.haptics.state import ContactForces

Observation = dict[str, np.ndarray]
StepResult = tuple[Observation, float, bool, bool, dict[str, Any]]


class TelephoneEnvironment(ABC):
    """Minimal Gym-style API without a Gymnasium dependency."""

    environment_id: str
    robot_id: str
    action_spec: ActionSpec
    observation_spec: tuple[ObservationOption, ...]

    def __init__(self) -> None:
        self._rng = np.random.default_rng()
        self._seed: int | None = None
        self._has_reset = False
        self._episode_done = False
        self._closed = False

    def _begin_reset(self, seed: int | None) -> np.random.Generator:
        self._ensure_open()
        if seed is not None:
            if isinstance(seed, bool) or not isinstance(seed, (int, np.integer)):
                raise EnvironmentLifecycleError("reset seed must be an integer or None.")
            self._seed = int(seed)
            self._rng = np.random.default_rng(self._seed)
        self._has_reset = True
        self._episode_done = False
        return self._rng

    def _ensure_can_step(self) -> None:
        self._ensure_open()
        if not self._has_reset:
            raise EnvironmentLifecycleError("step() requires reset() first.")
        if self._episode_done:
            raise EnvironmentLifecycleError("The episode has ended; call reset() before the next step.")

    def _finish_step(self, terminated: bool, truncated: bool) -> None:
        self._episode_done = bool(terminated or truncated)

    def _ensure_open(self) -> None:
        if self._closed:
            raise EnvironmentLifecycleError("Environment is closed and cannot be reused.")

    def _ensure_observable(self) -> None:
        self._ensure_open()
        if not self._has_reset:
            raise EnvironmentLifecycleError("Call reset() before reading environment state.")

    def _mark_closed(self) -> None:
        self._closed = True

    @abstractmethod
    def reset(
        self, *, seed: int | None = None, options: dict[str, Any] | None = None
    ) -> tuple[Observation, dict[str, Any]]: ...

    @abstractmethod
    def step(self, action: Any) -> StepResult: ...

    @abstractmethod
    def observe(self) -> Observation:
        """Return a fresh observation without advancing environment physics."""

    @abstractmethod
    def canonicalize_action(self, action: Any) -> np.ndarray:
        """Validate and clip an action to the exact value applied by ``step``."""

    @abstractmethod
    def render(self) -> np.ndarray | None: ...

    @abstractmethod
    def close(self) -> None: ...

    @abstractmethod
    def get_ee_pose(self) -> dict[str, np.ndarray]: ...

    @abstractmethod
    def get_robot_state(self) -> np.ndarray: ...

    @abstractmethod
    def get_task_state(self) -> dict[str, Any]: ...

    @abstractmethod
    def get_contact_forces(self) -> ContactForces: ...

    def get_disturbance(self) -> DisturbanceEstimate:
        """External wrench estimated by the compliance controller, if there is one.

        Environments without a compliance controller keep the default, which
        reports the estimate as unusable rather than as zero disturbance.
        """
        return DisturbanceEstimate.unavailable()

    @abstractmethod
    def zero_action(self) -> np.ndarray: ...

    @abstractmethod
    def is_success(self) -> bool: ...

    @abstractmethod
    def get_episode_metadata(self) -> dict[str, Any]: ...

    def get_state_fingerprint(self) -> np.ndarray:
        """Return physical state used to detect unrecorded paused-state mutations."""
        return self.get_robot_state()

    def settle(self) -> Observation:
        """Perform task-specific reset settling, then return the recording initial observation."""
        return self.observe()

    def prepare_for_thread_transfer(self) -> None:
        """Release thread-affine resources before another thread owns stepping."""
        return None

    def release_thread_resources(self) -> None:
        """Release resources owned by the current stepping thread."""
        return None

    def close_human_viewer(self) -> None:
        """Close only the interactive viewer while keeping the environment reusable."""
        return None

    def camera_ids(self) -> tuple[str, ...]:
        """Return selected world-camera IDs, if the environment exposes cameras."""
        return ()

    def configure_cameras(self, camera_ids: tuple[str, ...]) -> None:
        """Select camera observations before teleoperation starts."""
        if camera_ids:
            raise EnvironmentLifecycleError("This environment does not expose configurable cameras.")

    def get_camera_pose(self, camera_id: str):
        raise EnvironmentLifecycleError("This environment does not expose configurable cameras.")

    def set_camera_pose(self, camera_id: str, pose) -> None:
        raise EnvironmentLifecycleError("This environment does not expose configurable cameras.")

    def set_camera_setup_marker(self, pose=None) -> None:
        """Show a non-colliding camera marker, or hide it when pose is None."""
        if pose is not None:
            raise EnvironmentLifecycleError("This environment does not expose a camera setup marker.")

    def camera_setup_overview_frame(self) -> np.ndarray:
        """Render a fixed setup view containing the camera marker."""
        raise EnvironmentLifecycleError("This environment does not expose a camera setup overview.")

    def __enter__(self) -> TelephoneEnvironment:
        self._ensure_open()
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()
