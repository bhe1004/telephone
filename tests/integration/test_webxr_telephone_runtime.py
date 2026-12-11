from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import aiohttp
import pytest

from telephone.config import RuntimeConfig, RuntimePaths
from telephone.coordinator import Coordinator, MockAppClient
from telephone.datasets.factory import create_session_recorder
from telephone.environment import make
from telephone.teleop.runner import TeleopRunnerConfig
from telephone.teleop.webxr_session import WebXRTeleopRuntime, WebXRTeleopRuntimeConfig
from telephone.transports.webxr import WebXRSessionConfig

FIXTURE_ROOT = Path(__file__).resolve().parents[2] / "contracts" / "v1" / "fixtures"


def _request() -> dict:
    request = json.loads((FIXTURE_ROOT / "start_session.teleop.valid.json").read_text(encoding="utf-8"))
    request["haptics_enabled"] = True
    return request


def _record_request() -> dict:
    request = json.loads((FIXTURE_ROOT / "start_session.record.valid.json").read_text(encoding="utf-8"))
    request["haptics_enabled"] = False
    request["dataset_name"] = "webxr_recording_roundtrip"
    request["episodes"] = 1
    return request


def _message(*, z: float, clutch: bool, event: str = "POSE") -> dict:
    return {
        "type": "webxr_control",
        "protocol_version": 1,
        "source_timestamp_ns": time.monotonic_ns(),
        "position_m": [0.0, 0.0, z],
        "orientation_xyzw": [0.0, 0.0, 0.0, 1.0],
        "tracking": True,
        "clutch": clutch,
        "gripper": 0.0,
        "emergency_stop": False,
        "event": event,
    }


def test_webxr_qr_adapter_drives_lift_cube_through_coordinator_and_common_runner(
    tmp_path: Path,
) -> None:
    runtime_holder: dict[str, WebXRTeleopRuntime] = {}

    def runtime_factory(*, environment, session_id, credential, config):
        del credential
        assert environment.environment_id == "LiftCube-v0"
        runtime = WebXRTeleopRuntime(
            environment=environment,
            session_id=session_id,
            access_token="integration-token",
            haptics_enabled=config.haptics_enabled,
            config=WebXRTeleopRuntimeConfig(
                session=WebXRSessionConfig(bind_port=0, packet_timeout_s=0.2),
                runner=TeleopRunnerConfig(control_rate_hz=50.0),
            ),
        )
        runtime_holder["active"] = runtime
        return runtime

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
        ),
        session_runtime_factory=runtime_factory,
        catalog_transports=("webxr",),
    )
    coordinator.start()
    client = MockAppClient(coordinator, client_id="webxr-integration-client")
    try:
        client.pair()
        catalog = client.get_catalog()
        assert catalog["capabilities"]["transports"] == ["webxr"]
        started = client.start_session(_request())
        assert started["transport"]["type"] == "webxr"
        runtime = runtime_holder["active"]
        host, port = runtime.session.bound_address

        async def drive() -> tuple[float, float]:
            async with aiohttp.ClientSession() as http:
                ws = await http.ws_connect(f"http://{host}:{port}/ws?token=integration-token")
                await ws.send_json(_message(z=0.0, clutch=False))
                try:
                    feedback = await ws.receive_json(timeout=1.0)
                    while feedback.get("type") != "haptic_state":
                        feedback = await ws.receive_json(timeout=1.0)
                except TimeoutError as error:
                    raise AssertionError(f"No first WebXR feedback: {runtime.status()}") from error
                assert feedback["mode"] == "NONE"
                assert feedback["intensity"] == 0.0
                deadline = time.monotonic() + 2.0
                while (
                    runtime.runner.metrics().last_ee_position is None
                    or runtime.runner.metrics().safety_state != "READY"
                ):
                    if time.monotonic() >= deadline:
                        raise AssertionError(f"Runner did not step: {runtime.status()}")
                    await asyncio.sleep(0.01)
                initial_x = runtime.runner.metrics().last_ee_position[0]
                await ws.send_json(_message(z=0.0, clutch=True))
                deadline = time.monotonic() + 2.0
                while runtime.runner.metrics().safety_reason != "clutch_reference_captured":
                    if time.monotonic() >= deadline:
                        raise AssertionError(f"Clutch reference was not captured: {runtime.status()}")
                    await asyncio.sleep(0.01)
                # The setpoint ramps under the acceleration limit, so wait for the
                # arm to cover the distance rather than for a fixed step count.
                deadline = time.monotonic() + 2.0
                moved_x = initial_x
                while moved_x <= initial_x + 0.005:
                    if time.monotonic() >= deadline:
                        raise AssertionError("WebXR pose did not move the arm before timeout")
                    await ws.send_json(_message(z=-0.04, clutch=True))
                    await asyncio.sleep(0.02)
                    moved_x = runtime.runner.metrics().last_ee_position[0]
                await ws.close()
                return initial_x, moved_x

        initial_x, moved_x = asyncio.run(drive())
        assert moved_x > initial_x + 0.005
        active = coordinator.status()["active_session"]
        assert active["environment"] == "LiftCube-v0"
        assert active["robot"] == "Franka-v0"
        assert active["teleop"]["transport"]["type"] == "webxr"
    finally:
        if client.session_id is not None:
            client.stop_session()
        coordinator.stop()


def test_webxr_record_commands_commit_active_time_lerobot_episode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HF_HOME", str(tmp_path / "cache" / "huggingface"))
    monkeypatch.setenv("HF_DATASETS_CACHE", str(tmp_path / "cache" / "datasets"))
    runtime_holder: dict[str, WebXRTeleopRuntime] = {}

    def runtime_factory(*, environment, session_id, credential, config):
        del credential
        runtime = WebXRTeleopRuntime(
            environment=environment,
            session_id=session_id,
            access_token="recording-integration-token",
            haptics_enabled=False,
            recorder=create_session_recorder(
                environment=environment,
                session_config=config,
                dataset_root=tmp_path,
            ),
            config=WebXRTeleopRuntimeConfig(
                session=WebXRSessionConfig(bind_port=0, packet_timeout_s=0.3),
                runner=TeleopRunnerConfig(control_rate_hz=30.0),
            ),
        )
        runtime_holder["active"] = runtime
        return runtime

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
        ),
        session_runtime_factory=runtime_factory,
        catalog_transports=("webxr",),
    )
    coordinator.start()
    client = MockAppClient(coordinator, client_id="webxr-record-client")

    async def receive_state(ws, expected: str) -> dict:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            payload = await ws.receive_json(timeout=1.0)
            if payload.get("type") == "recording_status" and payload.get("state") == expected:
                return payload
        raise AssertionError(f"Recording state did not become {expected}")

    try:
        client.pair()
        client.get_catalog()
        client.start_session(_record_request())
        runtime = runtime_holder["active"]
        host, port = runtime.session.bound_address

        async def record() -> None:
            async with aiohttp.ClientSession() as http:
                ws = await http.ws_connect(
                    f"http://{host}:{port}/ws?token=recording-integration-token"
                )
                await receive_state(ws, "READY")
                await ws.send_json(
                    {
                        "type": "webxr_recording",
                        "protocol_version": 1,
                        "command": "START_EPISODE",
                        "command_client_id": "webxr-record-client",
                        "command_seq": 0,
                    }
                )
                await receive_state(ws, "ARMED")
                await ws.send_json(_message(z=0.0, clutch=False))
                deadline = time.monotonic() + 2.0
                while runtime.runner.metrics().safety_state != "READY":
                    if time.monotonic() >= deadline:
                        raise AssertionError(f"Runner did not accept clutch release: {runtime.status()}")
                    await asyncio.sleep(0.01)
                await ws.send_json(_message(z=0.0, clutch=True))
                deadline = time.monotonic() + 3.0
                while runtime.runner.metrics().recording_frames < 2:
                    if time.monotonic() >= deadline:
                        raise AssertionError(f"No active recording frames: {runtime.status()}")
                    await ws.send_json(_message(z=-0.01, clutch=True))
                    await asyncio.sleep(0.02)
                await ws.send_json(
                    {
                        "type": "webxr_recording",
                        "protocol_version": 1,
                        "command": "FINISH_EPISODE",
                        "command_client_id": "webxr-record-client",
                        "command_seq": 1,
                    }
                )
                await receive_state(ws, "REVIEW")
                await ws.send_json(
                    {
                        "type": "webxr_recording",
                        "protocol_version": 1,
                        "command": "SAVE_EPISODE",
                        "command_client_id": "webxr-record-client",
                        "command_seq": 2,
                    }
                )
                completed = await receive_state(ws, "COMPLETE")
                assert completed["completed_episodes"] == 1
                assert completed["command_ack"] == {
                    "command": "SAVE_EPISODE",
                    "command_client_id": "webxr-record-client",
                    "command_seq": 2,
                    "accepted": True,
                }
                await ws.close()

        asyncio.run(record())
        client.stop_session()

        from lerobot.datasets.lerobot_dataset import LeRobotDataset

        root = tmp_path / "webxr_recording_roundtrip"
        loaded = LeRobotDataset(
            repo_id="telephone/webxr_recording_roundtrip",
            root=root,
            video_backend="pyav",
        )
        assert len(loaded) >= 2
        assert loaded.num_episodes == 1
        assert float(loaded[1]["timestamp"]) == pytest.approx(1.0 / 30.0)
    finally:
        if client.session_id is not None:
            client.stop_session()
        coordinator.stop()


def test_webxr_camera_selection_configures_environment_before_runner_start() -> None:
    environment = make(
        environment="LiftCube-v0",
        robot="Franka-v0",
        observations=["state"],
        render_mode=None,
        max_episode_steps=None,
        terminate_on_success=False,
    )
    environment.reset(seed=5)
    recorder_specs: list[tuple[str, ...]] = []

    def recorder_factory():
        recorder_specs.append(tuple(option.id for option in environment.observation_spec))
        return None

    runtime = WebXRTeleopRuntime(
        environment=environment,
        session_id="session-camera-bootstrap-0123456789abcdef",
        access_token="camera-bootstrap-token",
        recorder_factory=recorder_factory,
        require_camera_configuration=True,
        camera_preview_enabled=False,
        config=WebXRTeleopRuntimeConfig(
            session=WebXRSessionConfig(bind_port=0, packet_timeout_s=0.3),
            runner=TeleopRunnerConfig(control_rate_hz=30.0),
        ),
    )
    runtime.start()
    try:
        assert runtime.runner is None
        host, port = runtime.session.bound_address

        async def configure() -> None:
            async with aiohttp.ClientSession() as http:
                ws = await http.ws_connect(
                    f"http://{host}:{port}/ws?token=camera-bootstrap-token"
                )
                waiting = await ws.receive_json(timeout=1.0)
                assert waiting["type"] == "camera_setup_status"
                assert waiting["state"] == "WAITING"
                await ws.send_json(
                    {
                        "type": "webxr_camera_config",
                        "protocol_version": 1,
                        "camera_ids": ["missing"],
                        "adjust": False,
                    }
                )
                rejected_states = []
                while "ERROR" not in rejected_states:
                    payload = await ws.receive_json(timeout=1.0)
                    if payload.get("type") == "camera_setup_status":
                        rejected_states.append(payload["state"])
                assert rejected_states == ["CONFIGURING", "ERROR"]
                await ws.send_json(
                    {
                        "type": "webxr_camera_config",
                        "protocol_version": 1,
                        "camera_ids": ["front", "side"],
                        "adjust": False,
                    }
                )
                states = []
                deadline = time.monotonic() + 3.0
                while "COMPLETE" not in states:
                    if time.monotonic() >= deadline:
                        raise AssertionError(f"Camera setup did not complete: {runtime.status()}")
                    payload = await ws.receive_json(timeout=1.0)
                    if payload.get("type") == "camera_setup_status":
                        states.append(payload["state"])
                assert states == ["CONFIGURING", "COMPLETE"]
                assert runtime.environment.camera_ids() == ("front", "side")
                assert recorder_specs == [("state", "front", "side")]
                while runtime.runner is None or not runtime.runner.running:
                    if time.monotonic() >= deadline:
                        raise AssertionError(f"Runner did not start: {runtime.status()}")
                    await asyncio.sleep(0.01)
                await ws.close()

        asyncio.run(configure())
    finally:
        runtime.stop()
        environment.close()
