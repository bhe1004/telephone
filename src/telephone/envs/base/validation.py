"""Shared environment boundary validation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

from telephone.envs.base.specs import ActionSpec
from telephone.errors import ActionValidationError, ConfigurationError

SUPPORTED_RENDER_MODES = {None, "human", "rgb_array"}


@dataclass(frozen=True)
class ValidatedAction:
    value: np.ndarray
    translation_error: np.ndarray
    rotation_error: np.ndarray
    gripper_target: float
    info: dict[str, float | bool]


def validate_render_mode(render_mode: str | None) -> str | None:
    if render_mode not in SUPPORTED_RENDER_MODES:
        choices = ", ".join(repr(item) for item in (None, "human", "rgb_array"))
        raise ConfigurationError(f"Unsupported render_mode {render_mode!r}; expected one of {choices}.")
    return render_mode


def _clip_vector_norm(vector: np.ndarray, maximum: float) -> tuple[np.ndarray, float, bool]:
    norm = float(np.linalg.norm(vector))
    if norm <= maximum:
        return vector, norm, False
    return vector * (maximum / norm), norm, True


def validate_action(action: Any, spec: ActionSpec) -> ValidatedAction:
    try:
        value = np.asarray(action, dtype=np.float64)
    except (TypeError, ValueError) as error:
        raise ActionValidationError(
            "Action must be convertible to a numeric array with shape (7,).",
            hint="Use [dx, dy, dz, drx, dry, drz, gripper].",
        ) from error

    if value.shape != spec.shape:
        raise ActionValidationError(
            f"Action shape must be {spec.shape}, got {value.shape}.",
            hint="Use [dx, dy, dz, drx, dry, drz, gripper].",
        )
    if not np.all(np.isfinite(value)):
        raise ActionValidationError("Action contains NaN or infinite values.")

    translation, translation_norm, translation_clipped = _clip_vector_norm(
        value[:3].copy(), spec.max_translation_norm_m
    )
    rotation, rotation_norm, rotation_clipped = _clip_vector_norm(
        value[3:6].copy(), spec.max_rotation_norm_rad
    )
    gripper_min, gripper_max = spec.gripper_range
    gripper = float(np.clip(value[6], gripper_min, gripper_max))
    gripper_clipped = gripper != float(value[6])

    clipped = np.concatenate((translation, rotation, [gripper])).astype(spec.dtype, copy=False)
    clipped.setflags(write=False)
    return ValidatedAction(
        value=clipped,
        translation_error=translation,
        rotation_error=rotation,
        gripper_target=gripper,
        info={
            "action_clipped": translation_clipped or rotation_clipped or gripper_clipped,
            "action_translation_clipped": translation_clipped,
            "action_rotation_clipped": rotation_clipped,
            "action_gripper_clipped": gripper_clipped,
            "action_translation_norm_original": translation_norm,
            "action_rotation_norm_original": rotation_norm,
        },
    )
