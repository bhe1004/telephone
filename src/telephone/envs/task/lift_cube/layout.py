"""Where LiftCube puts its table, cube and cameras for each robot.

Robots differ in size by a factor of three (an SO-101 reaches about 0.3 m, a
UR5e about 0.85 m), so one table placement cannot suit them all. The world
frame of every LiftCube scene is the robot's base frame: the robot sits at the
origin and the table, cube and cameras are placed around it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from telephone.errors import ConfigurationError


@dataclass(frozen=True)
class SceneCamera:
    pos: tuple[float, float, float]
    #: MuJoCo ``xyaxes``: the camera's x axis then y axis, in world coordinates.
    xyaxes: tuple[float, float, float, float, float, float]


def look_at(
    eye: tuple[float, float, float], target: tuple[float, float, float]
) -> SceneCamera:
    """A camera at ``eye`` looking at ``target`` with world z up."""
    forward = [t - e for t, e in zip(target, eye, strict=True)]
    norm = math.sqrt(sum(value * value for value in forward))
    forward = [value / norm for value in forward]
    # x = forward x up, y = x x forward (MuJoCo cameras look along -z).
    x = [forward[1], -forward[0], 0.0]
    x_norm = math.sqrt(x[0] ** 2 + x[1] ** 2)
    if x_norm < 1e-9:
        x = [1.0, 0.0, 0.0]
    else:
        x = [value / x_norm for value in x]
    y = [
        x[1] * forward[2] - x[2] * forward[1],
        x[2] * forward[0] - x[0] * forward[2],
        x[0] * forward[1] - x[1] * forward[0],
    ]
    return SceneCamera(pos=eye, xyaxes=(*x, *y))


@dataclass(frozen=True)
class LiftCubeLayout:
    table_center: tuple[float, float]
    table_half_size: tuple[float, float]
    table_top_z: float
    cube_half_size: float
    cube_mass_kg: float
    spawn_x: tuple[float, float]
    spawn_y: tuple[float, float]
    #: Range an explicit ``cube_position`` reset option may use.
    allowed_x: tuple[float, float]
    allowed_y: tuple[float, float]
    lift_height_m: float
    cameras: dict[str, SceneCamera] = field(default_factory=dict)
    #: Floor height; the table stands on it.
    floor_z: float = 0.0

    def __post_init__(self) -> None:
        if self.table_top_z <= self.floor_z:
            raise ValueError("The table top must be above the floor.")
        missing = {"front", "side", "top", "camera_setup_overview"} - set(self.cameras)
        if missing:
            raise ValueError(f"LiftCube layout is missing cameras {sorted(missing)}.")

    @property
    def cube_rest_z(self) -> float:
        # One millimeter of clearance so the cube settles onto the table.
        return self.table_top_z + self.cube_half_size + 0.001

    @property
    def success_z(self) -> float:
        return self.cube_rest_z + self.lift_height_m

    @property
    def spawn_center(self) -> tuple[float, float]:
        return (sum(self.spawn_x) / 2.0, sum(self.spawn_y) / 2.0)


def _cameras(
    center: tuple[float, float, float], distance: float
) -> dict[str, SceneCamera]:
    cx, cy, cz = center
    return {
        "front": look_at((cx + 0.63 * distance, cy, cz + 0.39 * distance), (cx - 0.1 * distance, cy, cz)),
        "side": look_at((cx, cy - 1.15 * distance, cz + 0.37 * distance), (cx, cy, cz + 0.05 * distance)),
        "top": SceneCamera(pos=(cx, cy, cz + 1.07 * distance), xyaxes=(1.0, 0.0, 0.0, 0.0, 1.0, 0.0)),
        "camera_setup_overview": look_at(
            (cx + 1.08 * distance, cy - 1.4 * distance, cz + 0.92 * distance), (cx - 0.1, cy, cz)
        ),
    }


FRANKA_LAYOUT = LiftCubeLayout(
    table_center=(0.52, 0.0),
    table_half_size=(0.32, 0.38),
    table_top_z=0.40,
    cube_half_size=0.03,
    cube_mass_kg=0.12,
    spawn_x=(0.48, 0.56),
    spawn_y=(-0.08, 0.08),
    allowed_x=(0.43, 0.61),
    allowed_y=(-0.15, 0.15),
    lift_height_m=0.129,
    cameras={
        "front": SceneCamera((1.15, 0.0, 0.82), (0.0, 1.0, 0.0, -0.447214, 0.0, 0.894427)),
        "side": SceneCamera((0.52, -1.15, 0.80), (1.0, 0.0, 0.0, 0.0, 0.371391, 0.928477)),
        "top": SceneCamera((0.52, 0.0, 1.50), (1.0, 0.0, 0.0, 0.0, 1.0, 0.0)),
        "camera_setup_overview": SceneCamera(
            (1.6, -1.4, 1.35), (0.791782, 0.610803, 0.0, -0.251784, 0.326387, 0.911085)
        ),
    },
)

UR5E_LAYOUT = LiftCubeLayout(
    table_center=(0.52, 0.0),
    table_half_size=(0.32, 0.38),
    table_top_z=0.40,
    cube_half_size=0.025,
    cube_mass_kg=0.10,
    spawn_x=(0.46, 0.56),
    spawn_y=(-0.08, 0.08),
    allowed_x=(0.40, 0.62),
    allowed_y=(-0.15, 0.15),
    lift_height_m=0.12,
    cameras=dict(FRANKA_LAYOUT.cameras),
)

#: The SO-101 is clamped to the table edge, so the table top is the base plane.
SO101_LAYOUT = LiftCubeLayout(
    table_center=(0.18, 0.0),
    table_half_size=(0.24, 0.30),
    table_top_z=0.0,
    floor_z=-0.75,
    cube_half_size=0.0125,
    cube_mass_kg=0.03,
    spawn_x=(0.17, 0.23),
    spawn_y=(-0.05, 0.05),
    allowed_x=(0.12, 0.28),
    allowed_y=(-0.12, 0.12),
    lift_height_m=0.06,
    cameras=_cameras((0.18, 0.0, 0.0), 0.45),
)

#: OpenArm stands on its pedestal at the origin with both arms reaching forward.
#: OpenArm works with its elbows bent and the hands tilted down in front of
#: the pedestal, so the table stands close and below elbow height.
OPENARM_LAYOUT = LiftCubeLayout(
    table_center=(0.34, 0.0),
    table_half_size=(0.16, 0.40),
    table_top_z=0.25,
    cube_half_size=0.025,
    cube_mass_kg=0.08,
    spawn_x=(0.31, 0.37),
    spawn_y=(-0.08, 0.08),
    allowed_x=(0.22, 0.46),
    allowed_y=(-0.25, 0.25),
    lift_height_m=0.10,
    cameras=_cameras((0.34, 0.0, 0.25), 0.95),
)


LIFT_CUBE_LAYOUTS: dict[str, LiftCubeLayout] = {
    "Franka-v0": FRANKA_LAYOUT,
    "UR5e-v0": UR5E_LAYOUT,
    "SO101-v0": SO101_LAYOUT,
    "OpenArm-v0": OPENARM_LAYOUT,
}


def layout_for(robot_id: str) -> LiftCubeLayout:
    try:
        return LIFT_CUBE_LAYOUTS[robot_id]
    except KeyError as error:
        raise ConfigurationError(
            f"LiftCube has no table layout for robot {robot_id!r}.",
            hint=f"Robots with a LiftCube layout: {sorted(LIFT_CUBE_LAYOUTS)}.",
        ) from error
