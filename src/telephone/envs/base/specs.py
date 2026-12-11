"""Immutable action and observation specifications."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

ARM_ACTION_FIELDS = (
    "translation_error_base_x",
    "translation_error_base_y",
    "translation_error_base_z",
    "rotation_error_base_x",
    "rotation_error_base_y",
    "rotation_error_base_z",
    "gripper_target",
)
#: Values one arm contributes to an action: [dx, dy, dz, drx, dry, drz, gripper].
ARM_ACTION_SIZE = len(ARM_ACTION_FIELDS)
SINGLE_ARM_ACTION_ID = "telephone.cartesian_corrective.v1"
MULTI_ARM_ACTION_ID = "telephone.cartesian_corrective.multi_arm.v1"


@dataclass(frozen=True)
class ActionSpec:
    """One seven-value corrective block per arm, in the robot's arm order."""

    id: str = SINGLE_ARM_ACTION_ID
    shape: tuple[int, ...] = (ARM_ACTION_SIZE,)
    dtype: np.dtype = np.dtype(np.float32)
    max_translation_norm_m: float = 0.05
    max_rotation_norm_rad: float = 0.25
    gripper_range: tuple[float, float] = (0.0, 1.0)
    fields: tuple[str, ...] = ARM_ACTION_FIELDS
    arms: tuple[str, ...] = ("arm",)

    @classmethod
    def for_arms(cls, arms: tuple[str, ...]) -> ActionSpec:
        if len(arms) == 1:
            return cls(arms=tuple(arms))
        return cls(
            id=MULTI_ARM_ACTION_ID,
            shape=(ARM_ACTION_SIZE * len(arms),),
            fields=tuple(f"{arm}.{name}" for arm in arms for name in ARM_ACTION_FIELDS),
            arms=tuple(arms),
        )

    @property
    def gripper_indices(self) -> tuple[int, ...]:
        """Where each arm's gripper target sits in the action vector."""
        return tuple(index * ARM_ACTION_SIZE + ARM_ACTION_SIZE - 1 for index in range(len(self.arms)))

    def arm_slice(self, arm: str) -> slice:
        index = self.arms.index(arm)
        return slice(index * ARM_ACTION_SIZE, (index + 1) * ARM_ACTION_SIZE)


@dataclass(frozen=True)
class ObservationOption:
    id: str
    dataset_key: str
    shape: tuple[int, ...]
    dtype: np.dtype
    description: str
    required: bool = False
    default: bool = False

    def as_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "dataset_key": self.dataset_key,
            "shape": list(self.shape),
            "dtype": self.dtype.name,
            "description": self.description,
            "required": self.required,
            "default": self.default,
        }
