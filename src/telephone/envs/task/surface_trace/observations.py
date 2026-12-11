"""Observation catalog and builders for SurfaceTrace-v0 + Franka-v0."""

from __future__ import annotations

import numpy as np

from telephone.envs.base.specs import ObservationOption
from telephone.envs.task.lift_cube.observations import STATE_SCHEMA, StateField, build_robot_state

STATE_OPTION = ObservationOption(
    id="state",
    dataset_key="observation.state",
    shape=(22,),
    dtype=np.dtype(np.float32),
    description="Franka joints, end-effector pose in base frame, and gripper state.",
    required=True,
    default=True,
)

FRONT_OPTION = ObservationOption(
    id="front",
    dataset_key="observation.images.front",
    shape=(256, 256, 3),
    dtype=np.dtype(np.uint8),
    description="SurfaceTrace front camera RGB image in HWC layout.",
    default=True,
)

SIDE_OPTION = ObservationOption(
    id="side",
    dataset_key="observation.images.side",
    shape=(256, 256, 3),
    dtype=np.dtype(np.uint8),
    description="SurfaceTrace side camera RGB image in HWC layout.",
)

TOP_OPTION = ObservationOption(
    id="top",
    dataset_key="observation.images.top",
    shape=(256, 256, 3),
    dtype=np.dtype(np.uint8),
    description="SurfaceTrace top camera RGB image in HWC layout.",
)

CAMERA_OPTIONS = (FRONT_OPTION, SIDE_OPTION, TOP_OPTION)
CAMERA_OPTION_BY_ID = {option.id: option for option in CAMERA_OPTIONS}
SURFACE_TRACE_OBSERVATIONS = (STATE_OPTION, *CAMERA_OPTIONS)

__all__ = [
    "CAMERA_OPTIONS",
    "CAMERA_OPTION_BY_ID",
    "FRONT_OPTION",
    "SIDE_OPTION",
    "STATE_OPTION",
    "STATE_SCHEMA",
    "SURFACE_TRACE_OBSERVATIONS",
    "StateField",
    "TOP_OPTION",
    "build_robot_state",
]
