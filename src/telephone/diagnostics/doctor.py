"""Minimal read-only diagnostics for the Phase 1 runtime."""

from __future__ import annotations

import importlib.util
import os
import platform
import shutil
import site
import sys
from importlib.metadata import PackageNotFoundError, distribution, version
from pathlib import Path

from telephone.config import RuntimeConfig
from telephone.diagnostics.report import CheckResult, CheckStatus, DoctorReport

EXPECTED_PACKAGES = (
    ("telephone", "telephone"),
    ("aiohttp", "aiohttp"),
    ("numpy", "numpy"),
    ("mujoco", "mujoco"),
    ("pin", "pinocchio"),
    ("qrcode", "qrcode"),
    ("lerobot", "lerobot"),
    ("opencv-python", "cv2"),
    ("pygame", "pygame"),
    ("torch", "torch"),
)


def _cloudflared_check() -> CheckResult:
    executable = shutil.which("cloudflared")
    return CheckResult(
        name="executable:cloudflared",
        status=CheckStatus.PASS if executable is not None else CheckStatus.WARN,
        summary=executable or "not installed (Galaxy WebXR QR tunnel unavailable)",
        remediation=(
            None
            if executable is not None
            else "Install cloudflared before using `telephone webxr`; native UDP is unaffected."
        ),
    )


def _display_path(path: Path) -> str:
    try:
        return "~/" + str(path.resolve().relative_to(Path.home().resolve()))
    except (OSError, ValueError):
        return str(path)


def _python_check() -> CheckResult:
    current = sys.version_info[:3]
    supported = current[:2] == (3, 10)
    return CheckResult(
        name="python",
        status=CheckStatus.PASS if supported else CheckStatus.FAIL,
        summary=f"{platform.python_implementation()} {platform.python_version()} on {platform.system()}",
        remediation=None if supported else "Use the Telephone Python 3.10 environment.",
    )


def _package_check(distribution_name: str, module_name: str) -> CheckResult:
    try:
        package_version = version(distribution_name)
        package = distribution(distribution_name)
    except PackageNotFoundError:
        return CheckResult(
            name=f"package:{distribution_name}",
            status=CheckStatus.FAIL,
            summary="not installed",
            remediation=f'Run: python -m pip install "{distribution_name}"',
        )

    spec = importlib.util.find_spec(module_name)
    if spec is None:
        return CheckResult(
            name=f"package:{distribution_name}",
            status=CheckStatus.FAIL,
            summary=f"version {package_version} is installed but module {module_name!r} is unavailable",
            remediation="Reinstall the package in the active Python environment.",
        )

    origin = Path(spec.origin) if spec.origin else Path(package.locate_file(""))
    origin_text = _display_path(origin)
    if distribution_name == "pin" and ("/opt/ros/" in str(origin) or "/ros2_ws/" in str(origin)):
        return CheckResult(
            name=f"package:{distribution_name}",
            status=CheckStatus.WARN,
            summary=f"distribution {package_version} installed; module resolves to {origin_text}",
            remediation="Remove ROS paths from PYTHONPATH when launching Telephone.",
        )

    user_site = Path(site.getusersitepackages()).expanduser()
    try:
        from_user_site = origin.resolve().is_relative_to(user_site.resolve())
    except (OSError, ValueError):
        from_user_site = False

    if distribution_name in {"torch", "pin"} and from_user_site:
        return CheckResult(
            name=f"package:{distribution_name}",
            status=CheckStatus.WARN,
            summary=f"{package_version} from user site ({origin_text})",
            remediation="Install it inside the active Telephone environment before release validation.",
        )

    return CheckResult(
        name=f"package:{distribution_name}",
        status=CheckStatus.PASS,
        summary=f"{package_version} ({origin_text})",
    )


def _pinocchio_shadow_check() -> CheckResult:
    spec = importlib.util.find_spec("pinocchio")
    if spec is None or spec.origin is None:
        return CheckResult(
            name="pinocchio-origin",
            status=CheckStatus.FAIL,
            summary="Pinocchio module not found",
            remediation='Run: python -m pip install "pin==4.0.0"',
        )
    origin = Path(spec.origin)
    text = str(origin)
    if "/opt/ros/" in text or "/ros2_ws/" in text:
        return CheckResult(
            name="pinocchio-origin",
            status=CheckStatus.WARN,
            summary=f"ROS overlay shadows the Telephone package ({_display_path(origin)})",
            remediation=(
                "Launch Telephone without ROS PYTHONPATH entries or use the packaged launcher boundary."
            ),
        )
    return CheckResult(
        name="pinocchio-origin",
        status=CheckStatus.PASS,
        summary=_display_path(origin),
    )


def _path_check(name: str, path: Path) -> CheckResult:
    if path.exists() and not path.is_dir():
        return CheckResult(
            name=f"path:{name}",
            status=CheckStatus.FAIL,
            summary=f"{_display_path(path)} exists but is not a directory",
            remediation="Choose a directory path in the dashboard settings.",
        )

    candidate = path
    while not candidate.exists() and candidate != candidate.parent:
        candidate = candidate.parent
    writable = candidate.is_dir() and os.access(candidate, os.W_OK | os.X_OK)
    return CheckResult(
        name=f"path:{name}",
        status=CheckStatus.PASS if writable else CheckStatus.FAIL,
        summary=f"{_display_path(path)} (nearest existing parent: {_display_path(candidate)})",
        remediation=None if writable else "Choose a writable PC-local path in the dashboard settings.",
    )


def _dashboard_check(config: RuntimeConfig) -> CheckResult:
    is_local = config.dashboard_host in {"127.0.0.1", "localhost"}
    return CheckResult(
        name="dashboard-bind",
        status=CheckStatus.PASS if is_local else CheckStatus.FAIL,
        summary=f"{config.dashboard_host}:{config.dashboard_port}",
        remediation=None if is_local else "Bind the admin dashboard to localhost only.",
    )


def _camera_preview_check() -> CheckResult:
    if platform.system() != "Linux":
        return CheckResult(
            name="camera-preview-display",
            status=CheckStatus.PASS,
            summary=f"{platform.system()} desktop display",
        )
    display = os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")
    return CheckResult(
        name="camera-preview-display",
        status=CheckStatus.PASS if display else CheckStatus.WARN,
        summary=display or "no Wayland/X11 display detected",
        remediation=(
            None
            if display
            else "Run PC camera adjustment from a desktop session; default/headless cameras still work."
        ),
    )


def run_doctor(config: RuntimeConfig) -> DoctorReport:
    """Collect diagnostics without importing heavy runtime integrations or writing files."""
    checks: list[CheckResult] = [_python_check()]
    checks.extend(
        _package_check(distribution_name, module_name) for distribution_name, module_name in EXPECTED_PACKAGES
    )
    checks.append(_pinocchio_shadow_check())
    checks.append(_cloudflared_check())
    checks.append(_dashboard_check(config))
    checks.append(_camera_preview_check())
    checks.extend(
        (
            _path_check("config", config.paths.config_dir),
            _path_check("cache", config.paths.cache_dir),
            _path_check("dataset", config.paths.dataset_root),
        )
    )
    return DoctorReport(checks=tuple(checks))
