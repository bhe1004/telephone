"""Immutable semantic contact values shared by environments and haptics."""

from __future__ import annotations

import math
from dataclasses import dataclass


def _non_negative_finite(value: float, field: str) -> float:
    result = float(value)
    if not math.isfinite(result) or result < 0.0:
        raise ValueError(f"{field} must be finite and non-negative.")
    return result


@dataclass(frozen=True)
class GraspContact:
    object_body_id: int
    left_force_n: float
    right_force_n: float

    def __post_init__(self) -> None:
        if isinstance(self.object_body_id, bool) or not isinstance(self.object_body_id, int):
            raise ValueError("object_body_id must be an integer.")
        if self.object_body_id < 0:
            raise ValueError("object_body_id must be non-negative.")
        object.__setattr__(self, "left_force_n", _non_negative_finite(self.left_force_n, "left_force_n"))
        object.__setattr__(
            self,
            "right_force_n",
            _non_negative_finite(self.right_force_n, "right_force_n"),
        )

    @property
    def bilateral_force_n(self) -> float:
        return min(self.left_force_n, self.right_force_n)

    @property
    def peak_force_n(self) -> float:
        """Strongest finger force before the contact is confirmed as a grasp."""
        return max(self.left_force_n, self.right_force_n)


@dataclass(frozen=True)
class ContactForces:
    """Peak semantic forces accumulated over one environment control step."""

    body_force_n: float = 0.0
    grasp_contacts: tuple[GraspContact, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "body_force_n", _non_negative_finite(self.body_force_n, "body_force_n"))
        object_ids = [contact.object_body_id for contact in self.grasp_contacts]
        if len(object_ids) != len(set(object_ids)):
            raise ValueError("grasp_contacts must contain at most one entry per object body.")

    def contact_for_object(self, object_body_id: int) -> GraspContact | None:
        return next(
            (contact for contact in self.grasp_contacts if contact.object_body_id == object_body_id),
            None,
        )

    @property
    def strongest_grasp(self) -> GraspContact | None:
        if not self.grasp_contacts:
            return None
        return max(self.grasp_contacts, key=lambda contact: contact.bilateral_force_n)


@dataclass(frozen=True)
class RobotContactState:
    body_collision: bool
    grasp_hold: bool
    body_force_n: float = 0.0
    grasp_force_n: float = 0.0
    grasp_object_body_id: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "body_force_n", _non_negative_finite(self.body_force_n, "body_force_n"))
        object.__setattr__(self, "grasp_force_n", _non_negative_finite(self.grasp_force_n, "grasp_force_n"))
        if self.grasp_hold and self.grasp_object_body_id is None:
            raise ValueError("A grasp hold requires grasp_object_body_id.")
        if self.grasp_object_body_id is not None and self.grasp_object_body_id < 0:
            raise ValueError("grasp_object_body_id must be non-negative.")
