from __future__ import annotations

import subprocess
import sys

import numpy as np
import pytest

from telephone.envs.base.observation import select_observations
from telephone.envs.base.specs import ActionSpec, ObservationOption
from telephone.envs.base.validation import validate_action, validate_render_mode
from telephone.errors import ActionValidationError, ConfigurationError, ObservationError


def test_core_import_does_not_load_simulation_or_learning_runtime() -> None:
    code = (
        "import sys; import telephone; "
        "print(','.join(name for name in ('mujoco','pinocchio','lerobot') if name in sys.modules))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        check=True,
        capture_output=True,
        text=True,
    )

    assert result.stdout.strip() == ""


def test_action_validation_preserves_direction_and_clips_norms() -> None:
    result = validate_action(
        np.array([0.06, 0.08, 0.0, 0.0, 0.0, 0.5, 2.0]),
        ActionSpec(),
    )

    np.testing.assert_allclose(result.translation_error, [0.03, 0.04, 0.0])
    np.testing.assert_allclose(result.rotation_error, [0.0, 0.0, 0.25])
    assert result.gripper_target == 1.0
    assert result.value.shape == (7,)
    assert result.value.dtype == np.float32
    assert not result.value.flags.writeable
    assert result.info["action_clipped"] is True


@pytest.mark.parametrize(
    "action, message",
    [
        ([0.0] * 6, "shape"),
        ([0.0] * 6 + [np.nan], "NaN"),
        ([0.0] * 6 + [np.inf], "infinite"),
        ({"dx": 1}, "numeric array"),
    ],
)
def test_action_validation_rejects_malformed_values(action, message: str) -> None:
    with pytest.raises(ActionValidationError, match=message):
        validate_action(action, ActionSpec())


def test_observation_selection_adds_required_and_uses_defaults() -> None:
    state = ObservationOption(
        id="state",
        dataset_key="observation.state",
        shape=(22,),
        dtype=np.dtype(np.float32),
        description="state",
        required=True,
        default=True,
    )
    front = ObservationOption(
        id="front",
        dataset_key="observation.images.front",
        shape=(256, 256, 3),
        dtype=np.dtype(np.uint8),
        description="front",
        default=True,
    )
    catalog = (state, front)

    assert select_observations(catalog, None) == catalog
    assert select_observations(catalog, []) == (state,)
    with pytest.raises(ObservationError, match="sequence"):
        select_observations(catalog, "state")
    with pytest.raises(ObservationError, match="Unsupported"):
        select_observations(catalog, ["wrist"])


def test_render_mode_is_an_explicit_closed_set() -> None:
    assert validate_render_mode(None) is None
    assert validate_render_mode("human") == "human"
    assert validate_render_mode("rgb_array") == "rgb_array"
    with pytest.raises(ConfigurationError, match="Unsupported render_mode"):
        validate_render_mode("ansi")


def test_pinocchio_boundary_rejects_ros_native_overlay(monkeypatch) -> None:
    from telephone.control import kinematics

    monkeypatch.setattr(kinematics, "_PINOCCHIO_MODULE", None)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/opt/ros/humble/lib")

    with pytest.raises(ConfigurationError, match="in-process Pinocchio loading is unsafe"):
        kinematics.load_pinocchio()
