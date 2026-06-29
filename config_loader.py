"""Load teleop and Franka environment JSON configs into typed dataclasses.

Default layout:
- ``teleop_algo/config.json``  -> TeleopConfig
- ``franka_env/config.json``   -> EnvironmentConfig (+ obstacles)

``load_configs(config_dir)`` optionally deep-merges ``teleop.json`` and
``environment.json`` from the override directory on top of the defaults.
"""
from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from franka_env.config import (
    ControlConfig,
    RobotConfig,
    StabilizationConfig,
    ViewerConfig,
)

ROOT = Path(__file__).resolve().parent

DEFAULT_PATHS = {
    "teleop": ROOT / "teleop_algo" / "config.json",
    "environment": ROOT / "franka_env" / "config.json",
}


@dataclass(frozen=True)
class ObstacleSpec:
    name: str
    type: str
    pos: np.ndarray
    size: float
    rgba: tuple[float, float, float, float]


@dataclass(frozen=True)
class TeleopServerConfig:
    host: str
    port: int
    index_path: Path


@dataclass(frozen=True)
class PhoneMappingConfig:
    accel_filter_alpha: float
    accel_deadband: float
    vel_gain: float
    vel_leak: float
    v_max: float
    dp_max: float
    zupt_accel_thresh: float
    zupt_gyro_thresh: float
    zupt_count: int
    rot_gate_thresh: float
    engage_settle_time: float
    bias_adapt_alpha: float
    use_accel_g_fallback: bool
    world_to_robot: np.ndarray
    orientation_scale: np.ndarray
    max_angle_deg: np.ndarray
    workspace_min: np.ndarray
    workspace_max: np.ndarray


@dataclass(frozen=True)
class WebXRMappingConfig:
    position_scale: np.ndarray
    pos_axis_map: np.ndarray
    orientation_scale: float
    workspace_min: np.ndarray
    workspace_max: np.ndarray


@dataclass(frozen=True)
class TeleopControlConfig:
    position_gain: float
    orientation_gain: float
    max_linear_speed: float
    max_angular_speed: float


@dataclass(frozen=True)
class TeleopConfig:
    server: TeleopServerConfig
    phone: PhoneMappingConfig
    webxr: WebXRMappingConfig
    control: TeleopControlConfig


@dataclass(frozen=True)
class EnvironmentConfig:
    robot: RobotConfig
    control: ControlConfig
    stabilization: StabilizationConfig
    viewer: ViewerConfig
    pinocchio_xml_name: str
    obstacles: list[ObstacleSpec] = field(default_factory=list)


@dataclass(frozen=True)
class ConfigBundle:
    teleop: TeleopConfig
    environment: EnvironmentConfig


def _strip_comments(obj):
    if isinstance(obj, dict):
        return {k: _strip_comments(v) for k, v in obj.items() if not k.startswith("_")}
    if isinstance(obj, list):
        return [_strip_comments(v) for v in obj]
    return obj


def _load_json(path: Path) -> dict:
    with open(path, "r") as f:
        return _strip_comments(json.load(f))


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def _read(section: str, config_dir: Path | None) -> dict:
    data = _load_json(DEFAULT_PATHS[section])
    if config_dir is not None:
        override_path = Path(config_dir) / f"{section}.json"
        if override_path.exists():
            data = _deep_merge(data, _load_json(override_path))
    return data


def _build_teleop(d: dict) -> TeleopConfig:
    server = d["server"]
    phone = d["phone"]
    control = d["control"]
    webxr = d.get("webxr", {})
    index_path = Path(server.get("index_path", "index.html"))
    if not index_path.is_absolute():
        index_path = ROOT / index_path
    return TeleopConfig(
        server=TeleopServerConfig(
            host=str(server.get("host", "0.0.0.0")),
            port=int(server.get("port", 8000)),
            index_path=index_path,
        ),
        phone=PhoneMappingConfig(
            accel_filter_alpha=float(phone["accel_filter_alpha"]),
            accel_deadband=float(phone.get("accel_deadband", 0.0)),
            vel_gain=float(phone["vel_gain"]),
            vel_leak=float(phone["vel_leak"]),
            v_max=float(phone["v_max"]),
            dp_max=float(phone["dp_max"]),
            zupt_accel_thresh=float(phone["zupt_accel_thresh"]),
            zupt_gyro_thresh=float(phone["zupt_gyro_thresh"]),
            zupt_count=int(phone["zupt_count"]),
            rot_gate_thresh=float(phone["rot_gate_thresh"]),
            engage_settle_time=float(phone.get("engage_settle_time", 0.3)),
            bias_adapt_alpha=float(phone.get("bias_adapt_alpha", 0.0)),
            use_accel_g_fallback=bool(phone.get("use_accel_g_fallback", False)),
            world_to_robot=np.asarray(phone["world_to_robot"], dtype=np.float64),
            orientation_scale=np.asarray(phone["orientation_scale"], dtype=np.float64),
            max_angle_deg=np.asarray(phone["max_angle_deg"], dtype=np.float64),
            workspace_min=np.asarray(phone["workspace_min"], dtype=np.float64),
            workspace_max=np.asarray(phone["workspace_max"], dtype=np.float64),
        ),
        webxr=WebXRMappingConfig(
            position_scale=np.asarray(webxr.get("position_scale", [1.0, 1.0, 1.0]), dtype=np.float64),
            pos_axis_map=np.asarray(
                webxr.get("pos_axis_map", [[0.0, 0.0, -1.0], [-1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]),
                dtype=np.float64,
            ),
            orientation_scale=float(webxr.get("orientation_scale", 1.0)),
            workspace_min=np.asarray(
                webxr.get("workspace_min", phone["workspace_min"]), dtype=np.float64
            ),
            workspace_max=np.asarray(
                webxr.get("workspace_max", phone["workspace_max"]), dtype=np.float64
            ),
        ),
        control=TeleopControlConfig(
            position_gain=float(control["position_gain"]),
            orientation_gain=float(control["orientation_gain"]),
            max_linear_speed=float(control["max_linear_speed"]),
            max_angular_speed=float(control["max_angular_speed"]),
        ),
    )


def _build_obstacles(items: list) -> list[ObstacleSpec]:
    obstacles = []
    for item in items:
        if not isinstance(item, dict) or "pos" not in item:
            continue
        if not item.get("enabled", True):
            continue
        obstacles.append(
            ObstacleSpec(
                name=str(item.get("name", f"obstacle_{len(obstacles)}")),
                type=str(item.get("type", "sphere")),
                pos=np.asarray(item["pos"], dtype=np.float64),
                size=float(item.get("size", 0.05)),
                rgba=tuple(item.get("rgba", [0.9, 0.3, 0.2, 0.6])),
            )
        )
    return obstacles


def _build_environment(d: dict) -> EnvironmentConfig:
    r = d["robot"]
    c = d["control"]
    s = d["stabilization"]
    v = d["viewer"]
    robot = RobotConfig(
        xml_path=(ROOT / r["xml_path"]),
        arm_joint_names=tuple(r["arm_joint_names"]),
        ee_body_name=r["ee_body_name"],
        target_body_name=r["target_body_name"],
        q_init=np.asarray(r["q_init"], dtype=np.float64),
        disable_gravity=bool(r["disable_gravity"]),
    )
    control = ControlConfig(
        kp=np.asarray(c["kp"], dtype=np.float64),
        kd=np.asarray(c["kd"], dtype=np.float64),
        tau_max=np.asarray(c["tau_max"], dtype=np.float64),
    )
    stabilization = StabilizationConfig(
        control_rate=float(s["control_rate"]),
        ik_max_iters=int(s["ik_max_iters"]),
        ik_tol=float(s["ik_tol"]),
        ik_step=float(s["ik_step"]),
        ik_damping=float(s["ik_damping"]),
        ik_orientation_weight=float(s["ik_orientation_weight"]),
        ik_orientation_tol=float(s["ik_orientation_tol"]),
        ik_posture_gain=float(s["ik_posture_gain"]),
    )
    viewer = ViewerConfig(
        speed=float(v["speed"]),
        path_marker_size=float(v["path_marker_size"]),
        trace_marker_size=float(v["trace_marker_size"]),
        path_line_width=float(v["path_line_width"]),
        trace_line_width=float(v["trace_line_width"]),
        trace_point_stride=int(v["trace_point_stride"]),
        trace_max_points=int(v["trace_max_points"]),
        camera_azimuth=float(v["camera_azimuth"]),
        camera_elevation=float(v["camera_elevation"]),
        camera_distance=float(v["camera_distance"]),
        camera_lookat=tuple(float(x) for x in v["camera_lookat"]),
    )
    return EnvironmentConfig(
        robot=robot,
        control=control,
        stabilization=stabilization,
        viewer=viewer,
        pinocchio_xml_name=str(r.get("pinocchio_xml_name", "fr3.xml")),
        obstacles=_build_obstacles(d.get("obstacles", [])),
    )


def load_configs(config_dir: str | Path | None = None) -> ConfigBundle:
    return ConfigBundle(
        teleop=_build_teleop(_read("teleop", config_dir)),
        environment=_build_environment(_read("environment", config_dir)),
    )
