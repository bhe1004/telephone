from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from telephone.config import RuntimeConfig, RuntimePaths
from telephone.conformance import NativeMockClient, NativeMockUdpPump
from telephone.coordinator import Coordinator

SCHEMA_ROOT = Path(__file__).resolve().parents[2] / "contracts" / "v1" / "schemas"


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
        udp_packet_timeout_s=0.3,
        native_control_bind_host="127.0.0.1",
        native_control_bind_port=0,
        native_control_advertised_host="127.0.0.1",
    )


def _validate_status(payload: dict) -> None:
    schema = json.loads(
        (SCHEMA_ROOT / "native_app_status.schema.json").read_text(encoding="utf-8")
    )
    Draft202012Validator(schema).validate(payload)


def test_native_mock_records_retries_discards_saves_finalizes_and_reopens_dataset(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HF_HOME", str(tmp_path / "cache" / "huggingface"))
    monkeypatch.setenv("HF_DATASETS_CACHE", str(tmp_path / "cache" / "datasets"))
    coordinator = Coordinator(_config(tmp_path))
    coordinator.start()

    async def scenario() -> None:
        client = NativeMockClient(coordinator.native_pairing_uri())
        udp = None
        pump = None

        async def capture_frames(minimum: int = 2) -> None:
            assert pump is not None
            pump.update(event="CLUTCH_RELEASED", clutch=False)
            await client.wait_for_status(
                lambda status: status["teleop"] is not None
                and status["teleop"]["safety_state"] == "READY"
            )
            pump.update(event="CLUTCH_PRESSED", clutch=True)
            await client.wait_for_status(
                lambda status: status["recording"] is not None
                and status["recording"]["frames"] >= minimum
            )
            pump.update(event="CLUTCH_RELEASED", clutch=False)

        try:
            await client.pair()
            await client.get_catalog()
            started = await client.start_session(
                {
                    "type": "start_session",
                    "protocol_version": 1,
                    "session_config_version": 1,
                    "request_id": "native-record-roundtrip-001",
                    "environment": "LiftCube-v0",
                    "robot": "Franka-v0",
                    "mode": "record",
                    "haptics_enabled": False,
                    "observations": ["state", "front"],
                    "task": "Lift the cube from the table.",
                    "episodes": 1,
                    "dataset_profile": "default",
                    "dataset_name": "native_recording_roundtrip",
                }
            )
            assert started["state"] == "PREPARING"
            required = client.latest_status
            assert required is not None
            assert required["camera_setup"] == {
                "state": "REQUIRED",
                "camera_ids": ["front"],
                "error": None,
            }

            configured = await client.send_command(
                client.build_command(
                    "CONFIGURE_CAMERAS",
                    payload={"camera_ids": ["front"], "adjust_on_pc": False},
                )
            )
            assert configured["status"] == "EXECUTED"
            complete = await client.wait_for_status(
                lambda status: status["camera_setup"]["state"] == "COMPLETE"
            )
            _validate_status(complete)

            udp = client.udp_client()
            pump = NativeMockUdpPump(udp)
            await pump.start()
            await client.wait_for_status(
                lambda status: status["teleop"] is not None
                and status["teleop"]["safety_state"] == "READY"
            )

            first_start = await client.send_command(client.build_command("START_EPISODE"))
            assert first_start["status"] == "EXECUTED"
            assert first_start["detail"]["recording_state"] == "ARMED"
            await capture_frames()
            first_finish = await client.send_command(client.build_command("FINISH_EPISODE"))
            assert first_finish["detail"]["recording_state"] == "REVIEW"

            retried = await client.send_command(client.build_command("RETRY_EPISODE"))
            assert retried["status"] == "EXECUTED"
            assert retried["detail"]["recording_state"] == "ARMED"
            await capture_frames()
            await client.send_command(client.build_command("FINISH_EPISODE"))
            discarded = await client.send_command(client.build_command("DISCARD_EPISODE"))
            assert discarded["detail"]["recording_state"] == "READY"

            await client.send_command(client.build_command("START_EPISODE"))
            await capture_frames(minimum=3)
            await client.send_command(client.build_command("FINISH_EPISODE"))
            save_request = client.build_command("SAVE_EPISODE")
            saved = await client.send_command(save_request)
            assert saved["status"] == "EXECUTED"
            assert saved["detail"]["recording_state"] == "COMPLETE"
            assert saved["detail"]["completed_episodes"] == 1
            duplicate_save = await client.send_command(save_request)
            assert duplicate_save["status"] == "EXECUTED"
            assert duplicate_save["duplicate"] is True

            await pump.stop()
            pump = None
            udp.close()
            udp = None
            stopped = await client.send_command(client.build_command("STOP_SESSION"))
            assert stopped["status"] == "EXECUTED"
            assert stopped["detail"]["finalization_state"] == "SUCCEEDED"
            finalized = await client.wait_for_status(
                lambda status: status["finalization"]["state"] == "SUCCEEDED"
            )
            _validate_status(finalized)
            assert finalized["session_id"] == started["session_id"]
            assert finalized["session_state"] == "STOPPED"
            assert finalized["recording"]["completed_episodes"] == 1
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

    root = tmp_path / "native_recording_roundtrip"
    environment = os.environ.copy()
    environment.pop("PYTHONPATH", None)
    reopened = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import json,sys; "
                "from pathlib import Path; "
                "from telephone.runtime_bootstrap import prefer_active_python_environment; "
                "prefer_active_python_environment(); "
                "from lerobot.datasets.lerobot_dataset import LeRobotDataset; "
                "dataset=LeRobotDataset(repo_id='telephone/native_recording_roundtrip', "
                "root=Path(sys.argv[1]), video_backend='pyav'); "
                "print(json.dumps({'episodes': dataset.num_episodes, 'frames': len(dataset), "
                "'timestamp_1': float(dataset[1]['timestamp']), "
                "'state_shape': list(dataset[0]['observation.state'].shape), "
                "'front_shape': list(dataset[0]['observation.images.front'].shape)}))"
            ),
            str(root),
        ],
        check=True,
        capture_output=True,
        text=True,
        env=environment,
        timeout=30.0,
    )
    loaded = json.loads(reopened.stdout)
    assert loaded["episodes"] == 1
    assert loaded["frames"] >= 3
    assert loaded["timestamp_1"] == pytest.approx(1.0 / 30.0)
    assert loaded["state_shape"] == [22]
    assert loaded["front_shape"] == [3, 256, 256]
