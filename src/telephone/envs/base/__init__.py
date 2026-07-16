"""Task-independent Telephone environment contracts."""

from telephone.envs.base.camera import MAX_CAMERAS, CameraPose, CameraSpec

__all__ = ["MAX_CAMERAS", "CameraPose", "CameraSpec"]

from telephone.envs.base.environment import Observation, StepResult, TelephoneEnvironment
from telephone.envs.base.registry import EnvironmentRegistration, EnvironmentRegistry
from telephone.envs.base.specs import ActionSpec, ObservationOption

__all__ = [
    "ActionSpec",
    "EnvironmentRegistration",
    "EnvironmentRegistry",
    "Observation",
    "ObservationOption",
    "StepResult",
    "TelephoneEnvironment",
]
