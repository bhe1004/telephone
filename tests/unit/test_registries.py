from __future__ import annotations

from pathlib import Path

import pytest

import telephone
from telephone.envs import build_environment_registry
from telephone.errors import RegistryError
from telephone.robots import build_robot_registry

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]


def test_builtin_catalog_is_stable_and_pair_filtered() -> None:
    assert "LiftCube-v0" in telephone.list_environments()
    assert telephone.list_robots() == ("Franka-v0", "OpenArm-v0", "SO101-v0", "UR5e-v0")
    assert telephone.list_robots(environment="LiftCube-v0") == (
        "Franka-v0",
        "OpenArm-v0",
        "SO101-v0",
        "UR5e-v0",
    )
    observations = telephone.list_observations(environment="LiftCube-v0", robot="Franka-v0")
    assert [item["id"] for item in observations] == ["state", "front", "side", "top"]
    assert observations[0]["required"] is True


def test_registry_builders_return_fresh_instances() -> None:
    assert build_environment_registry() is not build_environment_registry()
    assert build_robot_registry() is not build_robot_registry()
    with pytest.raises(RegistryError, match="Unknown environment"):
        build_environment_registry().get("Missing-v0")
    with pytest.raises(RegistryError, match="Unknown robot"):
        build_robot_registry().get("Missing-v0")


def test_base_environment_layer_has_no_concrete_task_dependency() -> None:
    base_root = REPOSITORY_ROOT / "src" / "telephone" / "envs" / "base"
    for source in base_root.glob("*.py"):
        assert "telephone.envs.task" not in source.read_text(encoding="utf-8"), source
