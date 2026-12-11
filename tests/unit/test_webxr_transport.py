from __future__ import annotations

import asyncio
import time

import aiohttp

from telephone.protocol.haptic import HapticState
from telephone.protocol.snapshot import TeleopEvent, TrackingState
from telephone.resources import read_text
from telephone.transports.webxr import WebXRSessionConfig, WebXRTeleopSession

SESSION_ID = "session-0123456789abcdef0123456789abcdef"


def _wait_until(predicate, *, timeout_s: float = 2.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("condition did not become true before timeout")


def _message(
    *,
    position=(0.0, 0.0, 0.0),
    tracking=True,
    clutch=False,
    event="POSE",
) -> dict:
    return {
        "type": "webxr_control",
        "protocol_version": 1,
        "source_timestamp_ns": time.monotonic_ns(),
        "position_m": list(position),
        "orientation_xyzw": [0.0, 0.0, 0.0, 1.0],
        "tracking": tracking,
        "clutch": clutch,
        "gripper": 0.0,
        "emergency_stop": False,
        "event": event,
    }


def test_webxr_qr_token_snapshot_normalization_feedback_and_disconnect() -> None:
    session = WebXRTeleopSession(
        session_id=SESSION_ID,
        access_token="test-access-token",
        config=WebXRSessionConfig(bind_port=0, packet_timeout_s=0.1),
    )
    session.start()
    host, port = session.bound_address

    async def exercise() -> None:
        base = f"http://{host}:{port}"
        async with aiohttp.ClientSession() as client:
            denied = await client.get(base)
            assert denied.status == 403
            allowed = await client.get(f"{base}/?token=test-access-token")
            assert allowed.status == 200
            assert 'id="engage"' in await allowed.text()

            websocket = await client.ws_connect(f"{base}/ws?token=test-access-token")
            _wait_until(lambda: session.latest_command() is not None)
            assert session.latest_command().event is TeleopEvent.SESSION_STARTED

            await websocket.send_json(_message(position=(0.1, 0.2, -0.3), clutch=True))
            _wait_until(lambda: session.metrics().messages_received == 1)
            snapshot = session.latest_command()
            assert snapshot is not None
            assert snapshot.event is TeleopEvent.CLUTCH_PRESSED
            assert snapshot.tracking_state is TrackingState.TRACKING
            assert snapshot.position_m.tolist() == [0.1, 0.2, -0.3]
            assert session.is_timed_out() is False

            session.send_haptic(
                HapticState(
                    session_id=SESSION_ID,
                    feedback_seq=0,
                    source_timestamp_ns=time.monotonic_ns(),
                    mode="NONE",
                    intensity=0.0,
                    ttl_ms=100,
                )
            )
            feedback = await websocket.receive_json(timeout=1.0)
            assert feedback["type"] == "haptic_state"
            assert feedback["feedback_seq"] == 0
            assert feedback["intensity"] == 0.0
            await websocket.close()

    try:
        asyncio.run(exercise())
        _wait_until(lambda: session.latest_command().session_active is False)
        assert session.latest_command().event is TeleopEvent.SESSION_STOPPED
        assert session.is_timed_out() is True
    finally:
        session.stop()


def test_webxr_rejects_malformed_message_and_invalidates_tracking() -> None:
    session = WebXRTeleopSession(
        session_id=SESSION_ID,
        access_token="test-access-token",
    )
    session.ingest_message({"type": "wrong"})
    session.ingest_message(_message(tracking=False, clutch=True, event="APP_BACKGROUND"))

    metrics = session.metrics()
    snapshot = session.latest_command()
    assert metrics.malformed_messages == 1
    assert snapshot is not None
    assert snapshot.clutch is False
    assert snapshot.tracking_state is TrackingState.PAUSED
    assert snapshot.event is TeleopEvent.APP_BACKGROUND


def test_webxr_recording_commands_are_ordered_deduplicated_and_mode_gated() -> None:
    recording = WebXRTeleopSession(
        session_id=SESSION_ID,
        access_token="test-access-token",
        recording_enabled=True,
    )
    recording.ingest_message(
        {
            "type": "webxr_recording",
            "protocol_version": 1,
            "command": "START_EPISODE",
            "command_client_id": "webxr-test-client",
            "command_seq": 0,
        }
    )
    recording.ingest_message(
        {
            "type": "webxr_recording",
            "protocol_version": 1,
            "command": "START_EPISODE",
            "command_client_id": "webxr-test-client",
            "command_seq": 0,
        }
    )
    commands = recording.drain_recording_commands()
    assert [request.command.value for request in commands] == [
        "START_EPISODE",
        "START_EPISODE",
    ]
    assert commands[0].duplicate is False
    assert commands[1].duplicate is True

    teleop = WebXRTeleopSession(session_id=SESSION_ID, access_token="test-access-token")
    teleop.ingest_message(
        {
            "type": "webxr_recording",
            "protocol_version": 1,
            "command": "START_EPISODE",
            "command_client_id": "webxr-test-client",
            "command_seq": 0,
        }
    )
    assert teleop.metrics().malformed_messages == 1
    assert teleop.drain_recording_commands() == ()


def test_webxr_record_ui_gates_the_clutch_on_an_active_episode() -> None:
    page = read_text("telephone.transports.static", "webxr.html")

    # One episode button: start when READY, finish (or cancel if empty) while active.
    assert 'if (recordingState === "READY") sendRecording("START_EPISODE");' in page
    assert 'sendRecording(recordingFrames < 1 ? "DISCARD_EPISODE" : "FINISH_EPISODE")' in page
    # In Record mode the clutch only works during an episode with no command in flight.
    assert "return episodeActive() && recordingPending === null;" in page
    # Save / retry / discard appear only on the review sheet.
    assert '["REVIEW", "FAILED", "COMPLETE"].includes(recordingState)' in page
    assert 'episodeSaveButton.hidden = recordingState !== "REVIEW";' in page
    assert 'main.classList.add("xr-active");' in page


def test_webxr_camera_configuration_is_validated_and_queued() -> None:
    session = WebXRTeleopSession(
        session_id=SESSION_ID,
        access_token="camera-config-token",
    )

    session.ingest_message(
        {
            "type": "webxr_camera_config",
            "protocol_version": 1,
            "camera_ids": ["front", "side"],
            "adjust": True,
        }
    )
    configurations = session.drain_camera_configurations()
    assert len(configurations) == 1
    assert configurations[0].camera_ids == ("front", "side")
    assert configurations[0].adjust is True

    session.ingest_message(
        {
            "type": "webxr_camera_config",
            "protocol_version": 1,
            "camera_ids": [],
            "adjust": True,
        }
    )
    assert session.drain_camera_configurations() == ()
    assert session.metrics().malformed_messages == 1


def test_webxr_stop_session_latches_and_rejects_malformed() -> None:
    session = WebXRTeleopSession(
        session_id=SESSION_ID,
        access_token="stop-session-token",
    )

    assert session.stop_requested is False
    session.ingest_message({"type": "webxr_stop_session", "protocol_version": 1})
    assert session.stop_requested is True
    assert session.metrics().malformed_messages == 0

    # Unsupported version and unknown fields are rejected but stay latched.
    session.ingest_message({"type": "webxr_stop_session", "protocol_version": 2})
    session.ingest_message(
        {"type": "webxr_stop_session", "protocol_version": 1, "extra": True}
    )
    assert session.metrics().malformed_messages == 2
    assert session.stop_requested is True
