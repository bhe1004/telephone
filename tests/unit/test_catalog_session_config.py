from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from scripts.phase0.validate_contracts import validate_runtime_catalog
from telephone.coordinator.catalog import build_runtime_catalog
from telephone.coordinator.session_config import SessionMode, validate_start_session
from telephone.errors import RequestValidationError

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_ROOT = REPOSITORY_ROOT / "contracts" / "v1" / "fixtures"
SCHEMA_ROOT = REPOSITORY_ROOT / "contracts" / "v1" / "schemas"


def _fixture(name: str) -> dict:
    return json.loads((FIXTURE_ROOT / name).read_text(encoding="utf-8"))


def test_runtime_catalog_is_built_from_phase_two_registries_and_matches_schema() -> None:
    catalog = build_runtime_catalog()
    payload = catalog.as_dict()
    schema = json.loads((SCHEMA_ROOT / "runtime_catalog.schema.json").read_text(encoding="utf-8"))

    Draft202012Validator(schema).validate(payload)
    validate_runtime_catalog(payload)
    # Asserted by containment: adding a task must not break the catalog contract.
    assert {"id": "LiftCube-v0", "label": "Lift Cube", "version": 1} in payload["environments"]
    assert {"environment": "LiftCube-v0", "robot": "Franka-v0"} in payload["compatible_pairs"]
    assert payload["environments"]
    assert [item["id"] for item in payload["observations_by_pair"][0]["options"]] == [
        "state",
        "front",
        "side",
        "top",
    ]
    assert payload["dataset_profiles"] == ["default"]
    assert payload["capabilities"]["transports"] == []
    serialized = json.dumps(payload)
    assert "/home/" not in serialized
    assert "controller_gain" not in serialized
    assert "credential" not in serialized


def test_valid_teleop_and_record_requests_become_immutable_config() -> None:
    catalog = build_runtime_catalog()
    teleop = validate_start_session(_fixture("start_session.teleop.valid.json"), catalog)
    record = validate_start_session(_fixture("start_session.record.valid.json"), catalog)

    assert teleop.mode is SessionMode.TELEOP
    assert teleop.observations == ("state", "front")
    assert teleop.dataset_name is None
    assert record.mode is SessionMode.RECORD
    assert record.observations == ("state", "front")
    assert record.episodes == 20
    assert record.dataset_name == "lift_cube_demo"


def test_record_observations_may_be_omitted_to_use_catalog_defaults() -> None:
    request = _fixture("start_session.record.valid.json")
    request.pop("observations")
    schema = json.loads((SCHEMA_ROOT / "start_session.schema.json").read_text(encoding="utf-8"))

    Draft202012Validator(schema).validate(request)
    config = validate_start_session(request, build_runtime_catalog())

    assert config.observations == ("state", "front")


def test_invalid_record_request_returns_all_actionable_field_errors() -> None:
    with pytest.raises(RequestValidationError) as captured:
        validate_start_session(_fixture("start_session.record.invalid.json"), build_runtime_catalog())

    errors = captured.value.field_errors
    by_field = {item["field"]: item for item in errors}
    assert set(by_field) == {"observations", "task", "episodes", "dataset_name"}
    assert by_field["observations"]["code"] == "missing_required"
    assert by_field["episodes"]["code"] == "out_of_range"
    assert by_field["dataset_name"]["code"] == "invalid_format"


def test_teleop_may_select_observations_but_cannot_override_admin_settings() -> None:
    request = _fixture("start_session.teleop.valid.json")
    request.update(
        {
            "observations": ["state"],
            "dataset_root": "/private/datasets",
            "controller_gain": 999,
        }
    )

    with pytest.raises(RequestValidationError) as captured:
        validate_start_session(request, build_runtime_catalog())

    errors = {(item["field"], item["code"]) for item in captured.value.field_errors}
    assert ("dataset_root", "unknown_field") in errors
    assert ("controller_gain", "unknown_field") in errors

    request.pop("dataset_root")
    request.pop("controller_gain")
    assert validate_start_session(request, build_runtime_catalog()).observations == ("state",)

    schema = json.loads((SCHEMA_ROOT / "start_session.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator(schema).validate(request)


def test_haptics_must_be_advertised_before_the_app_can_enable_them() -> None:
    request = _fixture("start_session.teleop.valid.json")
    request["haptics_enabled"] = True

    with pytest.raises(RequestValidationError) as captured:
        validate_start_session(request, build_runtime_catalog())
    by_field = {item["field"]: item for item in captured.value.field_errors}
    assert by_field["haptics_enabled"]["code"] == "unsupported_capability"

    catalog = build_runtime_catalog(haptic_modes=("NONE", "BODY_COLLISION", "GRASP_HOLD"))
    assert validate_start_session(request, catalog).haptics_enabled is True


def test_unknown_ids_and_boolean_versions_are_rejected_with_allowed_values() -> None:
    request = _fixture("start_session.teleop.valid.json")
    request["protocol_version"] = True
    request["session_config_version"] = False
    request["environment"] = "Missing-v0"
    request["robot"] = "Unknown-v0"

    with pytest.raises(RequestValidationError) as captured:
        validate_start_session(request, build_runtime_catalog())

    by_field = {item["field"]: item for item in captured.value.field_errors}
    assert by_field["protocol_version"]["code"] == "unsupported_version"
    assert by_field["session_config_version"]["code"] == "unsupported_version"
    assert "LiftCube-v0" in by_field["environment"]["allowed"]
    assert by_field["robot"]["allowed"] == ["Franka-v0"]
