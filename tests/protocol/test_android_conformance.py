from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.phase7.run_android_conformance import CONTRACT_ROOT, run_conformance


def _android_result() -> dict:
    manifest = json.loads(
        (CONTRACT_ROOT / "android_conformance_manifest.json").read_text(encoding="utf-8")
    )
    vectors = json.loads(
        (CONTRACT_ROOT / manifest["udp_hmac_vectors"]).read_text(encoding="utf-8")
    )
    return {
        "type": "android_conformance_result",
        "bundle_version": 1,
        "protocol_version": 1,
        "implementation": "telephone-android-test",
        "implementation_version": "0.0.0-test",
        "fixture_results": [
            {
                "fixture": item["fixture"],
                "accepted": item["expected"] == "ACCEPT",
            }
            for item in manifest["fixture_cases"]
        ],
        "udp_hmac_results": [
            {"id": item["id"], "auth_tag": item["expected_auth_tag"]}
            for item in vectors["vectors"]
        ],
        "soak_result": {
            "duration_s": 600.0,
            "target_rate_hz": 50,
            "packets_attempted": 30000,
            "max_outbound_queue_depth": 1,
            "stale_packets_sent": 0,
        },
        "burst_result": {
            "target_rate_hz": 100,
            "packets_attempted": 100,
            "max_outbound_queue_depth": 1,
            "stale_packets_sent": 0,
            "latest_pose_delivered": True,
        },
    }


def _write_result(tmp_path: Path, result: dict) -> Path:
    path = tmp_path / "android-conformance-result.json"
    path.write_text(json.dumps(result), encoding="utf-8")
    return path


def test_reference_android_conformance_bundle_is_self_consistent() -> None:
    summary = run_conformance()

    assert summary.status == "PASS"
    assert summary.fixture_cases == 55
    assert summary.hmac_vectors == 4
    assert summary.android_result == "NOT_PROVIDED"


def test_complete_android_result_passes_the_release_gate(tmp_path: Path) -> None:
    summary = run_conformance(result_path=_write_result(tmp_path, _android_result()))

    assert summary.android_result == "PASSED"


def test_android_result_requires_every_fixture_exactly_once(tmp_path: Path) -> None:
    result = _android_result()
    result["fixture_results"].pop()

    with pytest.raises(AssertionError, match="coverage mismatch"):
        run_conformance(result_path=_write_result(tmp_path, result))


def test_android_result_rejects_wrong_hmac(tmp_path: Path) -> None:
    result = _android_result()
    result["udp_hmac_results"][0]["auth_tag"] = "0" * 64

    with pytest.raises(AssertionError, match="HMAC result is wrong"):
        run_conformance(result_path=_write_result(tmp_path, result))


def test_android_result_rejects_a_growing_outbound_queue(tmp_path: Path) -> None:
    result = _android_result()
    result["soak_result"]["max_outbound_queue_depth"] = 2

    with pytest.raises(AssertionError, match="does not match its schema"):
        run_conformance(result_path=_write_result(tmp_path, result))
