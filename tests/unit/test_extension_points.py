"""Controller choice, operator motion settings, robot runtime split and plugins."""

from __future__ import annotations

import json
from argparse import Namespace
from dataclasses import replace
from importlib.metadata import EntryPoint
from pathlib import Path

import numpy as np
import pytest

from telephone.cli.main import _with_teleop_overrides, build_parser
from telephone.config import (
    TELEOP_MOTION_FIELDS,
    RuntimeConfig,
    RuntimePaths,
    apply_dashboard_settings,
    config_payload,
    dashboard_settings,
    load_config,
    save_config,
)
from telephone.control.cartesian_controller import CartesianController
from telephone.control.cartesian_impedance import CartesianImpedanceController
from telephone.control.selection import CONTROLLER_IDS, DEFAULT_CONTROLLER
from telephone.environment import make
from telephone.envs import build_environment_registry
from telephone.envs.base.registry import EnvironmentRegistration
from telephone.errors import ConfigurationError, RegistryError
from telephone.plugins import load_plugins
from telephone.robots import MujocoRobotRuntime, RobotRuntime, build_robot_registry
from telephone.robots.base import RobotDescription
from telephone.robots.registry import RobotRegistration, RobotRegistry
from telephone.teleop.action_adapter import PhoneActionConfig


def _config(tmp_path: Path) -> RuntimeConfig:
    return RuntimeConfig(
        paths=RuntimePaths(
            config_dir=tmp_path / "config",
            data_dir=tmp_path / "data",
            cache_dir=tmp_path / "cache",
            log_dir=tmp_path / "logs",
            dataset_root=tmp_path / "datasets",
        )
    )


# --- S1: robot runtime split -------------------------------------------------


def test_franka_is_a_mujoco_runtime_and_the_generic_base_has_no_simulator_handles() -> None:
    robot_registry = build_robot_registry()
    assert issubclass(MujocoRobotRuntime, RobotRuntime)
    for simulator_only in ("model", "data", "apply_arm_torque", "contact_geometry"):
        assert simulator_only not in RobotRuntime.__abstractmethods__
        assert simulator_only in MujocoRobotRuntime.__abstractmethods__
    env = make(environment="LiftCube-v0", robot="Franka-v0", observations=["state"])
    try:
        assert isinstance(env.robot, MujocoRobotRuntime)
    finally:
        env.close()
    assert "Franka-v0" in robot_registry.ids()


def test_lift_cube_rejects_a_robot_without_a_simulator_backend() -> None:
    from telephone.envs.task.lift_cube.environment import LiftCubeEnvironment

    class HardwareOnlyRobot(RobotRuntime):
        description = RobotDescription(
            id="Hardware-v0",
            version=0,
            display_name="Hardware",
            capabilities=frozenset(),
            arm_joint_names=(),
            finger_joint_names=(),
            end_effector_body="tool",
            base_frame="base",
        )

        def __init__(self, **_kwargs) -> None:
            pass

        reset = arm_position = arm_velocity = ee_position = lambda self: None  # noqa: E731
        ee_rotation = ee_quaternion_xyzw = gripper_state = lambda self: None  # noqa: E731
        apply_gripper_target = lambda self, target: None  # noqa: E731
        arm_joint_limits = property(lambda self: (np.zeros(0), np.zeros(0)))

    registry = RobotRegistry()
    registry.register(RobotRegistration(HardwareOnlyRobot.description, HardwareOnlyRobot))
    with pytest.raises(TypeError, match="MuJoCo-backed"):
        LiftCubeEnvironment(robot_id="Hardware-v0", robot_registry=registry)


# --- S3: controller selection ------------------------------------------------


def test_default_controller_is_ik_pd_and_is_recorded_in_metadata() -> None:
    env = make(environment="LiftCube-v0", robot="Franka-v0", observations=["state"])
    try:
        env.reset(seed=0)
        assert isinstance(env.controller, CartesianController)
        metadata = env.get_episode_metadata()
        assert metadata["controller"]["id"] == DEFAULT_CONTROLLER == "ik_pd"
        assert metadata["controller"]["config"]["joint_velocity_feedforward"] == pytest.approx(0.8)
        json.dumps(metadata)
    finally:
        env.close()


def test_impedance_controller_drives_lift_cube_and_reports_the_same_keys() -> None:
    env = make(
        environment="LiftCube-v0",
        robot="Franka-v0",
        observations=["state"],
        controller="cartesian_impedance",
    )
    try:
        env.reset(seed=0)
        assert isinstance(env.controller, CartesianImpedanceController)
        start = env.robot.ee_position().copy()
        action = env.zero_action()
        action[0] = 0.02
        info = {}
        for _ in range(10):
            _, _, _, _, info = env.step(action)
        assert env.robot.ee_position()[0] - start[0] > 0.02
        assert info["controller_warning"] in {"none", "joint_limit", "near_singularity"}
        assert "controller_min_singular_value" in info
        assert env.get_episode_metadata()["controller"]["id"] == "cartesian_impedance"
    finally:
        env.close()


def test_unknown_controller_is_rejected_before_the_scene_loads() -> None:
    with pytest.raises(RegistryError, match="does not support controller"):
        make(environment="LiftCube-v0", robot="Franka-v0", controller="teleport")


def test_environment_without_a_controller_choice_accepts_only_the_default(monkeypatch) -> None:
    created: list[dict] = []

    def factory(**kwargs):
        created.append(kwargs)
        return object()

    def registry_with_fixed_controller_env():
        registry = build_environment_registry()
        lift = registry.get("LiftCube-v0")
        registry.register(
            EnvironmentRegistration(
                id="Fixed-v0",
                version=0,
                display_name="Fixed",
                factory=factory,
                compatible_robot_ids=frozenset({"Franka-v0"}),
                required_robot_capabilities=frozenset(),
                observations=lift.observations,
            )
        )
        return registry

    monkeypatch.setattr(
        "telephone.environment.build_environment_registry", registry_with_fixed_controller_env
    )
    make(environment="Fixed-v0", robot="Franka-v0", controller=DEFAULT_CONTROLLER)
    assert "controller" not in created[-1]
    with pytest.raises(RegistryError, match="does not offer a controller choice"):
        make(environment="Fixed-v0", robot="Franka-v0", controller="cartesian_impedance")


# --- S4: operator settings ---------------------------------------------------


def test_teleop_controller_and_motion_round_trip_through_the_config_file(tmp_path: Path) -> None:
    source = tmp_path / "config.json"
    source.write_text(
        json.dumps(
            {
                "config_version": 1,
                "teleop": {
                    "controller": "cartesian_impedance",
                    "motion": {"translation_scale": 0.5, "filter_enabled": False},
                },
            }
        )
    )
    config = load_config(source, environment={"HOME": str(tmp_path)})

    assert config.teleop_controller == "cartesian_impedance"
    assert dict(config.teleop_motion) == {"filter_enabled": False, "translation_scale": 0.5}
    action = PhoneActionConfig().with_overrides(config.teleop_motion)
    assert action.translation_scale == 0.5
    assert action.filter_enabled is False
    destination = save_config(config, tmp_path / "saved.json")
    assert config_payload(load_config(destination)) == config_payload(config)


@pytest.mark.parametrize(
    "motion, message",
    [
        ({"warp_factor": 2.0}, "Unknown teleop.motion fields"),
        ({"translation_scale": "fast"}, "must be a number"),
        ({"filter_enabled": 1}, "must be true or false"),
        ({"max_linear_speed_m_s": -1.0}, "Invalid teleop.motion"),
    ],
)
def test_invalid_motion_settings_are_rejected(tmp_path: Path, motion, message) -> None:
    source = tmp_path / "config.json"
    source.write_text(json.dumps({"config_version": 1, "teleop": {"motion": motion}}))
    with pytest.raises(ConfigurationError, match=message):
        load_config(source, environment={"HOME": str(tmp_path)})


def test_unknown_controller_in_config_is_rejected(tmp_path: Path) -> None:
    source = tmp_path / "config.json"
    source.write_text(json.dumps({"config_version": 1, "teleop": {"controller": "teleport"}}))
    with pytest.raises(ConfigurationError, match="Unknown arm controller"):
        load_config(source, environment={"HOME": str(tmp_path)})


def test_motion_settings_name_real_phone_action_fields_with_matching_types() -> None:
    defaults = PhoneActionConfig()
    for name, kind in TELEOP_MOTION_FIELDS.items():
        assert isinstance(getattr(defaults, name), kind), name


def test_dashboard_exposes_and_saves_teleop_settings(tmp_path: Path) -> None:
    config = _config(tmp_path)
    public = dashboard_settings(config)
    assert public["teleop_controller"] == "ik_pd"
    assert public["teleop_motion"] == {}
    assert set(public["teleop_motion_defaults"]) == set(TELEOP_MOTION_FIELDS)

    updated = apply_dashboard_settings(
        config,
        {
            "native_control_advertised_host": None,
            "default_dataset_root": str(tmp_path / "datasets"),
            "teleop_controller": "cartesian_impedance",
            "teleop_motion": {"max_linear_speed_m_s": 0.3},
        },
    )
    assert updated.teleop_controller == "cartesian_impedance"
    assert dict(updated.teleop_motion) == {"max_linear_speed_m_s": 0.3}

    unchanged = apply_dashboard_settings(
        updated,
        {"native_control_advertised_host": None, "default_dataset_root": str(tmp_path / "datasets")},
    )
    assert unchanged.teleop_controller == "cartesian_impedance"
    assert dict(unchanged.teleop_motion) == {"max_linear_speed_m_s": 0.3}


def test_cli_overrides_layer_over_saved_settings(tmp_path: Path) -> None:
    args = build_parser().parse_args(
        [
            "webxr",
            "--controller",
            "cartesian_impedance",
            "--motion",
            "translation_scale=0.5",
            "--motion",
            "limit_setpoint_motion=off",
        ]
    )
    assert isinstance(args, Namespace)
    base = _config(tmp_path)
    base = apply_dashboard_settings(
        base,
        {
            "native_control_advertised_host": None,
            "default_dataset_root": str(tmp_path / "datasets"),
            "teleop_motion": {"rotation_scale": 0.8},
        },
    )
    merged = _with_teleop_overrides(base, controller=args.controller, motion=args.motion)

    assert merged.teleop_controller == "cartesian_impedance"
    # --motion is its own layer: it is not mixed into the saved settings...
    assert dict(merged.teleop_motion) == {"rotation_scale": 0.8}
    assert dict(merged.teleop_motion_run) == {
        "limit_setpoint_motion": False,
        "translation_scale": 0.5,
    }
    # ...so saving the dashboard does not write it to the config file...
    assert "translation_scale" not in config_payload(merged)["teleop"]["motion"]
    # ...and it does not make the dashboard ask for a restart.
    assert replace(merged, teleop_controller=base.teleop_controller) == base
    assert set(CONTROLLER_IDS) == {"ik_pd", "cartesian_impedance"}


@pytest.mark.parametrize(
    "motion, message",
    [
        (["translation_scale"], "NAME=VALUE"),
        (["warp=1"], "Unknown --motion setting"),
        (["filter_enabled=maybe"], "true or false"),
        (["translation_scale=fast"], "must be a number"),
    ],
)
def test_cli_motion_errors_are_clear(tmp_path: Path, motion, message) -> None:
    with pytest.raises(ConfigurationError, match=message):
        _with_teleop_overrides(_config(tmp_path), controller=None, motion=motion)


# --- S5: entry-point plugins -------------------------------------------------


def _entry_point(name: str, value: str, group: str) -> EntryPoint:
    return EntryPoint(name=name, value=value, group=group)


def register_example_robot(registry: RobotRegistry) -> None:
    franka = build_robot_registry().get("Franka-v0")
    description = RobotDescription(
        id="Example-v0",
        version=0,
        display_name="Example",
        capabilities=franka.description.capabilities,
        arm_joint_names=franka.description.arm_joint_names,
        finger_joint_names=franka.description.finger_joint_names,
        end_effector_body=franka.description.end_effector_body,
        base_frame=franka.description.base_frame,
    )
    registry.register(RobotRegistration(description, franka.factory))


def register_broken(_registry) -> None:
    raise RuntimeError("plugin bug")


def test_plugins_register_and_broken_ones_are_skipped(monkeypatch) -> None:
    warnings: list[str] = []
    monkeypatch.setattr(
        "telephone.plugins.logger.warning",
        lambda message, *args: warnings.append(message % args),
    )
    group = "telephone.robots"
    entry_points = [
        _entry_point("broken", f"{__name__}:register_broken", group),
        _entry_point("example", f"{__name__}:register_example_robot", group),
        _entry_point("missing", "telephone_no_such_package:register", group),
    ]
    registry = RobotRegistry()

    loaded = load_plugins(group, registry, discover=lambda _group: entry_points)

    assert loaded == ("example",)
    assert registry.ids() == ("Example-v0",)
    assert any("plugin bug" in warning for warning in warnings)
    assert any("'missing'" in warning for warning in warnings)


def test_plugins_can_be_disabled(monkeypatch) -> None:
    monkeypatch.setenv("TELEPHONE_DISABLE_PLUGINS", "1")
    group = "telephone.robots"
    registry = RobotRegistry()
    loaded = load_plugins(
        group,
        registry,
        discover=lambda _group: [_entry_point("example", f"{__name__}:register_example_robot", group)],
    )
    assert loaded == ()
    assert registry.ids() == ()


def test_builtin_registries_consult_the_plugin_groups(monkeypatch) -> None:
    seen: list[str] = []

    def fake_load(group, registry, **_kwargs):
        seen.append(group)
        return ()

    monkeypatch.setattr("telephone.plugins.load_plugins", fake_load)
    build_robot_registry()
    build_environment_registry()
    assert seen == ["telephone.robots", "telephone.environments"]
