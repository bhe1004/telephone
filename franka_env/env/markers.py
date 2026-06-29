import mujoco
import numpy as np


def add_sphere_marker(scene, pos, radius, rgba):
    if scene.ngeom >= scene.maxgeom:
        return
    geom = scene.geoms[scene.ngeom]
    mujoco.mjv_initGeom(
        geom,
        mujoco.mjtGeom.mjGEOM_SPHERE,
        np.array([radius, radius, radius], dtype=np.float64),
        np.asarray(pos, dtype=np.float64),
        np.eye(3).reshape(-1),
        np.asarray(rgba, dtype=np.float32),
    )
    scene.ngeom += 1


def add_capsule_marker(scene, p0, p1, width, rgba):
    if scene.ngeom >= scene.maxgeom:
        return
    p0 = np.asarray(p0, dtype=np.float64)
    p1 = np.asarray(p1, dtype=np.float64)
    if np.linalg.norm(p1 - p0) < 1e-6:
        return
    geom = scene.geoms[scene.ngeom]
    mujoco.mjv_connector(geom, mujoco.mjtGeom.mjGEOM_CAPSULE, width, p0, p1)
    geom.rgba[:] = np.asarray(rgba, dtype=np.float32)
    scene.ngeom += 1


def _downsample_points(points, max_points):
    if max_points is None or len(points) <= max_points:
        return points
    idx = np.linspace(0, len(points) - 1, max_points).astype(np.int32)
    return points[idx]


def draw_polyline(
    scene,
    points,
    line_rgba,
    point_rgba,
    point_size,
    line_width,
    point_stride=1,
    max_points=None,
):
    if points is None or len(points) == 0:
        return
    points = _downsample_points(np.asarray(points), max_points)
    for p0, p1 in zip(points[:-1], points[1:]):
        add_capsule_marker(scene, p0, p1, line_width, line_rgba)
    if point_stride <= 0:
        return
    point_idx = range(0, len(points), point_stride)
    if len(points) > 1 and (len(points) - 1) % point_stride != 0:
        point_idx = list(point_idx) + [len(points) - 1]
    for i in point_idx:
        p = points[i]
        add_sphere_marker(scene, p, point_size, point_rgba)
