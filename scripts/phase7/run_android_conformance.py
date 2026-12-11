"""Validate the frozen Android contract bundle and an app-produced result."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

ROOT = Path(__file__).resolve().parents[2]
CONTRACT_ROOT = ROOT / "contracts" / "v1"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.phase0.validate_contracts import SEMANTIC_VALIDATORS  # noqa: E402
from telephone.protocol.udp import authentication_preimage, sign_payload  # noqa: E402


@dataclass(frozen=True)
class ConformanceSummary:
    status: str
    bundle_version: int
    protocol_version: int
    fixture_cases: int
    hmac_vectors: int
    android_result: str


def _load_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise AssertionError(f"Could not read JSON file {path}: {error}") from error
    if not isinstance(payload, dict):
        raise AssertionError(f"JSON file must contain an object: {path}")
    return payload


def _manifest(contract_root: Path) -> dict[str, Any]:
    manifest = _load_json(contract_root / "android_conformance_manifest.json")
    if manifest.get("bundle_version") != 1:
        raise AssertionError("Android conformance bundle_version must be 1.")
    if manifest.get("protocol_version") != 1 or manifest.get("session_config_version") != 1:
        raise AssertionError("Android conformance bundle must target protocol/session config v1.")
    cases = manifest.get("fixture_cases")
    if not isinstance(cases, list) or not cases:
        raise AssertionError("Android conformance manifest has no fixture cases.")
    return manifest


def _validate_reference_fixtures(
    contract_root: Path,
    manifest: dict[str, Any],
) -> int:
    schema_root = contract_root / "schemas"
    fixture_root = contract_root / "fixtures"
    schemas = {path.name: _load_json(path) for path in schema_root.glob("*.schema.json")}
    registry = Registry().with_resources(
        (schema["$id"], Resource.from_contents(schema)) for schema in schemas.values()
    )
    cases = manifest["fixture_cases"]
    declared_fixtures: list[str] = []
    for item in cases:
        if not isinstance(item, dict):
            raise AssertionError("Every fixture case must be an object.")
        schema_name = item.get("schema")
        fixture_name = item.get("fixture")
        expected = item.get("expected")
        if not isinstance(schema_name, str) or schema_name not in schemas:
            raise AssertionError(f"Unknown schema in conformance manifest: {schema_name!r}")
        if not isinstance(fixture_name, str):
            raise AssertionError("Conformance fixture name must be a string.")
        if expected not in {"ACCEPT", "REJECT"}:
            raise AssertionError(f"Invalid fixture expectation for {fixture_name}: {expected!r}")
        declared_fixtures.append(fixture_name)
        fixture = _load_json(fixture_root / fixture_name)
        schema = schemas[schema_name]
        Draft202012Validator.check_schema(schema)
        errors = list(Draft202012Validator(schema, registry=registry).iter_errors(fixture))
        accepted = not errors
        if accepted != (expected == "ACCEPT"):
            detail = "accepted" if accepted else "rejected"
            raise AssertionError(f"Reference fixture {fixture_name} was unexpectedly {detail}.")
        if accepted:
            semantic_validator = SEMANTIC_VALIDATORS.get(schema_name)
            if semantic_validator is not None:
                semantic_validator(fixture)

    if len(declared_fixtures) != len(set(declared_fixtures)):
        raise AssertionError("Conformance manifest contains duplicate fixture names.")
    actual_fixtures = {path.name for path in fixture_root.glob("*.json")}
    if set(declared_fixtures) != actual_fixtures:
        raise AssertionError("Conformance manifest does not enumerate every protocol fixture exactly once.")
    return len(cases)


def _validate_reference_hmac(
    contract_root: Path,
    manifest: dict[str, Any],
) -> tuple[dict[str, str], int]:
    vector_path = manifest.get("udp_hmac_vectors")
    if not isinstance(vector_path, str):
        raise AssertionError("Conformance manifest has no UDP HMAC vector path.")
    vector_bundle = _load_json(contract_root / vector_path)
    if vector_bundle.get("vector_version") != 1:
        raise AssertionError("UDP HMAC vector_version must be 1.")
    if vector_bundle.get("credential_usage") != "TEST_ONLY_DO_NOT_SHIP":
        raise AssertionError("UDP HMAC fixture credential must be marked test-only.")
    credential = vector_bundle.get("credential")
    vectors = vector_bundle.get("vectors")
    if not isinstance(credential, str) or not isinstance(vectors, list) or not vectors:
        raise AssertionError("UDP HMAC vector bundle is malformed.")

    expected_tags: dict[str, str] = {}
    expected_preimages: dict[str, str] = {}
    for vector in vectors:
        if not isinstance(vector, dict):
            raise AssertionError("Every UDP HMAC vector must be an object.")
        vector_id = vector.get("id")
        payload = vector.get("payload")
        expected_tag = vector.get("expected_auth_tag")
        expected_preimage = vector.get("expected_preimage_hex")
        if not isinstance(vector_id, str) or vector_id in expected_tags:
            raise AssertionError(f"Duplicate or malformed UDP HMAC vector ID: {vector_id!r}")
        if not isinstance(payload, dict) or not isinstance(expected_tag, str):
            raise AssertionError(f"UDP HMAC vector is malformed: {vector_id}")
        if not isinstance(expected_preimage, str):
            raise AssertionError(f"UDP HMAC preimage is missing: {vector_id}")
        actual_preimage = authentication_preimage(payload).hex()
        actual_tag = sign_payload(payload, credential)
        if actual_preimage != expected_preimage:
            raise AssertionError(f"Typed preimage drifted for UDP HMAC vector {vector_id}.")
        if actual_tag != expected_tag:
            raise AssertionError(f"Authentication tag drifted for UDP HMAC vector {vector_id}.")
        expected_tags[vector_id] = expected_tag
        expected_preimages[vector_id] = expected_preimage

    if expected_tags.get("control_scientific") != expected_tags.get("control_decimal"):
        raise AssertionError("Equivalent scientific/decimal values must produce the same HMAC tag.")
    if expected_preimages.get("control_scientific") != expected_preimages.get("control_decimal"):
        raise AssertionError("Negative zero must normalize to the same typed HMAC preimage.")
    return expected_tags, len(vectors)


def _unique_results(items: Any, key: str, label: str) -> dict[str, dict[str, Any]]:
    if not isinstance(items, list):
        raise AssertionError(f"Android result {label} must be an array.")
    result: dict[str, dict[str, Any]] = {}
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get(key), str):
            raise AssertionError(f"Android result {label} contains a malformed item.")
        item_key = item[key]
        if item_key in result:
            raise AssertionError(f"Android result {label} contains duplicate {item_key!r}.")
        result[item_key] = item
    return result


def _validate_android_result(
    result_path: Path,
    contract_root: Path,
    manifest: dict[str, Any],
    expected_tags: dict[str, str],
) -> None:
    result = _load_json(result_path)
    result_schema_path = manifest.get("android_result_schema")
    if not isinstance(result_schema_path, str):
        raise AssertionError("Conformance manifest has no Android result schema path.")
    schema = _load_json(contract_root / result_schema_path)
    Draft202012Validator.check_schema(schema)
    errors = sorted(Draft202012Validator(schema).iter_errors(result), key=lambda error: list(error.path))
    if errors:
        detail = "; ".join(error.message for error in errors[:5])
        raise AssertionError(f"Android result does not match its schema: {detail}")

    fixture_results = _unique_results(result["fixture_results"], "fixture", "fixture_results")
    expected_fixtures = {
        item["fixture"]: item["expected"] == "ACCEPT" for item in manifest["fixture_cases"]
    }
    if set(fixture_results) != set(expected_fixtures):
        missing = sorted(set(expected_fixtures) - set(fixture_results))
        extra = sorted(set(fixture_results) - set(expected_fixtures))
        raise AssertionError(f"Android fixture result coverage mismatch; missing={missing}, extra={extra}.")
    for fixture, expected_accepted in expected_fixtures.items():
        if fixture_results[fixture]["accepted"] is not expected_accepted:
            raise AssertionError(f"Android fixture result is wrong for {fixture}.")

    hmac_results = _unique_results(result["udp_hmac_results"], "id", "udp_hmac_results")
    if set(hmac_results) != set(expected_tags):
        missing = sorted(set(expected_tags) - set(hmac_results))
        extra = sorted(set(hmac_results) - set(expected_tags))
        raise AssertionError(f"Android HMAC result coverage mismatch; missing={missing}, extra={extra}.")
    for vector_id, expected_tag in expected_tags.items():
        if hmac_results[vector_id]["auth_tag"] != expected_tag:
            raise AssertionError(f"Android HMAC result is wrong for {vector_id}.")


def run_conformance(
    *,
    result_path: Path | None = None,
    contract_root: Path = CONTRACT_ROOT,
) -> ConformanceSummary:
    manifest = _manifest(contract_root)
    fixture_cases = _validate_reference_fixtures(contract_root, manifest)
    expected_tags, hmac_vectors = _validate_reference_hmac(contract_root, manifest)
    android_result = "NOT_PROVIDED"
    if result_path is not None:
        _validate_android_result(result_path, contract_root, manifest, expected_tags)
        android_result = "PASSED"
    return ConformanceSummary(
        status="PASS",
        bundle_version=manifest["bundle_version"],
        protocol_version=manifest["protocol_version"],
        fixture_cases=fixture_cases,
        hmac_vectors=hmac_vectors,
        android_result=android_result,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate Telephone Android protocol conformance artifacts."
    )
    parser.add_argument(
        "--result",
        type=Path,
        help="Android-generated conformance result JSON. Omit to validate the reference bundle only.",
    )
    parser.add_argument("--json", action="store_true", help="Print a machine-readable summary.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        summary = run_conformance(result_path=args.result)
    except AssertionError as error:
        if args.json:
            print(json.dumps({"status": "FAIL", "error": str(error)}, sort_keys=True))
        else:
            print(f"FAIL: {error}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(asdict(summary), sort_keys=True))
    else:
        print(
            "PASS: "
            f"bundle v{summary.bundle_version}, protocol v{summary.protocol_version}, "
            f"{summary.fixture_cases} fixture cases, {summary.hmac_vectors} HMAC vectors, "
            f"Android result={summary.android_result}."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
