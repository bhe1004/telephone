"""Build robot-only MuJoCo specs that a task scene attaches at its robot mount.

A robot module returns a :class:`RobotModel`: an ``MjSpec`` holding the robot
and nothing else (no floor, lights or keyframes), plus the physics options it
needs to grasp reliably. The task scene owns the world; it applies those
options and attaches the robot spec with :func:`attach_robot`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from importlib import resources
from typing import Any

#: Physics options a robot may ask its scene for. MuJoCo keeps the parent's
#: options when a spec is attached, so the scene has to adopt them itself.
SCENE_OPTION_FIELDS = (
    "timestep",
    "integrator",
    "cone",
    "impratio",
    "noslip_iterations",
    "iterations",
    "ls_iterations",
    "gravity",
)

#: Options that make a pinched object stay pinched: the elliptic friction cone
#: and stiff friction constraints. Under the default pyramidal cone an object
#: creeps out of compliant jaws however high the friction coefficients are.
GRASP_OPTIONS: Mapping[str, Any] = {"cone": "elliptic", "impratio": 10.0}


@dataclass(frozen=True)
class RobotModel:
    spec: Any
    scene_options: Mapping[str, Any] = field(default_factory=dict)


RobotModelFactory = Callable[[], RobotModel]


def load_packaged_spec(package: str, filename: str, *, meshdir: str | None = None) -> Any:
    """Load an MJCF from a package directory, resolving its meshes there."""
    import mujoco

    root = resources.files(package)
    with resources.as_file(root.joinpath(filename)) as path:
        spec = mujoco.MjSpec.from_file(str(path))
        if meshdir is not None:
            spec.meshdir = str(path.parent / meshdir)
    return spec


def strip_scene_elements(spec: Any) -> None:
    """Remove what a scene, not a robot, should own: keyframes and lights."""
    for key in list(spec.keys):
        spec.delete(key)
    for light in list(spec.lights):
        spec.delete(light)


def motorize(spec: Any, actuators: Mapping[str, float]) -> None:
    """Turn the named actuators into torque motors limited to ``±limit``.

    Telephone's controllers compute joint torques themselves, so a model that
    ships servo-style position actuators is converted to direct torque.
    """
    for name, limit in actuators.items():
        actuator = spec.actuator(name)
        if actuator is None:
            raise ValueError(f"Robot model has no actuator {name!r}.")
        actuator.set_to_motor()
        actuator.ctrllimited = 1
        actuator.ctrlrange = [-float(limit), float(limit)]
        actuator.forcelimited = 1
        actuator.forcerange = [-float(limit), float(limit)]


def add_tool_body(
    spec: Any, *, site: str, name: str, offset: tuple[float, float, float] = (0.0, 0.0, 0.0)
) -> None:
    """Add a massless body at ``site`` so the tool frame is a body like Franka's.

    ``offset`` moves the body along the site's own axes, for a model whose
    site marks the wrist rather than the point between the fingers.
    """
    import numpy as np

    anchor = spec.site(site)
    if anchor is None:
        raise ValueError(f"Robot model has no site {site!r}.")
    quat = np.asarray(anchor.quat, dtype=float)
    rotation = np.zeros(9)
    mujoco_quat_to_mat(rotation, quat / np.linalg.norm(quat))
    position = np.asarray(anchor.pos, dtype=float) + rotation.reshape(3, 3) @ np.asarray(offset)
    anchor.parent.add_body(name=name, pos=position.tolist(), quat=list(anchor.quat))


def mujoco_quat_to_mat(out: Any, quat: Any) -> None:
    import mujoco

    mujoco.mju_quat2Mat(out, quat)


def attach_robot(scene: Any, robot: RobotModel, *, frame: Any | None = None) -> None:
    """Adopt the robot's physics options, then attach it at ``frame`` (or the origin)."""
    for name, value in robot.scene_options.items():
        if name not in SCENE_OPTION_FIELDS:
            raise ValueError(f"Robots cannot set scene option {name!r}.")
        setattr(scene.option, name, _option_value(name, value))
    # Matching options keep MuJoCo from warning that it ignored the child's.
    for name in SCENE_OPTION_FIELDS:
        setattr(robot.spec.option, name, getattr(scene.option, name))
    if frame is None:
        frame = scene.worldbody.add_frame()
    scene.attach(robot.spec, frame=frame, prefix="")


def _option_value(name: str, value: Any) -> Any:
    import mujoco

    if name == "cone" and isinstance(value, str):
        return {"pyramidal": mujoco.mjtCone.mjCONE_PYRAMIDAL, "elliptic": mujoco.mjtCone.mjCONE_ELLIPTIC}[
            value
        ]
    if name == "integrator" and isinstance(value, str):
        return {
            "euler": mujoco.mjtIntegrator.mjINT_EULER,
            "rk4": mujoco.mjtIntegrator.mjINT_RK4,
            "implicit": mujoco.mjtIntegrator.mjINT_IMPLICIT,
            "implicitfast": mujoco.mjtIntegrator.mjINT_IMPLICITFAST,
        }[value]
    return value
