from dataclasses import dataclass, field
from pathlib import Path

import numpy as np


PACKAGE_ROOT = Path(__file__).resolve().parent


@dataclass(frozen=True)
class RobotConfig:
    xml_path: Path = PACKAGE_ROOT / "assets/xml/fr3/scene_base.xml"
    arm_joint_names: tuple[str, ...] = tuple(f"fr3_joint{i}" for i in range(1, 8))
    ee_body_name: str = "fr3_fingertip_center"
    target_body_name: str = "target"
    q_init: np.ndarray = field(
        default_factory=lambda: np.array([0.0, -0.785, 0.0, -2.356, 0.0, 1.571, 0.785])
    )
    disable_gravity: bool = True


@dataclass(frozen=True)
class ControlConfig:
    kp: np.ndarray = field(
        default_factory=lambda: np.array([150.0, 150.0, 150.0, 150.0, 50.0, 50.0, 50.0])
    )
    kd: np.ndarray = field(
        default_factory=lambda: np.array([35.0, 35.0, 35.0, 35.0, 10.0, 10.0, 10.0])
    )
    tau_max: np.ndarray = field(
        default_factory=lambda: np.array([87.0, 87.0, 87.0, 87.0, 12.0, 12.0, 12.0])
    )


@dataclass(frozen=True)
class StabilizationConfig:
    control_rate: float = 100.0
    ik_max_iters: int = 120
    ik_tol: float = 2e-3
    ik_step: float = 0.6
    ik_damping: float = 1e-4
    ik_orientation_weight: float = 0.35
    ik_orientation_tol: float = 3e-2
    ik_posture_gain: float = 0.08


@dataclass(frozen=True)
class ViewerConfig:
    speed: float = 1.0
    path_marker_size: float = 0.012
    trace_marker_size: float = 0.004
    path_line_width: float = 0.004
    trace_line_width: float = 0.002
    trace_point_stride: int = 0
    trace_max_points: int = 300
    camera_azimuth: float = 135
    camera_elevation: float = -22
    camera_distance: float = 1.9
    camera_lookat: tuple[float, float, float] = (0.35, 0.0, 0.5)
