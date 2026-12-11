"""MuJoCo contact aggregation into robot/task semantic groups."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

import numpy as np

from telephone.haptics.state import ContactForces, GraspContact


def descendant_body_ids(model: Any, root_body_id: int) -> set[int]:
    descendants = {int(root_body_id)}
    changed = True
    while changed:
        changed = False
        for body_id in range(int(model.nbody)):
            if body_id in descendants:
                continue
            if int(model.body_parentid[body_id]) in descendants:
                descendants.add(body_id)
                changed = True
    return descendants


def collision_geoms_for_bodies(model: Any, body_ids: set[int]) -> set[int]:
    return {
        geom_id
        for geom_id in range(int(model.ngeom))
        if int(model.geom_bodyid[geom_id]) in body_ids
        and (int(model.geom_contype[geom_id]) != 0 or int(model.geom_conaffinity[geom_id]) != 0)
    }


class MujocoContactMonitor:
    """Collect peak contact forces across every physics substep of an action."""

    def __init__(
        self,
        *,
        model: Any,
        data: Any,
        robot_base_body_id: int | None = None,
        left_finger_body_id: int | None = None,
        right_finger_body_id: int | None = None,
        graspable_body_ids: set[int] | frozenset[int],
        robot_body_ids: set[int] | frozenset[int] | None = None,
        left_finger_body_ids: set[int] | frozenset[int] | None = None,
        right_finger_body_ids: set[int] | frozenset[int] | None = None,
    ) -> None:
        """Group the robot's collision geoms into body, left finger and right finger.

        Give each group either as a root body (its whole subtree) or as an
        explicit body set; the sets win when both are given.
        """
        self.model = model
        self.data = data
        robot_bodies = self._bodies(model, robot_body_ids, robot_base_body_id, "robot")
        left_bodies = self._bodies(model, left_finger_body_ids, left_finger_body_id, "left finger")
        right_bodies = self._bodies(model, right_finger_body_ids, right_finger_body_id, "right finger")
        if left_bodies & right_bodies:
            raise ValueError("Left and right finger body trees must not overlap.")
        self.left_finger_geoms = frozenset(collision_geoms_for_bodies(model, left_bodies))
        self.right_finger_geoms = frozenset(collision_geoms_for_bodies(model, right_bodies))
        robot_geoms = collision_geoms_for_bodies(model, robot_bodies)
        self.body_geoms = frozenset(robot_geoms - self.left_finger_geoms - self.right_finger_geoms)
        self.robot_geoms = frozenset(robot_geoms)
        self.graspable_body_ids = frozenset(int(item) for item in graspable_body_ids)
        if not self.body_geoms or not self.left_finger_geoms or not self.right_finger_geoms:
            raise ValueError("Robot contact geometry groups must all be non-empty.")
        self._body_force_n = 0.0
        self._left_force_by_body: dict[int, float] = {}
        self._right_force_by_body: dict[int, float] = {}

    @classmethod
    def for_geometry(
        cls,
        *,
        model: Any,
        data: Any,
        geometry: Any,
        graspable_body_ids: set[int] | frozenset[int],
    ) -> MujocoContactMonitor:
        """A monitor for one arm described by a ``RobotContactGeometry``."""
        return cls(
            model=model,
            data=data,
            graspable_body_ids=graspable_body_ids,
            robot_body_ids=geometry.robot_body_ids or None,
            left_finger_body_ids=geometry.left_finger_body_ids or None,
            right_finger_body_ids=geometry.right_finger_body_ids or None,
            robot_base_body_id=geometry.robot_base_body_id,
            left_finger_body_id=geometry.left_finger_body_id,
            right_finger_body_id=geometry.right_finger_body_id,
        )

    @staticmethod
    def _bodies(model: Any, explicit: Any, root: int | None, name: str) -> set[int]:
        if explicit:
            return {int(body) for body in explicit}
        if root is None:
            raise ValueError(f"Give the {name} bodies as a root body or as a body set.")
        return descendant_body_ids(model, root)

    def begin_control_step(self) -> None:
        self._body_force_n = 0.0
        self._left_force_by_body.clear()
        self._right_force_by_body.clear()

    def observe_physics_step(self) -> None:
        import mujoco

        body_force_by_external: dict[int, float] = defaultdict(float)
        self_force_by_pair: dict[tuple[int, int], float] = defaultdict(float)
        left_force_by_body: dict[int, float] = defaultdict(float)
        right_force_by_body: dict[int, float] = defaultdict(float)
        wrench = np.zeros(6, dtype=np.float64)
        for contact_index in range(int(self.data.ncon)):
            contact = self.data.contact[contact_index]
            geom1 = int(contact.geom1)
            geom2 = int(contact.geom2)
            geom1_is_robot = geom1 in self.robot_geoms
            geom2_is_robot = geom2 in self.robot_geoms
            if geom1_is_robot and geom2_is_robot:
                robot_geom = external_geom = None
            elif geom1_is_robot:
                robot_geom, external_geom = geom1, geom2
            elif geom2_is_robot:
                robot_geom, external_geom = geom2, geom1
            else:
                continue
            wrench.fill(0.0)
            mujoco.mj_contactForce(self.model, self.data, contact_index, wrench)
            normal_force = max(0.0, float(wrench[0]))
            if normal_force <= 0.0:
                continue
            if geom1_is_robot and geom2_is_robot:
                pair = (min(geom1, geom2), max(geom1, geom2))
                self_force_by_pair[pair] += normal_force
                continue
            assert robot_geom is not None and external_geom is not None
            external_body = int(self.model.geom_bodyid[external_geom])
            if robot_geom in self.left_finger_geoms:
                if external_body in self.graspable_body_ids:
                    left_force_by_body[external_body] += normal_force
                else:
                    body_force_by_external[external_body] += normal_force
            elif robot_geom in self.right_finger_geoms:
                if external_body in self.graspable_body_ids:
                    right_force_by_body[external_body] += normal_force
                else:
                    body_force_by_external[external_body] += normal_force
            elif robot_geom in self.body_geoms:
                body_force_by_external[external_body] += normal_force

        collision_forces = (*body_force_by_external.values(), *self_force_by_pair.values())
        if collision_forces:
            self._body_force_n = max(self._body_force_n, max(collision_forces))
        for body_id, force in left_force_by_body.items():
            self._left_force_by_body[body_id] = max(self._left_force_by_body.get(body_id, 0.0), force)
        for body_id, force in right_force_by_body.items():
            self._right_force_by_body[body_id] = max(
                self._right_force_by_body.get(body_id, 0.0),
                force,
            )

    def finish_control_step(self) -> ContactForces:
        object_ids = sorted(set(self._left_force_by_body) | set(self._right_force_by_body))
        contacts = tuple(
            GraspContact(
                object_body_id=body_id,
                left_force_n=self._left_force_by_body.get(body_id, 0.0),
                right_force_n=self._right_force_by_body.get(body_id, 0.0),
            )
            for body_id in object_ids
        )
        return ContactForces(body_force_n=self._body_force_n, grasp_contacts=contacts)
