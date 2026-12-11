from __future__ import annotations

import asyncio
import json
from pathlib import Path

from jsonschema import Draft202012Validator

from telephone.config import RuntimeConfig, RuntimePaths
from telephone.conformance import NativeMockClient, NativeMockUdpPump
from telephone.coordinator import Coordinator

SCHEMA_ROOT = Path(__file__).resolve().parents[2] / "contracts" / "v1" / "schemas"


def _validate_status(status: dict) -> None:
    schema = json.loads(
        (SCHEMA_ROOT / "native_app_status.schema.json").read_text(encoding="utf-8")
    )
    Draft202012Validator(schema).validate(status)


def _config(tmp_path: Path) -> RuntimeConfig:
    return RuntimeConfig(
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
        native_control_bind_host="127.0.0.1",
        native_control_bind_port=0,
        native_control_advertised_host="127.0.0.1",
    )


def test_external_native_mock_drives_real_runtime_haptics_estop_and_reconnect(
    tmp_path: Path,
) -> None:
    coordinator = Coordinator(_config(tmp_path))
    coordinator.start()

    async def scenario() -> None:
        client = NativeMockClient(coordinator.native_pairing_uri())
        udp = None
        pump = None
        try:
            await client.pair()
            catalog = await client.get_catalog()
            assert {"environment": "LiftCube-v0", "robot": "Franka-v0"} in catalog[
                "compatible_pairs"
            ]
            started = await client.start_session(
                {
                    "type": "start_session",
                    "protocol_version": 1,
                    "session_config_version": 1,
                    "request_id": "native-network-teleop-001",
                    "environment": "LiftCube-v0",
                    "robot": "Franka-v0",
                    "mode": "teleop",
                    "haptics_enabled": True,
                    "observations": ["state"],
                }
            )
            assert started["transport"]["recommended_rate_hz"] == 50
            udp = client.udp_client()
            pump = NativeMockUdpPump(udp)

            await pump.start()
            ready = await client.wait_for_status(
                lambda status: status["teleop"] is not None
                and status["teleop"]["safety_state"] == "READY"
            )
            _validate_status(ready)
            initial_x = ready["teleop"]["last_ee_position_m"][0]

            haptic = await asyncio.to_thread(udp.receive_haptic, timeout_s=1.0)
            assert haptic.session_id == started["session_id"]
            assert haptic.mode in {"NONE", "BODY_COLLISION", "GRASP_HOLD"}

            pump.update(event="CLUTCH_PRESSED", clutch=True, position_m=[0.0, 0.0, 0.0])
            await client.wait_for_status(
                lambda status: status["teleop"] is not None
                and status["teleop"]["safety_state"] == "CONTROLLING"
            )
            for index in range(1, 11):
                pump.update(
                    event="POSE",
                    clutch=True,
                    position_m=[0.0, 0.0, -0.004 * index],
                )
                await asyncio.sleep(0.02)
            moved = await client.wait_for_status(
                lambda status: status["teleop"] is not None
                and status["teleop"]["last_ee_position_m"] is not None
                and status["teleop"]["last_ee_position_m"][0] > initial_x + 0.005
            )
            _validate_status(moved)
            assert moved["teleop"]["pose_applied_steps"] >= 2
            assert moved["teleop"]["last_ee_position_m"][0] > initial_x + 0.005

            pump.update(event="EMERGENCY_STOP", emergency_stop=True, clutch=True)
            await client.wait_for_status(
                lambda status: status["teleop"] is not None
                and status["teleop"]["safety_state"] == "E_STOPPED"
            )
            pump.update(emergency_stop=False)
            clear = client.build_command("CLEAR_EMERGENCY_STOP")
            clear_ack = await client.send_command(clear)
            assert clear_ack["status"] == "EXECUTED"
            # The cleared reason lasts only until the next control step, which turns
            # it into release_clutch_to_resume while the clutch is still held, so a
            # status may never carry it. Both mean the same thing to the app.
            await client.wait_for_status(
                lambda status: status["teleop"] is not None
                and status["teleop"]["safety_state"] == "PAUSED"
                and status["teleop"]["safety_reason"]
                in {"emergency_stop_cleared_release_clutch", "release_clutch_to_resume"}
            )

            pump.update(
                event="APP_BACKGROUND",
                clutch=False,
                tracking_state="PAUSED",
            )
            await client.wait_for_status(
                lambda status: status["teleop"] is not None
                and status["teleop"]["safety_reason"] == "tracking_unavailable"
            )
            await client.disconnect()
            await client.reconnect()
            assert client.latest_status is not None
            _validate_status(client.latest_status)
            assert client.latest_status["teleop"]["safety_state"] == "PAUSED"

            pump.update(event="POSE", clutch=True, tracking_state="TRACKING")
            await client.wait_for_status(
                lambda status: status["teleop"] is not None
                and status["teleop"]["safety_reason"] == "release_clutch_to_resume"
            )
            pump.update(event="CLUTCH_RELEASED", clutch=False, tracking_state="TRACKING")
            await client.wait_for_status(
                lambda status: status["teleop"] is not None
                and status["teleop"]["safety_state"] == "READY"
            )
            await pump.stop()
            await client.wait_for_status(
                lambda status: status["teleop"] is not None
                and status["teleop"]["safety_state"] == "TIMEOUT",
                timeout_s=2.0,
            )
        finally:
            if pump is not None:
                await pump.stop()
            if udp is not None:
                udp.close()
            await client.close()

    try:
        asyncio.run(scenario())
    finally:
        coordinator.stop()
