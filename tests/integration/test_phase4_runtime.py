from __future__ import annotations

import json
import time
from pathlib import Path

from telephone.config import RuntimeConfig, RuntimePaths
from telephone.coordinator import Coordinator, MockAppClient
from telephone.transports.mock_phone import MockPhoneSender

FIXTURE_ROOT = Path(__file__).resolve().parents[2] / "contracts" / "v1" / "fixtures"


def _wait_until(predicate, *, timeout_s: float = 2.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("condition did not become true before timeout")


def _request() -> dict:
    request = json.loads(
        (FIXTURE_ROOT / "start_session.teleop.valid.json").read_text(encoding="utf-8")
    )
    request["observations"] = ["state"]
    return request


def _runtime_status(coordinator: Coordinator) -> dict:
    active = coordinator.status()["active_session"]
    assert active is not None
    return active["teleop"]


def test_paired_phone_drives_mujoco_and_obeys_estop_release_and_timeout(
    tmp_path: Path,
) -> None:
    coordinator = Coordinator(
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
            udp_packet_timeout_s=0.2,
            teleop_control_rate_hz=50.0,
        )
    )
    coordinator.start()
    client = MockAppClient(coordinator)
    try:
        client.pair()
        client.get_catalog()
        started = client.start_session(_request())
        assert started["type"] == "session_started"
        assert started["transport"]["type"] == "udp"
        assert started["transport"]["port"] > 0
        assert client.credential is not None

        with MockPhoneSender(
            destination=("127.0.0.1", started["transport"]["port"]),
            session_id=started["session_id"],
            credential=client.credential,
        ) as phone:
            phone.send(event="SESSION_STARTED", clutch=False)
            _wait_until(lambda: _runtime_status(coordinator)["udp"]["snapshots_published"] >= 1)
            _wait_until(lambda: _runtime_status(coordinator)["runner"]["last_ee_position"] is not None)
            initial_x = _runtime_status(coordinator)["runner"]["last_ee_position"][0]

            phone.send(event="CLUTCH_PRESSED", clutch=True, position_m=[0.0, 0.0, 0.0])
            _wait_until(
                lambda: _runtime_status(coordinator)["runner"]["safety_reason"] == "clutch_reference_captured"
            )
            # The setpoint ramps under the acceleration limit, so keep streaming the
            # pose (as a phone does) until the arm has covered the distance.
            def moved() -> bool:
                phone.send(event="POSE", clutch=True, position_m=[0.0, 0.0, -0.04])
                return _runtime_status(coordinator)["runner"]["last_ee_position"][0] > initial_x + 0.005

            _wait_until(moved)

            phone.send(event="EMERGENCY_STOP", emergency_stop=True, clutch=True)
            _wait_until(lambda: _runtime_status(coordinator)["runner"]["safety_state"] == "E_STOPPED")
            client.clear_emergency_stop()
            phone.send(event="POSE", clutch=True, emergency_stop=False)
            _wait_until(
                lambda: _runtime_status(coordinator)["runner"]["safety_reason"] == "release_clutch_to_resume"
            )

            phone.send(event="CLUTCH_RELEASED", clutch=False, emergency_stop=False)
            _wait_until(lambda: _runtime_status(coordinator)["runner"]["safety_state"] == "READY")
            _wait_until(
                lambda: _runtime_status(coordinator)["runner"]["safety_state"] == "TIMEOUT",
                timeout_s=1.0,
            )
    finally:
        if client.session_id is not None:
            client.stop_session()
        coordinator.stop()
