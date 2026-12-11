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
    #: The per-arm blocks of a multi-arm action, in arm order; a single-arm
    #: action is its own only block.
    arms: tuple[ValidatedAction, ...] = ()

    def arm_actions(self) -> tuple[ValidatedAction, ...]:
        return self.arms if self.arms else (self,)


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


def _action_hint(spec: ActionSpec) -> str:
    block = "[dx, dy, dz, drx, dry, drz, gripper]"
    if len(spec.arms) == 1:
        return f"Use {block}."
    return f"Use one {block} block per arm, in the order {', '.join(spec.arms)}."


def validate_action(action: Any, spec: ActionSpec) -> ValidatedAction:
    try:
        value = np.asarray(action, dtype=np.float64)
    except (TypeError, ValueError) as error:
        raise ActionValidationError(
            f"Action must be convertible to a numeric array with shape {spec.shape}.",
            hint=_action_hint(spec),
        ) from error

    if value.shape != spec.shape:
        raise ActionValidationError(
            f"Action shape must be {spec.shape}, got {value.shape}.",
            hint=_action_hint(spec),
        )
    if not np.all(np.isfinite(value)):
        raise ActionValidationError("Action contains NaN or infinite values.")
    if len(spec.arms) > 1:
        blocks = tuple(_validate_arm_block(value[spec.arm_slice(arm)], spec) for arm in spec.arms)
        combined = np.concatenate([block.value for block in blocks]).astype(spec.dtype, copy=False)
        combined.setflags(write=False)
        info: dict[str, float | bool] = {
            "action_clipped": any(bool(block.info["action_clipped"]) for block in blocks)
        }
        for arm, block in zip(spec.arms, blocks, strict=True):
            info.update({f"{arm}.{key}": item for key, item in block.info.items()})
        return ValidatedAction(
            value=combined,
            translation_error=blocks[0].translation_error,
            rotation_error=blocks[0].rotation_error,
            gripper_target=blocks[0].gripper_target,
            info=info,
            arms=blocks,
        )
    return _validate_arm_block(value, spec)


def _validate_arm_block(value: np.ndarray, spec: ActionSpec) -> ValidatedAction:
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
