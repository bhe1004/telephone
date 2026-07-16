"""Immutable action and observation specifications."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class ActionSpec:
    id: str = "telephone.cartesian_corrective.v1"
    shape: tuple[int, ...] = (7,)
    dtype: np.dtype = np.dtype(np.float32)
    max_translation_norm_m: float = 0.05
    max_rotation_norm_rad: float = 0.25
    gripper_range: tuple[float, float] = (0.0, 1.0)
    fields: tuple[str, ...] = (
        "translation_error_base_x",
        "translation_error_base_y",
        "translation_error_base_z",
        "rotation_error_base_x",
        "rotation_error_base_y",
        "rotation_error_base_z",
        "gripper_target",
    )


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
