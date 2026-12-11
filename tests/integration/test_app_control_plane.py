from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from telephone.config import RuntimeConfig, RuntimePaths
from telephone.coordinator import Coordinator, MockAppClient
from telephone.errors import AuthenticationError, SessionBusyError

FIXTURE_ROOT = Path(__file__).resolve().parents[2] / "contracts" / "v1" / "fixtures"
SCHEMA_ROOT = Path(__file__).resolve().parents[2] / "contracts" / "v1" / "schemas"


def _request(name: str) -> dict:
    return json.loads((FIXTURE_ROOT / name).read_text(encoding="utf-8"))


def _validate(schema_name: str, payload: dict) -> None:
    schema = json.loads((SCHEMA_ROOT / schema_name).read_text(encoding="utf-8"))
    Draft202012Validator(schema).validate(payload)


def _coordinator(tmp_path: Path) -> Coordinator:
    return Coordinator(
        RuntimeConfig(
            paths=RuntimePaths(
                config_dir=tmp_path,
                data_dir=tmp_path,
                cache_dir=tmp_path,
                log_dir=tmp_path,
                dataset_root=tmp_path,
            ),
            dashboard_port=0,
            udp_bind_host="127.0.0.1",
            udp_bind_port=0,
        )
    )


def test_mock_app_pair_catalog_start_stop_and_start_again(tmp_path: Path) -> None:
    coordinator = _coordinator(tmp_path)
    coordinator.start()
    client = MockAppClient(coordinator)
    try:
        pairing = client.pair()
        catalog = client.get_catalog()
        assert pairing["type"] == "pairing_accepted"
        assert {"environment": "LiftCube-v0", "robot": "Franka-v0"} in catalog["compatible_pairs"]
        redacted_status = json.dumps(coordinator.status())
        assert pairing["credential"] not in redacted_status
        assert str(tmp_path) not in redacted_status

        first = client.start_session(_request("start_session.teleop.valid.json"))
        _validate("session_result.schema.json", first)
        assert first["type"] == "session_started"
        assert coordinator.status()["session"]["state"] == "RUNNING"
        with pytest.raises(SessionBusyError):
            coordinator.start_app_session(client.credential, _request("start_session.teleop.valid.json"))

        client.stop_session()
        coordinator.stop_app_session(client.credential, session_id=first["session_id"])
        assert coordinator.status()["session"] == {"state": "IDLE", "id": None}
        assert coordinator.status()["pairing"]["state"] == "PAIRED"

        second = client.start_session(_request("start_session.record.valid.json"))
        assert second["mode"] == "record"
        assert second["session_id"] != first["session_id"]
        camera_status = client.configure_cameras(("front",), adjust_on_pc=False)
        assert camera_status["state"] == "COMPLETE"
        client.recording_command("START_EPISODE")
        deadline = time.monotonic() + 3.0
        while True:
            active = coordinator.status()["active_session"]
            recording = active["teleop"].get("recording")
            if recording is not None and recording["state"] == "ARMED":
                break
            if time.monotonic() >= deadline:
                raise AssertionError(f"Record episode did not arm: {active}")
            time.sleep(0.01)
        assert (tmp_path / "lift_cube_demo").is_dir()
        client.stop_session()

        event_names = [item.event.value for item in client.events()]
        for event in client.events():
            _validate("control_event.schema.json", event.as_dict())
        assert event_names[:3] == ["COORDINATOR_READY", "APP_PAIRED", "CATALOG_SENT"]
        assert event_names.count("START_SESSION_REQUESTED") == 3
        assert event_names.count("SESSION_RUNNING") == 2
        assert event_names.count("SESSION_STOPPED") == 2
        assert "SESSION_ERROR" in event_names
        assert client.events(after_sequence=client.events()[-1].sequence) == ()
    finally:
        coordinator.stop()


def test_invalid_app_request_is_rejected_then_valid_request_still_starts(
    tmp_path: Path,
) -> None:
    coordinator = _coordinator(tmp_path)
    coordinator.start()
    client = MockAppClient(coordinator)
    try:
        client.pair()
        client.get_catalog()
        rejected = client.start_session(_request("start_session.record.invalid.json"))
        _validate("session_result.schema.json", rejected)
        assert rejected["type"] == "session_rejected"
        assert {item["field"] for item in rejected["errors"]} >= {
            "observations",
            "task",
            "episodes",
            "dataset_name",
        }
        assert coordinator.status()["state"] == "READY"
        assert coordinator.status()["session"]["state"] == "IDLE"

        started = client.start_session(_request("start_session.teleop.valid.json"))
        assert started["state"] == "RUNNING"
        client.stop_session()
    finally:
        coordinator.stop()


def test_old_credential_is_invalid_after_coordinator_restart(tmp_path: Path) -> None:
    coordinator = _coordinator(tmp_path)
    coordinator.start()
    client = MockAppClient(coordinator)
    client.pair()
    old_credential = client.credential
    old_pairing_id = coordinator.status()["pairing"]["pairing_session_id"]
    coordinator.stop()

    coordinator.start()
    try:
        assert coordinator.status()["pairing"]["pairing_session_id"] != old_pairing_id
        with pytest.raises(AuthenticationError):
            coordinator.runtime_catalog(old_credential)
    finally:
        coordinator.stop()
