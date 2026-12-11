"""Validate Telephone protocol v1 JSON schemas and semantic fixtures."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from telephone.protocol.udp import verify_auth_tag

ROOT = Path(__file__).resolve().parents[2]
CONTRACT_ROOT = ROOT / "contracts" / "v1"
SCHEMA_ROOT = CONTRACT_ROOT / "schemas"
FIXTURE_ROOT = CONTRACT_ROOT / "fixtures"
CONFORMANCE_MANIFEST = CONTRACT_ROOT / "android_conformance_manifest.json"
UDP_CONTRACT_CREDENTIAL = "phase4-contract-credential-0123456789abcdef"


def _load_manifest_cases() -> tuple[tuple[str, str, bool], ...]:
    manifest = json.loads(CONFORMANCE_MANIFEST.read_text(encoding="utf-8"))
    cases = []
    for item in manifest["fixture_cases"]:
        expected = item["expected"]
        if expected not in {"ACCEPT", "REJECT"}:
            raise ValueError(f"Unsupported conformance outcome: {expected!r}")
        cases.append((item["schema"], item["fixture"], expected == "ACCEPT"))
    return tuple(cases)


CASES = _load_manifest_cases()


def load_json(path: Path) -> Any:
    with path.open(encoding="utf-8") as file:
        return json.load(file)


def assert_finite(value: Any, path: str = "$") -> None:
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return
    if isinstance(value, (int, float)):
        if not math.isfinite(value):
            raise AssertionError(f"{path} is not finite")
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            assert_finite(item, f"{path}[{index}]")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            assert_finite(item, f"{path}.{key}")


def assert_unit_quaternion(quaternion: list[float], path: str) -> None:
    norm = math.sqrt(sum(component * component for component in quaternion))
    if not 0.999 <= norm <= 1.001:
        raise AssertionError(f"{path} norm must be approximately one, got {norm}")


def _data_contract() -> dict[str, Any]:
    return load_json(CONTRACT_ROOT / "data_contract.json")


def _robot_entries() -> dict[str, dict[str, Any]]:
    return {robot["id"]: robot for robot in _data_contract()["robots"]}


def _state_block_size(joints: int) -> int:
    return 2 * joints + 8


def validate_data_contract() -> None:
    contract = _data_contract()
    if contract["contract_version"] != 1:
        raise AssertionError("data contract version must be 1")

    action = contract["action"]
    state = contract["state"]
    block = action["arm_block"]
    if action["dtype"] != "float32" or block["shape"] != [7]:
        raise AssertionError("action arm block must be float32 shape [7]")
    if state["dtype"] != "float32":
        raise AssertionError("state must be float32")

    cursor = 0
    for field in block["fields"]:
        start, stop = field["slice"]
        if start != cursor or stop <= start:
            raise AssertionError(f"action fields are not contiguous at {field['name']}")
        cursor = stop
    if cursor != block["shape"][0]:
        raise AssertionError("action fields do not fill the arm block")

    fixed_state = sum(
        field["length"] for field in state["arm_block_fields"] if field["length"] != "n"
    )
    joint_fields = sum(1 for field in state["arm_block_fields"] if field["length"] == "n")
    if (joint_fields, fixed_state) != (2, 8):
        raise AssertionError("state arm block must be 2n + 8 values")

    seen = set()
    for robot in contract["robots"]:
        if robot["id"] in seen:
            raise AssertionError(f"robot {robot['id']} is listed twice")
        seen.add(robot["id"])
        arms = robot["arms"]
        if not arms or len(set(arms)) != len(arms):
            raise AssertionError(f"robot {robot['id']} needs distinct arm names")
        if robot["action_shape"] != [7 * len(arms)]:
            raise AssertionError(f"robot {robot['id']} action shape must be 7 per arm")
        if robot["state_shape"] != [_state_block_size(robot["joints_per_arm"]) * len(arms)]:
            raise AssertionError(f"robot {robot['id']} state shape must be 2n + 8 per arm")

    automatic = contract["automatic_dataset_fields"]
    if automatic["timestamp"]["dtype"] != "float32":
        raise AssertionError("LeRobot standard timestamp must be float32")
    control_timestamp = automatic["telephone.control_timestamp_ns"]
    if control_timestamp["dtype"] != "int64" or control_timestamp["shape"] != [1]:
        raise AssertionError("control timestamp must be int64 shape [1]")
    segment_index = automatic["telephone.segment_index"]
    if segment_index["dtype"] != "int64" or segment_index["shape"] != [1]:
        raise AssertionError("segment index must be int64 shape [1]")
    success = automatic["telephone.success"]
    if success["dtype"] != "bool" or success["shape"] != [1]:
        raise AssertionError("success must be bool shape [1]")


def validate_data_sample(instance: dict[str, Any]) -> None:
    assert_finite(instance)
    robot = _robot_entries().get(instance["robot"])
    if robot is None:
        raise AssertionError(f"unknown robot {instance['robot']!r}")
    action = instance["action"]
    state = instance["observation"]["observation.state"]
    if [len(action)] != robot["action_shape"]:
        raise AssertionError(f"action must have shape {robot['action_shape']}")
    if [len(state)] != robot["state_shape"]:
        raise AssertionError(f"state must have shape {robot['state_shape']}")
    joints = robot["joints_per_arm"]
    block = _state_block_size(joints)
    for index, arm in enumerate(robot["arms"]):
        gripper_target = action[7 * index + 6]
        if not 0.0 <= gripper_target <= 1.0:
            raise AssertionError(f"{arm} gripper target must be in [0, 1]")
        base = index * block
        quaternion = base + 2 * joints + 3
        assert_unit_quaternion(
            state[quaternion : quaternion + 4],
            f"$.observation.observation.state[{quaternion}:{quaternion + 4}]",
        )
        if not 0.0 <= state[base + block - 1] <= 1.0:
            raise AssertionError(f"{arm} state gripper value must be in [0, 1]")


def validate_runtime_catalog(instance: dict[str, Any]) -> None:
    environments = {item["id"] for item in instance["environments"]}
    robots = {item["id"] for item in instance["robots"]}
    pairs = {(item["environment"], item["robot"]) for item in instance["compatible_pairs"]}
    if not pairs <= {(environment, robot) for environment in environments for robot in robots}:
        raise AssertionError("compatible pair references an unknown environment or robot")

    contract_robots = _robot_entries()
    catalog_pairs = set()
    for item in instance["observations_by_pair"]:
        pair = (item["environment"], item["robot"])
        catalog_pairs.add(pair)
        options = {option["id"]: option for option in item["options"]}
        state = options.get("state")
        if state is None or not state["required"] or not state["default"]:
            raise AssertionError("every supported pair must expose required/default state")
        robot = contract_robots.get(item["robot"])
        if robot is None:
            raise AssertionError(f"robot {item['robot']} is missing from the data contract")
        if state["dataset_key"] != "observation.state" or state["shape"] != robot["state_shape"]:
            raise AssertionError("state catalog entry does not match data contract")
    if catalog_pairs != pairs:
        raise AssertionError("observation catalogs and compatible pairs must match exactly")


def validate_native_catalog_response(instance: dict[str, Any]) -> None:
    validate_runtime_catalog(instance["catalog"])


def validate_start_session(instance: dict[str, Any]) -> None:
    if (
        "observations" in instance
        and "state" not in instance["observations"]
    ):
        raise AssertionError("every mode must select required state observation")


def validate_teleop_snapshot(instance: dict[str, Any]) -> None:
    assert_finite(instance)
    assert_unit_quaternion(instance["orientation_xyzw"], "$.orientation_xyzw")


def validate_udp_wire(instance: dict[str, Any]) -> None:
    assert_finite(instance)
    if instance["type"] == "udp_control":
        assert_unit_quaternion(instance["orientation_xyzw"], "$.orientation_xyzw")
    verify_auth_tag(instance, UDP_CONTRACT_CREDENTIAL)


def validate_native_pairing_qr(instance: dict[str, Any]) -> None:
    endpoint = urlsplit(instance["endpoint"])
    if endpoint.scheme != "wss" or endpoint.path != "/v1/control":
        raise AssertionError("native pairing endpoint must be the pinned WSS control path")
    if endpoint.hostname in {None, "0.0.0.0", "::", "localhost"}:
        raise AssertionError("native pairing endpoint must advertise a routable LAN host")
    try:
        port = endpoint.port
    except ValueError as error:
        raise AssertionError("native pairing endpoint port is invalid") from error
    if port is None or not 1 <= port <= 65535:
        raise AssertionError("native pairing endpoint must include a valid port")


def validate_native_session_started(instance: dict[str, Any]) -> None:
    transport = instance["transport"]
    if transport["host"] in {"0.0.0.0", "::", "localhost"}:
        raise AssertionError("native UDP transport must advertise a routable LAN host")


def validate_native_app_status(instance: dict[str, Any]) -> None:
    finalization = instance["finalization"]
    if finalization["state"] == "FAILED" and finalization["error"] is None:
        raise AssertionError("failed finalization must include an actionable error")
    if instance["session_state"] == "IDLE" and instance["session_id"] is not None:
        raise AssertionError("idle native app status cannot retain a session ID")
    if instance["session_state"] == "IDLE" and instance["teleop"] is not None:
        raise AssertionError("idle native app status cannot retain teleop state")
    if instance["session_state"] != "IDLE" and instance["teleop"] is None:
        raise AssertionError("active native app status must expose authoritative teleop state")


SEMANTIC_VALIDATORS = {
    "data_sample.schema.json": validate_data_sample,
    "runtime_catalog.schema.json": validate_runtime_catalog,
    "start_session.schema.json": validate_start_session,
    "teleop_snapshot.schema.json": validate_teleop_snapshot,
    "udp_control.schema.json": validate_udp_wire,
    "udp_haptic.schema.json": validate_udp_wire,
    "native_pairing_qr.schema.json": validate_native_pairing_qr,
    "native_catalog_response.schema.json": validate_native_catalog_response,
    "native_session_started.schema.json": validate_native_session_started,
    "native_app_status.schema.json": validate_native_app_status,
}


def main() -> None:
    validate_data_contract()
    passed = 0
    schemas = {
        path.name: load_json(path)
        for path in SCHEMA_ROOT.glob("*.schema.json")
    }
    registry = Registry().with_resources(
        (
            schema["$id"],
            Resource.from_contents(schema),
        )
        for schema in schemas.values()
    )

    fixture_names = [fixture_name for _, fixture_name, _ in CASES]
    if len(fixture_names) != len(set(fixture_names)):
        raise AssertionError("Android conformance manifest contains duplicate fixtures.")
    actual_fixture_names = {path.name for path in FIXTURE_ROOT.glob("*.json")}
    declared_fixture_names = set(fixture_names)
    if actual_fixture_names != declared_fixture_names:
        missing = sorted(actual_fixture_names - declared_fixture_names)
        unknown = sorted(declared_fixture_names - actual_fixture_names)
        raise AssertionError(
            f"Android conformance fixture manifest mismatch; undeclared={missing}, missing={unknown}."
        )

    for schema_name, fixture_name, expected_valid in CASES:
        if schema_name not in schemas:
            raise AssertionError(f"Conformance manifest references unknown schema: {schema_name}")
        schema = schemas[schema_name]
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema, registry=registry)
        instance = load_json(FIXTURE_ROOT / fixture_name)
        errors = sorted(validator.iter_errors(instance), key=lambda error: list(error.path))

        if not errors and expected_valid:
            semantic_validator = SEMANTIC_VALIDATORS.get(schema_name)
            if semantic_validator is not None:
                semantic_validator(instance)
        elif not errors and not expected_valid:
            raise AssertionError(f"invalid fixture unexpectedly passed: {fixture_name}")
        elif errors and expected_valid:
            messages = "\n".join(f"  - {error.message}" for error in errors)
            raise AssertionError(f"valid fixture failed: {fixture_name}\n{messages}")

        result = "accepted" if expected_valid else "rejected"
        print(f"PASS {fixture_name}: {result}")
        passed += 1

    print(f"Validated {passed} protocol fixtures and the v1 data contract.")


if __name__ == "__main__":
    main()
