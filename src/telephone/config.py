"""Typed runtime configuration with platform-standard default paths."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from telephone.errors import ConfigurationError


@dataclass(frozen=True)
class RuntimePaths:
    config_dir: Path
    data_dir: Path
    cache_dir: Path
    log_dir: Path
    dataset_root: Path


@dataclass(frozen=True)
class RuntimeConfig:
    paths: RuntimePaths
    dashboard_host: str = "127.0.0.1"
    dashboard_port: int = 8000
    log_level: str = "INFO"
    udp_bind_host: str = "0.0.0.0"
    udp_bind_port: int = 5555
    udp_packet_timeout_s: float = 0.2
    teleop_control_rate_hz: float = 30.0


def _base_path(environment: Mapping[str, str], key: str, fallback: Path) -> Path:
    value = environment.get(key)
    return Path(value).expanduser() if value else fallback


def default_paths(environment: Mapping[str, str] | None = None) -> RuntimePaths:
    env = os.environ if environment is None else environment
    home = Path(env.get("HOME", str(Path.home()))).expanduser()
    config_base = _base_path(env, "XDG_CONFIG_HOME", home / ".config")
    data_base = _base_path(env, "XDG_DATA_HOME", home / ".local" / "share")
    cache_base = _base_path(env, "XDG_CACHE_HOME", home / ".cache")
    config_dir = config_base / "telephone"
    data_dir = data_base / "telephone"
    cache_dir = cache_base / "telephone"
    return RuntimePaths(
        config_dir=config_dir,
        data_dir=data_dir,
        cache_dir=cache_dir,
        log_dir=data_dir / "logs",
        dataset_root=data_dir / "datasets",
    )


def _expect_object(value: object, *, source: Path) -> dict:
    if not isinstance(value, dict):
        raise ConfigurationError(f"Configuration must be a JSON object: {source}")
    return value


def _validate_host(host: object) -> str:
    if not isinstance(host, str) or not host:
        raise ConfigurationError("dashboard.host must be a non-empty string")
    if host not in {"127.0.0.1", "localhost"}:
        raise ConfigurationError(
            "Dashboard must use the supported IPv4 localhost binding.",
            hint="Use 127.0.0.1; remote control belongs to an authenticated transport.",
        )
    return host


def _validate_port(port: object) -> int:
    if isinstance(port, bool) or not isinstance(port, int) or not 0 <= port <= 65535:
        raise ConfigurationError("dashboard.port must be an integer from 0 to 65535")
    return port


def _validate_positive_number(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ConfigurationError(f"{field} must be a positive number")
    return float(value)


def _validate_udp_host(host: object) -> str:
    if not isinstance(host, str) or host not in {"0.0.0.0", "127.0.0.1", "localhost"}:
        raise ConfigurationError("udp.bind_host must be 0.0.0.0, 127.0.0.1, or localhost")
    return host


def load_config(path: Path | None = None, *, environment: Mapping[str, str] | None = None) -> RuntimeConfig:
    paths = default_paths(environment)
    source = paths.config_dir / "config.json" if path is None else Path(path).expanduser()
    if not source.exists():
        return RuntimeConfig(paths=paths)

    try:
        with source.open(encoding="utf-8") as file:
            raw = _expect_object(json.load(file), source=source)
    except json.JSONDecodeError as error:
        raise ConfigurationError(
            f"Invalid JSON configuration: {source}",
            hint=f"Line {error.lineno}, column {error.colno}: {error.msg}",
        ) from error
    except OSError as error:
        raise ConfigurationError(f"Could not read configuration: {source}", hint=str(error)) from error

    unknown = set(raw) - {"dashboard", "udp", "teleop", "log_level", "dataset_root"}
    if unknown:
        raise ConfigurationError(f"Unknown configuration fields: {sorted(unknown)}")

    dashboard = raw.get("dashboard", {})
    if not isinstance(dashboard, dict):
        raise ConfigurationError("dashboard must be a JSON object")
    dashboard_unknown = set(dashboard) - {"host", "port"}
    if dashboard_unknown:
        raise ConfigurationError(f"Unknown dashboard fields: {sorted(dashboard_unknown)}")

    udp = raw.get("udp", {})
    if not isinstance(udp, dict):
        raise ConfigurationError("udp must be a JSON object")
    udp_unknown = set(udp) - {"bind_host", "bind_port", "packet_timeout_s"}
    if udp_unknown:
        raise ConfigurationError(f"Unknown udp fields: {sorted(udp_unknown)}")

    teleop = raw.get("teleop", {})
    if not isinstance(teleop, dict):
        raise ConfigurationError("teleop must be a JSON object")
    teleop_unknown = set(teleop) - {"control_rate_hz"}
    if teleop_unknown:
        raise ConfigurationError(f"Unknown teleop fields: {sorted(teleop_unknown)}")

    log_level = raw.get("log_level", "INFO")
    if not isinstance(log_level, str) or log_level.upper() not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
        raise ConfigurationError("log_level must be DEBUG, INFO, WARNING, or ERROR")

    dataset_root_raw = raw.get("dataset_root")
    if dataset_root_raw is not None:
        if not isinstance(dataset_root_raw, str) or not dataset_root_raw:
            raise ConfigurationError("dataset_root must be a non-empty path string")
        paths = RuntimePaths(
            config_dir=paths.config_dir,
            data_dir=paths.data_dir,
            cache_dir=paths.cache_dir,
            log_dir=paths.log_dir,
            dataset_root=Path(dataset_root_raw).expanduser(),
        )

    return RuntimeConfig(
        paths=paths,
        dashboard_host=_validate_host(dashboard.get("host", "127.0.0.1")),
        dashboard_port=_validate_port(dashboard.get("port", 8000)),
        log_level=log_level.upper(),
        udp_bind_host=_validate_udp_host(udp.get("bind_host", "0.0.0.0")),
        udp_bind_port=_validate_port(udp.get("bind_port", 5555)),
        udp_packet_timeout_s=_validate_positive_number(
            udp.get("packet_timeout_s", 0.2), "udp.packet_timeout_s"
        ),
        teleop_control_rate_hz=_validate_positive_number(
            teleop.get("control_rate_hz", 30.0), "teleop.control_rate_hz"
        ),
    )
