"""Process bootstrap that prevents ROS overlays from shadowing Telephone wheels."""

from __future__ import annotations

import os
import sys
import sysconfig


def prefer_active_python_environment() -> None:
    """Remove known ROS overlay paths before MuJoCo/Pinocchio are imported."""
    os.environ.pop("PYTHONPATH", None)
    sys.path[:] = [path for path in sys.path if "/opt/ros/" not in path and "/ros2_ws/" not in path]
    environment_sites = [
        sysconfig.get_paths().get("purelib"),
        sysconfig.get_paths().get("platlib"),
    ]
    for path in reversed([item for item in environment_sites if item]):
        if path in sys.path:
            sys.path.remove(path)
        sys.path.insert(0, path)
