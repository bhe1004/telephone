"""Observation selection and runtime contract checks."""

from __future__ import annotations

from collections.abc import Iterable

import numpy as np

from telephone.envs.base.specs import ObservationOption
from telephone.errors import ObservationError


def select_observations(
    catalog: tuple[ObservationOption, ...], requested: Iterable[str] | None
) -> tuple[ObservationOption, ...]:
    by_id = {option.id: option for option in catalog}
    if isinstance(requested, str):
        raise ObservationError(
            "observations must be a sequence of IDs, not one string.",
            hint="Use observations=['state'] rather than observations='state'.",
        )
    requested_ids = (
        {option.id for option in catalog if option.default} if requested is None else set(requested)
    )
    unknown = requested_ids - set(by_id)
    if unknown:
        raise ObservationError(
            f"Unsupported observations: {sorted(unknown)}.",
            hint=f"Available observations: {sorted(by_id)}.",
        )
    requested_ids.update(option.id for option in catalog if option.required)
    return tuple(option for option in catalog if option.id in requested_ids)


def validate_observation(observation: dict[str, np.ndarray], selected: tuple[ObservationOption, ...]) -> None:
    expected = {option.dataset_key: option for option in selected}
    if set(observation) != set(expected):
        raise ObservationError(
            f"Observation keys do not match the selected contract: "
            f"expected={sorted(expected)}, actual={sorted(observation)}."
        )
    for key, option in expected.items():
        value = observation[key]
        if not isinstance(value, np.ndarray):
            raise ObservationError(f"Observation {key!r} must be a NumPy array.")
        if value.shape != option.shape:
            raise ObservationError(f"Observation {key!r} shape must be {option.shape}, got {value.shape}.")
        if value.dtype != option.dtype:
            raise ObservationError(
                f"Observation {key!r} dtype must be {option.dtype.name}, got {value.dtype.name}."
            )
