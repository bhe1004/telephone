"""Render the panel from above and draw the four trace paths on it."""
import cv2
import mujoco
import numpy as np

from telephone.envs.task.surface_trace import make_surface_trace
from telephone.haptics.contact import descendant_body_ids

W, H = 1280, 960
# Validated categorical slots (blue, orange, aqua, violet). The dash pattern is a
# second encoding, so the paths stay distinct in a greyscale print.
STYLE = (
    ("axial",    "#2a78d6", None,           "Axial",    0.78, 30),
    ("diagonal", "#eb6834", (20, 11),       "Diagonal", 0.82, -28),
    ("lateral",  "#1baf7a", (28, 9, 5, 9),  "Lateral",  0.10, 30),
    ("zigzag",   "#4a3aa7", (4, 8),         "Zigzag",   0.26, -28),
)
WHITE = (255, 255, 255)
INK = (58, 58, 56)


def bgr(value):
    value = value.lstrip("#")
    return tuple(int(value[i:i + 2], 16) for i in (4, 2, 0))


def dashed(points, pattern):
    if pattern is None:
        return [points]
    positions = np.concatenate(([0.0], np.cumsum(np.linalg.norm(np.diff(points, axis=0), axis=1))))
    total, runs, cursor, index = positions[-1], [], 0.0, 0
    while cursor < total:
        span = pattern[index % len(pattern)]
        if index % 2 == 0:
            keep = (positions >= cursor) & (positions <= cursor + span)
            if keep.sum() >= 2:
                runs.append(points[keep])
        cursor += span
        index += 1
    return runs


env = make_surface_trace(observations=["state"], render_mode="rgb_array",
                         max_episode_steps=None, terminate_on_success=False)
scene = env.scene
env.reset(seed=0)
model, data = scene.model, scene.data

# The figure is about the panel, so nothing else should be in frame.
hidden = descendant_body_ids(model, env.robot.contact_geometry.robot_base_body_id)
hidden.add(scene.stylus_body_id)
for geom in range(model.ngeom):
    if int(model.geom_bodyid[geom]) in hidden:
        model.geom_rgba[geom, 3] = 0.0
for site in (scene.start_site_id, scene.goal_site_id):
    model.site_rgba[site, 3] = 0.0
# A camera-mounted headlight flattens the relief; let the directional lights shade it.
model.vis.headlight.diffuse[:] = 0.15
model.vis.headlight.ambient[:] = 0.20
model.vis.headlight.specular[:] = 0.0
# A light from straight above leaves the relief invisible; graze it instead.
for light in range(model.nlight):
    model.light_dir[light] = (0.70, 0.34, -0.63)
    model.light_diffuse[light] = (0.85, 0.85, 0.85)
    model.light_ambient[light] = (0.12, 0.12, 0.12)
mujoco.mj_forward(model, data)

cam = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_CAMERA, "top")
renderer = mujoco.Renderer(model, height=H, width=W)
renderer.update_scene(data, camera=cam)
image = cv2.cvtColor(renderer.render(), cv2.COLOR_RGB2BGR)
renderer.close()

cam_pos = model.cam_pos[cam].astype(np.float64)
tan_half = np.tan(np.radians(float(model.cam_fovy[cam])) / 2.0)
aspect = W / H


def project(point):
    rel = np.asarray(point, dtype=np.float64) - cam_pos
    depth = -rel[2]
    return (W / 2.0 * (1.0 + (rel[0] / depth) / (tan_half * aspect)),
            H / 2.0 * (1.0 - (rel[1] / depth) / tan_half))


def label(text, anchor, colour, scale=0.7):
    (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_DUPLEX, scale, 2)
    origin = (int(anchor[0] - tw / 2), int(anchor[1] + th / 2))
    cv2.putText(image, text, origin, cv2.FONT_HERSHEY_DUPLEX, scale, WHITE, 6, cv2.LINE_AA)
    cv2.putText(image, text, origin, cv2.FONT_HERSHEY_DUPLEX, scale, colour, 2, cv2.LINE_AA)


for name, colour_hex, pattern, text, label_at, dy in STYLE:
    colour = bgr(colour_hex)
    scene.path = name
    points = np.array([project(scene.path_point(t)) for t in np.linspace(0, 1, 400)])
    for width, shade in ((9, WHITE), (4, colour)):
        for run in dashed(points, pattern):
            cv2.polylines(image, [run.reshape(-1, 1, 2).astype(np.int32)], False,
                          shade, width, cv2.LINE_AA)
    start = points[0]
    cv2.circle(image, (int(start[0]), int(start[1])), 10, WHITE, -1, cv2.LINE_AA)
    cv2.circle(image, (int(start[0]), int(start[1])), 7, colour, -1, cv2.LINE_AA)
    anchor = points[int(label_at * (len(points) - 1))]
    label(text, (anchor[0], anchor[1] + dy), colour)

half_x, half_y = scene.panel_half_extent
panel = scene.panel_position
box = np.array([project((panel[0] + sx * half_x, panel[1] + sy * half_y, panel[2]))
                for sx in (-1, 1) for sy in (-1, 1)])
x0, y0 = box.min(axis=0) - (16, 14)
x1, y1 = box.max(axis=0) + (16, 14)
image = image[max(0, int(y0)):int(y1), max(0, int(x0)):int(x1)]

out = "/home/home/telephone/paper/figs/trace_paths.png"
cv2.imwrite(out, image)
print("saved", out, image.shape)
env.close()
