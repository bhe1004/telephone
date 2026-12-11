"""Two phones drive OpenArm's two arms through one WebXR server."""

from __future__ import annotations

import asyncio
import time

import aiohttp
import numpy as np
import pytest

from telephone.environment import make
from telephone.teleop.runner import TeleopRunnerConfig
from telephone.teleop.webxr_session import WebXRTeleopRuntime, WebXRTeleopRuntimeConfig
from telephone.transports.webxr import WebXRSessionConfig, WebXRTeleopSession

TOKENS = {"left": "left-phone-token", "right": "right-phone-token"}


def _message(*, z: float, clutch: bool, emergency_stop: bool = False) -> dict:
    return {
        "type": "webxr_control",
        "protocol_version": 1,
        "source_timestamp_ns": time.monotonic_ns(),
        "position_m": [0.0, 0.0, z],
        "orientation_xyzw": [0.0, 0.0, 0.0, 1.0],
        "tracking": True,
        "clutch": clutch,
        "gripper": 0.0,
        "emergency_stop": emergency_stop,
        "event": "POSE",
    }


async def _receive(ws, kind: str, predicate=lambda payload: True) -> dict:
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        payload = await ws.receive_json(timeout=2.0)
        if payload.get("type") == kind and predicate(payload):
            return payload
    raise AssertionError(f"No {kind} message arrived.")


async def _wait(condition, message: str) -> None:
    deadline = time.monotonic() + 3.0
    while not condition():
        if time.monotonic() >= deadline:
            raise AssertionError(message)
        await asyncio.sleep(0.01)


def test_each_phone_drives_its_own_arm_and_either_stops_both() -> None:
    environment = make(environment="LiftCube-v0", robot="OpenArm-v0", observations=["state"])
    environment.reset(seed=1)
    runtime = WebXRTeleopRuntime(
        environment=environment,
        session_id="bimanual-session",
        access_token="unused-single-phone-token",
        arm_tokens=TOKENS,
        config=WebXRTeleopRuntimeConfig(
            session=WebXRSessionConfig(bind_port=0, packet_timeout_s=0.3),
            runner=TeleopRunnerConfig(control_rate_hz=50.0),
        ),
        session_info={"robot": "OpenArm-v0", "robot_name": "OpenArm (bimanual)", "mode": "teleop"},
    )
    runtime.start()
    try:
        host, port = runtime.session.bound_address
        urls = runtime.phone_urls()
        assert set(urls) == {"left", "right"}
        assert "token=left-phone-token" in urls["left"]
        assert "token=right-phone-token" in urls["right"]
        adapter = runtime.runner.adapter

        def arm_position(arm: str) -> np.ndarray:
            return environment.get_arm_ee_pose(arm)["position"].copy()

        async def drive() -> None:
            async with aiohttp.ClientSession() as http:
                async with http.get(f"http://{host}:{port}/?token=nobody") as response:
                    assert response.status == 403
                left = await http.ws_connect(f"http://{host}:{port}/ws?token={TOKENS['left']}")
                right = await http.ws_connect(f"http://{host}:{port}/ws?token={TOKENS['right']}")
                # Each phone learns which arm it drives.
                assert (await _receive(left, "session_info"))["arm"] == "left"
                assert (await _receive(right, "session_info"))["arm"] == "right"
                # A second phone for an arm that already has one is refused.
                with pytest.raises(aiohttp.WSServerHandshakeError):
                    await http.ws_connect(f"http://{host}:{port}/ws?token={TOKENS['left']}")

                await left.send_json(_message(z=0.0, clutch=False))
                await right.send_json(_message(z=0.0, clutch=False))
                await _wait(
                    lambda: adapter.state.value == "READY",
                    f"Both phones did not become ready: {adapter.state} {adapter.reason}",
                )
                left_start, right_start = arm_position("left"), arm_position("right")

                # Only the left phone clutches: only the left arm follows.
                await left.send_json(_message(z=0.0, clutch=True))
                await _wait(
                    lambda: adapter.adapters["left"].reason == "clutch_reference_captured",
                    "The left clutch reference was not captured.",
                )
                deadline = time.monotonic() + 3.0
                while arm_position("left")[0] <= left_start[0] + 0.01:
                    if time.monotonic() >= deadline:
                        raise AssertionError(f"Left arm did not follow: {runtime.status()}")
                    await left.send_json(_message(z=-0.04, clutch=True))
                    await right.send_json(_message(z=0.0, clutch=False))
                    await asyncio.sleep(0.02)
                assert np.linalg.norm(arm_position("right") - right_start) < 3e-3
                status = await _receive(
                    left, "teleop_status", lambda payload: payload["safety_state"] == "CONTROLLING"
                )
                assert status["safety_state"] == "CONTROLLING"

                # The right phone's stop button stops the left arm too.
                await right.send_json(_message(z=0.0, clutch=False, emergency_stop=True))
                await _wait(
                    lambda: all(
                        item.state.value == "E_STOPPED" for item in adapter.adapters.values()
                    ),
                    "An emergency stop on one phone did not stop both arms.",
                )
                stopped = await _receive(
                    left, "teleop_status", lambda payload: payload["safety_state"] == "E_STOPPED"
                )
                assert stopped["safety_reason"] == "emergency_stop_latched"
                await left.close()
                await right.close()

        asyncio.run(drive())
    finally:
        runtime.stop()
        environment.close()


def test_peer_sessions_need_distinct_tokens_and_must_attach_before_start() -> None:
    host = WebXRTeleopSession(session_id="s", access_token="same-token", arm="left")
    with pytest.raises(ValueError, match="own access token"):
        host.attach_peer(WebXRTeleopSession(session_id="s", access_token="same-token", arm="right"))
    host.start()
    try:
        from telephone.errors import TransportError

        with pytest.raises(TransportError, match="before starting"):
            host.attach_peer(WebXRTeleopSession(session_id="s", access_token="other", arm="right"))
    finally:
        host.stop()


def test_native_app_runtime_refuses_a_two_arm_robot() -> None:
    from telephone.errors import ConfigurationError
    from telephone.teleop.session import UdpTeleopRuntime

    environment = make(environment="LiftCube-v0", robot="OpenArm-v0", observations=["state"])
    try:
        with pytest.raises(ConfigurationError, match="one arm"):
            UdpTeleopRuntime(environment=environment, session_id="s", credential="c" * 32)
    finally:
        environment.close()
