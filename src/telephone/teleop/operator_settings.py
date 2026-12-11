"""Per-robot operator settings: the phone's sensitivity sliders and where they live.

Motion settings resolve in four layers, later ones winning:

1. ``PhoneActionConfig`` defaults,
2. the config file's ``teleop.motion`` (shared by every robot),
3. the robot's profile in ``robot_profiles.json`` (what the phone edits),
4. this run's ``--motion`` flags.

The phone may change only a small, bounded subset of fields, and never one
this run pinned with ``--motion``. Profiles are stored on the PC so the same
robot behaves the same whichever phone drives it.
"""

from __future__ import annotations

import json
import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from types import MappingProxyType
from typing import Any

from telephone.config import validate_teleop_motion
from telephone.errors import ConfigurationError
from telephone.teleop.action_adapter import PhoneActionConfig

PROFILES_VERSION = 1
PROFILES_FILENAME = "robot_profiles.json"
ROBOT_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

#: Fields the phone may set, with the range it may set them in. The upper speed
#: bound is a lab safety ceiling: a faster robot needs a PC-side config change.
PHONE_MOTION_LIMITS: Mapping[str, tuple[float, float]] = MappingProxyType(
    {
        "translation_scale": (0.25, 2.0),
        "rotation_scale": (0.25, 2.0),
        "max_linear_speed_m_s": (0.05, 0.5),
        "position_min_cutoff_hz": (0.3, 3.0),
    }
)


class OperatorSettingsError(ValueError):
    """A phone settings request the PC refused; ``code`` is stable for the phone."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

    def as_payload(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message}


def _validate_robot_id(robot_id: object) -> str:
    if not isinstance(robot_id, str) or not ROBOT_ID_PATTERN.fullmatch(robot_id):
        raise ConfigurationError(f"Invalid robot profile id: {robot_id!r}")
    return robot_id


class RobotProfileStore:
    """Thread-safe ``robot_profiles.json``: one motion override map per robot."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path).expanduser()
        self._lock = RLock()
        self._profiles: dict[str, Mapping[str, float | bool]] = self._load()

    @classmethod
    def in_directory(cls, config_dir: Path) -> RobotProfileStore:
        return cls(Path(config_dir) / PROFILES_FILENAME)

    def _load(self) -> dict[str, Mapping[str, float | bool]]:
        if not self.path.exists():
            return {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as error:
            raise ConfigurationError(
                f"Invalid JSON robot profiles: {self.path}",
                hint=f"Line {error.lineno}, column {error.colno}: {error.msg}",
            ) from error
        except OSError as error:
            raise ConfigurationError(
                f"Could not read robot profiles: {self.path}", hint=str(error)
            ) from error
        if not isinstance(raw, dict) or raw.get("profiles_version") != PROFILES_VERSION:
            raise ConfigurationError(
                f"Unsupported robot profiles file: {self.path}",
                hint=f"Expected an object with profiles_version {PROFILES_VERSION}.",
            )
        unknown = set(raw) - {"profiles_version", "robots"}
        if unknown:
            raise ConfigurationError(f"Unknown robot profiles fields: {sorted(unknown)}")
        return self._validate_profiles(raw.get("robots", {}))

    @staticmethod
    def _validate_profiles(raw: object) -> dict[str, Mapping[str, float | bool]]:
        if not isinstance(raw, dict):
            raise ConfigurationError("robot_profiles must be a JSON object keyed by robot id")
        profiles: dict[str, Mapping[str, float | bool]] = {}
        for robot_id, profile in raw.items():
            _validate_robot_id(robot_id)
            if not isinstance(profile, dict) or set(profile) - {"motion"}:
                raise ConfigurationError(f"robot_profiles.{robot_id} must be {{\"motion\": {{...}}}}")
            motion = validate_teleop_motion(
                profile.get("motion"), field_name=f"robot_profiles.{robot_id}.motion"
            )
            if motion:
                profiles[robot_id] = motion
        return dict(sorted(profiles.items()))

    def motion(self, robot_id: str) -> Mapping[str, float | bool]:
        with self._lock:
            return self._profiles.get(robot_id, MappingProxyType({}))

    def profiles(self) -> dict[str, dict[str, Any]]:
        """JSON-ready copy: ``{robot_id: {"motion": {...}}}``."""
        with self._lock:
            return {robot_id: {"motion": dict(motion)} for robot_id, motion in self._profiles.items()}

    def set_motion(self, robot_id: str, motion: Mapping[str, float | bool]) -> Mapping[str, float | bool]:
        """Validate, persist and return one robot's overrides; empty removes the profile."""
        _validate_robot_id(robot_id)
        validated = validate_teleop_motion(
            dict(motion), field_name=f"robot_profiles.{robot_id}.motion"
        )
        with self._lock:
            updated = dict(self._profiles)
            if validated:
                updated[robot_id] = validated
            else:
                updated.pop(robot_id, None)
            self._write(updated)
            self._profiles = dict(sorted(updated.items()))
            return validated

    def replace_all(self, raw: object) -> dict[str, dict[str, Any]]:
        """Replace every profile at once (the dashboard's save)."""
        validated = self._validate_profiles(raw)
        with self._lock:
            self._write(validated)
            self._profiles = validated
        return self.profiles()

    def _write(self, profiles: Mapping[str, Mapping[str, float | bool]]) -> None:
        robots = {robot_id: {"motion": dict(motion)} for robot_id, motion in sorted(profiles.items())}
        payload = {"profiles_version": PROFILES_VERSION, "robots": robots}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        try:
            with temporary.open("w", encoding="utf-8") as file:
                json.dump(payload, file, indent=2, sort_keys=True)
                file.write("\n")
                file.flush()
                os.fsync(file.fileno())
            temporary.chmod(0o600)
            temporary.replace(self.path)
        except OSError as error:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
            raise ConfigurationError(f"Could not save robot profiles: {self.path}") from error


def resolve_action_config(
    *,
    shared: Mapping[str, float | bool] = MappingProxyType({}),
    profile: Mapping[str, float | bool] = MappingProxyType({}),
    run: Mapping[str, float | bool] = MappingProxyType({}),
    base: PhoneActionConfig | None = None,
) -> PhoneActionConfig:
    """Stack the motion layers over ``base`` (defaults when omitted)."""
    config = PhoneActionConfig() if base is None else base
    return config.with_overrides(shared).with_overrides(profile).with_overrides(run)


@dataclass(frozen=True)
class _Layers:
    shared: Mapping[str, float | bool]
    run: Mapping[str, float | bool]


class OperatorSettings:
    """One session's view of a robot profile: what the phone sees and may change."""

    def __init__(
        self,
        *,
        robot_id: str,
        robot_name: str | None = None,
        store: RobotProfileStore | None = None,
        shared: Mapping[str, float | bool] = MappingProxyType({}),
        run: Mapping[str, float | bool] = MappingProxyType({}),
        base: PhoneActionConfig | None = None,
    ) -> None:
        self.robot_id = _validate_robot_id(robot_id)
        self.robot_name = robot_name or robot_id
        self._store = store
        self._base = PhoneActionConfig() if base is None else base
        self._layers = _Layers(shared=MappingProxyType(dict(shared)), run=MappingProxyType(dict(run)))
        self._lock = RLock()
        # Without a store the profile lives only for this session.
        self._memory_profile: Mapping[str, float | bool] = MappingProxyType({})

    @property
    def persistent(self) -> bool:
        return self._store is not None

    def profile(self) -> Mapping[str, float | bool]:
        with self._lock:
            return self._memory_profile if self._store is None else self._store.motion(self.robot_id)

    @property
    def config(self) -> PhoneActionConfig:
        """The action config this robot runs with now."""
        return resolve_action_config(
            base=self._base, shared=self._layers.shared, profile=self.profile(), run=self._layers.run
        )

    def _defaults(self) -> PhoneActionConfig:
        """What 'reset to this robot's defaults' returns to: everything but the profile."""
        return resolve_action_config(base=self._base, shared=self._layers.shared, run=self._layers.run)

    def pinned_fields(self) -> tuple[str, ...]:
        return tuple(sorted(name for name in PHONE_MOTION_LIMITS if name in self._layers.run))

    def status(self) -> dict[str, Any]:
        config = self.config
        defaults = self._defaults()
        return {
            "robot": self.robot_id,
            "robot_name": self.robot_name,
            "persistent": self.persistent,
            "values": {name: float(getattr(config, name)) for name in PHONE_MOTION_LIMITS},
            "defaults": {name: float(getattr(defaults, name)) for name in PHONE_MOTION_LIMITS},
            "limits": {name: list(bounds) for name, bounds in PHONE_MOTION_LIMITS.items()},
            "pinned": list(self.pinned_fields()),
        }

    def apply_phone(self, values: Mapping[str, object]) -> PhoneActionConfig:
        """Merge the phone's values into this robot's profile and return the new config."""
        if not isinstance(values, Mapping) or not values:
            raise OperatorSettingsError("invalid", "Send at least one setting.")
        pinned = set(self.pinned_fields())
        changes: dict[str, float] = {}
        for name, value in values.items():
            if name not in PHONE_MOTION_LIMITS:
                raise OperatorSettingsError("invalid", f"{name} cannot be set from the phone.")
            if name in pinned:
                raise OperatorSettingsError("pinned", f"{name} is fixed for this run by --motion.")
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise OperatorSettingsError("invalid", f"{name} must be a finite number.")
            low, high = PHONE_MOTION_LIMITS[name]
            if not low <= float(value) <= high:
                raise OperatorSettingsError(
                    "out_of_range", f"{name} must be within [{low:g}, {high:g}]."
                )
            changes[name] = float(value)
        with self._lock:
            profile = dict(self.profile())
            profile.update(changes)
            speed = changes.get("max_linear_speed_m_s")
            if speed is not None and "max_linear_acceleration_m_s2" not in self._layers.run:
                # Keep the time to reach top speed the same: acceleration
                # follows the speed limit by the same ratio.
                reference = resolve_action_config(base=self._base, shared=self._layers.shared)
                profile["max_linear_acceleration_m_s2"] = round(
                    reference.max_linear_acceleration_m_s2 * speed / reference.max_linear_speed_m_s,
                    6,
                )
            self._save_profile(profile)
            return self.config

    def reset(self) -> PhoneActionConfig:
        """Forget this robot's profile so the shared settings apply again."""
        with self._lock:
            self._save_profile({})
            return self.config

    def _save_profile(self, profile: Mapping[str, float | bool]) -> None:
        try:
            validated = validate_teleop_motion(dict(profile), field_name="robot profile")
            resolve_action_config(
                base=self._base, shared=self._layers.shared, profile=validated, run=self._layers.run
            )
        except (ConfigurationError, ValueError) as error:
            message = error.message if isinstance(error, ConfigurationError) else str(error)
            raise OperatorSettingsError("invalid", message) from error
        if self._store is None:
            self._memory_profile = validated
            return
        try:
            self._store.set_motion(self.robot_id, validated)
        except ConfigurationError as error:
            raise OperatorSettingsError("save_failed", error.message) from error


def settings_status_payload(
    settings: OperatorSettings,
    *,
    locked: bool,
    ack_seq: int | None = None,
    error: OperatorSettingsError | None = None,
) -> dict[str, Any]:
    """The ``teleop_settings`` message the phone renders its settings screen from."""
    return {
        "type": "teleop_settings",
        **settings.status(),
        "editable": not locked,
        "lock_reason": "episode_active" if locked else None,
        "ack_seq": ack_seq,
        "error": None if error is None else error.as_payload(),
    }
