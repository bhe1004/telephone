"""Typed runtime configuration with platform-standard default paths."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from telephone.errors import ConfigurationError

CONFIG_VERSION = 1
PROFILE_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


@dataclass(frozen=True)
class RuntimePaths:
    config_dir: Path
    data_dir: Path
    cache_dir: Path
    log_dir: Path
    dataset_root: Path


@dataclass(frozen=True)
class DatasetProfile:
    id: str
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
    native_control_bind_host: str = "0.0.0.0"
    native_control_bind_port: int = 0
    native_control_advertised_host: str | None = None
    dataset_profiles: tuple[DatasetProfile, ...] = ()

    @property
    def dataset_profile_ids(self) -> tuple[str, ...]:
        if not self.dataset_profiles:
            return ("default",)
        return tuple(profile.id for profile in self.dataset_profiles)

    def dataset_root_for(self, profile_id: str | None) -> Path:
        selected = "default" if profile_id is None else profile_id
        if not self.dataset_profiles:
            if selected != "default":
                raise ConfigurationError(f"Unknown dataset profile: {selected}")
            return self.paths.dataset_root
        for profile in self.dataset_profiles:
            if profile.id == selected:
                return profile.dataset_root
        raise ConfigurationError(f"Unknown dataset profile: {selected}")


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


def _validate_native_control_bind_host(host: object) -> str:
    if not isinstance(host, str) or host not in {"0.0.0.0", "127.0.0.1", "localhost"}:
        raise ConfigurationError(
            "native_control.bind_host must be 0.0.0.0, 127.0.0.1, or localhost"
        )
    return host


def _validate_native_control_advertised_host(host: object) -> str | None:
    if host is None:
        return None
    if not isinstance(host, str) or not host.strip():
        raise ConfigurationError("native_control.advertised_host must be null or a non-empty host")
    host = host.strip()
    if host in {"0.0.0.0", "::", "localhost"}:
        raise ConfigurationError(
            "native_control.advertised_host must identify this PC on the phone-accessible network"
        )
    if "/" in host or "://" in host:
        raise ConfigurationError("native_control.advertised_host must be a host, not a URL")
    return host


def _dataset_profiles(raw: object, *, default_root: Path) -> tuple[DatasetProfile, ...]:
    if raw is None:
        return (DatasetProfile(id="default", dataset_root=default_root),)
    if not isinstance(raw, dict) or not raw:
        raise ConfigurationError("dataset_profiles must be a non-empty JSON object")
    profiles: list[DatasetProfile] = []
    for profile_id, value in raw.items():
        if not isinstance(profile_id, str) or PROFILE_ID_PATTERN.fullmatch(profile_id) is None:
            raise ConfigurationError(
                "dataset profile IDs must use 1-64 letters, numbers, dot, underscore, or hyphen"
            )
        if not isinstance(value, dict) or set(value) != {"dataset_root"}:
            raise ConfigurationError(
                f"dataset_profiles.{profile_id} must contain only dataset_root"
            )
        dataset_root = value["dataset_root"]
        if not isinstance(dataset_root, str) or not dataset_root.strip():
            raise ConfigurationError(
                f"dataset_profiles.{profile_id}.dataset_root must be a non-empty path string"
            )
        profiles.append(
            DatasetProfile(
                id=profile_id,
                dataset_root=Path(dataset_root).expanduser(),
            )
        )
    if not any(profile.id == "default" for profile in profiles):
        raise ConfigurationError("dataset_profiles must include a default profile")
    return tuple(profiles)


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

    config_version = raw.get("config_version")
    legacy = config_version is None
    if not legacy and (
        isinstance(config_version, bool)
        or not isinstance(config_version, int)
        or config_version != CONFIG_VERSION
    ):
        raise ConfigurationError(
            f"Unsupported config_version: {config_version!r}",
            hint=f"This Telephone runtime supports config_version {CONFIG_VERSION}.",
        )

    unknown = set(raw) - {
        "config_version",
        "dashboard",
        "native_control",
        "udp",
        "teleop",
        "log_level",
        "dataset_root",
        "dataset_profiles",
    }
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

    native_control = raw.get("native_control", {})
    if not isinstance(native_control, dict):
        raise ConfigurationError("native_control must be a JSON object")
    native_control_unknown = set(native_control) - {"bind_host", "bind_port", "advertised_host"}
    if native_control_unknown:
        raise ConfigurationError(
            f"Unknown native_control fields: {sorted(native_control_unknown)}"
        )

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
    if not legacy and dataset_root_raw is not None:
        raise ConfigurationError(
            "config_version 1 uses dataset_profiles instead of dataset_root",
            hint="Move the path to dataset_profiles.default.dataset_root.",
        )
    if dataset_root_raw is not None and raw.get("dataset_profiles") is not None:
        raise ConfigurationError("Use dataset_root or dataset_profiles, not both")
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

    profiles = _dataset_profiles(raw.get("dataset_profiles"), default_root=paths.dataset_root)
    default_dataset_root = next(
        profile.dataset_root for profile in profiles if profile.id == "default"
    )
    paths = RuntimePaths(
        config_dir=paths.config_dir,
        data_dir=paths.data_dir,
        cache_dir=paths.cache_dir,
        log_dir=paths.log_dir,
        dataset_root=default_dataset_root,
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
        native_control_bind_host=_validate_native_control_bind_host(
            native_control.get("bind_host", "0.0.0.0")
        ),
        native_control_bind_port=_validate_port(native_control.get("bind_port", 0)),
        native_control_advertised_host=_validate_native_control_advertised_host(
            native_control.get("advertised_host")
        ),
        dataset_profiles=profiles,
    )


def config_payload(config: RuntimeConfig) -> dict[str, object]:
    """Return the versioned, PC-local persistent configuration without credentials."""
    return {
        "config_version": CONFIG_VERSION,
        "dashboard": {
            "host": config.dashboard_host,
            "port": config.dashboard_port,
        },
        "native_control": {
            "bind_host": config.native_control_bind_host,
            "bind_port": config.native_control_bind_port,
            "advertised_host": config.native_control_advertised_host,
        },
        "udp": {
            "bind_host": config.udp_bind_host,
            "bind_port": config.udp_bind_port,
            "packet_timeout_s": config.udp_packet_timeout_s,
        },
        "teleop": {"control_rate_hz": config.teleop_control_rate_hz},
        "log_level": config.log_level,
        "dataset_profiles": {
            profile_id: {"dataset_root": str(config.dataset_root_for(profile_id))}
            for profile_id in config.dataset_profile_ids
        },
    }


def dashboard_settings(config: RuntimeConfig) -> dict[str, object]:
    """Return PC-local admin settings; credentials are represented only by presence."""
    return {
        "config_version": CONFIG_VERSION,
        "native_control_advertised_host": config.native_control_advertised_host,
        "dataset_profiles": {
            profile_id: {"dataset_root": str(config.dataset_root_for(profile_id))}
            for profile_id in config.dataset_profile_ids
        },
        "huggingface": {
            "credential_configured": bool(os.environ.get("HF_TOKEN")),
            "source": "HF_TOKEN environment" if os.environ.get("HF_TOKEN") else None,
        },
    }


def apply_dashboard_settings(config: RuntimeConfig, payload: object) -> RuntimeConfig:
    """Validate the small restart-required settings surface exposed on localhost."""
    if not isinstance(payload, dict) or set(payload) != {
        "native_control_advertised_host",
        "default_dataset_root",
    }:
        raise ConfigurationError(
            "Dashboard settings require native_control_advertised_host and default_dataset_root"
        )
    advertised_host = _validate_native_control_advertised_host(
        payload["native_control_advertised_host"]
    )
    default_root = payload["default_dataset_root"]
    if not isinstance(default_root, str) or not default_root.strip():
        raise ConfigurationError("default_dataset_root must be a non-empty PC path")
    default_root_path = Path(default_root).expanduser()
    existing_profiles = config.dataset_profiles or (
        DatasetProfile(id="default", dataset_root=config.paths.dataset_root),
    )
    profiles = tuple(
        DatasetProfile(
            id=profile.id,
            dataset_root=(default_root_path if profile.id == "default" else profile.dataset_root),
        )
        for profile in existing_profiles
    )
    paths = RuntimePaths(
        config_dir=config.paths.config_dir,
        data_dir=config.paths.data_dir,
        cache_dir=config.paths.cache_dir,
        log_dir=config.paths.log_dir,
        dataset_root=default_root_path,
    )
    return RuntimeConfig(
        paths=paths,
        dashboard_host=config.dashboard_host,
        dashboard_port=config.dashboard_port,
        log_level=config.log_level,
        udp_bind_host=config.udp_bind_host,
        udp_bind_port=config.udp_bind_port,
        udp_packet_timeout_s=config.udp_packet_timeout_s,
        teleop_control_rate_hz=config.teleop_control_rate_hz,
        native_control_bind_host=config.native_control_bind_host,
        native_control_bind_port=config.native_control_bind_port,
        native_control_advertised_host=advertised_host,
        dataset_profiles=profiles,
    )


def save_config(config: RuntimeConfig, path: Path | None = None) -> Path:
    """Atomically persist a validated v1 config; normal config loading remains read-only."""
    destination = config.paths.config_dir / "config.json" if path is None else Path(path).expanduser()
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".tmp")
    try:
        with temporary.open("w", encoding="utf-8") as file:
            json.dump(config_payload(config), file, indent=2, sort_keys=True)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        temporary.chmod(0o600)
        temporary.replace(destination)
    except OSError as error:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise ConfigurationError(f"Could not save configuration: {destination}") from error
    return destination
