"""Debounced collision and stable-grasp state detection."""

from __future__ import annotations

from dataclasses import dataclass

from telephone.haptics.state import ContactForces, RobotContactState


@dataclass(frozen=True)
class ContactDetectorConfig:
    body_on_force_n: float = 8.0
    body_off_force_n: float = 4.0
    grasp_on_force_n: float = 2.0
    grasp_off_force_n: float = 1.0
    body_on_debounce_s: float = 0.04
    body_off_debounce_s: float = 0.06
    grasp_on_debounce_s: float = 0.08
    grasp_off_debounce_s: float = 0.10
    gripper_command_threshold: float = 0.5

    def __post_init__(self) -> None:
        if not 0.0 <= self.body_off_force_n < self.body_on_force_n:
            raise ValueError("Body force thresholds must satisfy 0 <= off < on.")
        if not 0.0 <= self.grasp_off_force_n < self.grasp_on_force_n:
            raise ValueError("Grasp force thresholds must satisfy 0 <= off < on.")
        durations = (
            self.body_on_debounce_s,
            self.body_off_debounce_s,
            self.grasp_on_debounce_s,
            self.grasp_off_debounce_s,
        )
        if any(duration < 0.0 for duration in durations):
            raise ValueError("Contact debounce durations must be non-negative.")
        if not 0.0 <= self.gripper_command_threshold <= 1.0:
            raise ValueError("gripper_command_threshold must be within [0, 1].")


class _DebouncedLatch:
    def __init__(self) -> None:
        self.active = False
        self._candidate_since: float | None = None

    def reset(self) -> None:
        self.active = False
        self._candidate_since = None

    def update(self, desired: bool, *, now: float, on_delay: float, off_delay: float) -> bool:
        if desired == self.active:
            self._candidate_since = None
            return self.active
        if self._candidate_since is None:
            self._candidate_since = now
        delay = on_delay if desired else off_delay
        if now - self._candidate_since >= delay:
            self.active = desired
            self._candidate_since = None
        return self.active


class RobotContactDetector:
    def __init__(self, config: ContactDetectorConfig | None = None) -> None:
        self.config = ContactDetectorConfig() if config is None else config
        self._body = _DebouncedLatch()
        self._grasp = _DebouncedLatch()
        self._grasp_object_body_id: int | None = None

    def reset(self) -> None:
        self._body.reset()
        self._grasp.reset()
        self._grasp_object_body_id = None

    def update(
        self,
        forces: ContactForces,
        *,
        gripper_command: float,
        now: float,
    ) -> RobotContactState:
        candidate = (
            forces.contact_for_object(self._grasp_object_body_id)
            if self._grasp.active and self._grasp_object_body_id is not None
            else forces.strongest_grasp
        )
        grasp_threshold = (
            self.config.grasp_off_force_n if self._grasp.active else self.config.grasp_on_force_n
        )
        grasp_desired = (
            gripper_command >= self.config.gripper_command_threshold
            and candidate is not None
            and candidate.bilateral_force_n >= grasp_threshold
        )
        was_grasping = self._grasp.active
        grasp_active = self._grasp.update(
            grasp_desired,
            now=now,
            on_delay=self.config.grasp_on_debounce_s,
            off_delay=self.config.grasp_off_debounce_s,
        )
        if grasp_active and not was_grasping and candidate is not None:
            self._grasp_object_body_id = candidate.object_body_id
        elif not grasp_active:
            self._grasp_object_body_id = None
        active_contact = (
            forces.contact_for_object(self._grasp_object_body_id)
            if self._grasp_object_body_id is not None
            else None
        )

        # Finger contact with a graspable object is still a collision until a
        # bilateral, commanded grasp has passed the grasp debounce. Contacts
        # belonging to that confirmed grasp are then removed from the general
        # collision channel so GRASP_HOLD can use its distinct pattern.
        unclassified_finger_force = max(
            (
                contact.peak_force_n
                for contact in forces.grasp_contacts
                if not (
                    grasp_active
                    and self._grasp_object_body_id is not None
                    and contact.object_body_id == self._grasp_object_body_id
                )
            ),
            default=0.0,
        )
        collision_force = max(forces.body_force_n, unclassified_finger_force)
        body_threshold = self.config.body_off_force_n if self._body.active else self.config.body_on_force_n
        body_active = self._body.update(
            collision_force >= body_threshold,
            now=now,
            on_delay=self.config.body_on_debounce_s,
            off_delay=self.config.body_off_debounce_s,
        )
        return RobotContactState(
            body_collision=body_active,
            grasp_hold=grasp_active,
            body_force_n=collision_force,
            grasp_force_n=0.0 if active_contact is None else active_contact.bilateral_force_n,
            grasp_object_body_id=self._grasp_object_body_id,
        )
