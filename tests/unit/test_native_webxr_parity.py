from __future__ import annotations

import numpy as np

from telephone.protocol.udp import (
    build_control_payload,
    decode_control_packet,
    encode_authenticated,
)
from telephone.teleop.action_adapter import PhoneActionAdapter
from telephone.transports.webxr import WebXRTeleopSession

SESSION_ID = "session-0123456789abcdef0123456789abcdef"
CREDENTIAL = "native-parity-credential-0123456789abcdef0123456789abcdef"


class _FakeEnvironment:
    def __init__(self) -> None:
        self.position = np.array([0.4, 0.0, 0.5], dtype=np.float64)
        self.quaternion = np.array([0.0, 0.0, 0.0, 1.0], dtype=np.float64)

    def zero_action(self) -> np.ndarray:
        return np.zeros(7, dtype=np.float32)

    def get_ee_pose(self) -> dict[str, np.ndarray]:
        return {
            "position": self.position.copy(),
            "quaternion_xyzw": self.quaternion.copy(),
        }


def test_native_udp_and_webxr_normalize_to_identical_actions_and_safety() -> None:
    webxr = WebXRTeleopSession(session_id=SESSION_ID, access_token="parity-token")
    native_environment = _FakeEnvironment()
    webxr_environment = _FakeEnvironment()
    native_adapter = PhoneActionAdapter()
    webxr_adapter = PhoneActionAdapter()
    native_adapter.reset(native_environment)
    webxr_adapter.reset(webxr_environment)
    pose_seq = 0
    traces = [
        {
            "position": [0.0, 0.0, 0.0],
            "tracking": True,
            "clutch": False,
            "event": "POSE",
            "normalized_event": "POSE",
            "gripper": 0.0,
            "emergency_stop": False,
        },
        {
            "position": [0.0, 0.0, 0.0],
            "tracking": True,
            "clutch": True,
            "event": "POSE",
            "normalized_event": "CLUTCH_PRESSED",
            "gripper": 0.0,
            "emergency_stop": False,
        },
        {
            "position": [0.0, 0.0, -0.04],
            "tracking": True,
            "clutch": True,
            "event": "POSE",
            "normalized_event": "POSE",
            "gripper": 0.0,
            "emergency_stop": False,
        },
        {
            "position": [0.0, 0.0, -0.04],
            "tracking": True,
            "clutch": True,
            "event": "GRIPPER_CHANGED",
            "normalized_event": "GRIPPER_CHANGED",
            "gripper": 1.0,
            "emergency_stop": False,
        },
        {
            "position": [0.0, 0.0, -0.04],
            "tracking": False,
            "clutch": False,
            "event": "APP_BACKGROUND",
            "normalized_event": "APP_BACKGROUND",
            "gripper": 1.0,
            "emergency_stop": False,
        },
        {
            "position": [0.0, 0.0, -0.03],
            "tracking": True,
            "clutch": True,
            "event": "POSE",
            "normalized_event": "CLUTCH_PRESSED",
            "gripper": 1.0,
            "emergency_stop": False,
        },
        {
            "position": [0.0, 0.0, -0.03],
            "tracking": True,
            "clutch": False,
            "event": "POSE",
            "normalized_event": "CLUTCH_RELEASED",
            "gripper": 1.0,
            "emergency_stop": False,
        },
        {
            "position": [0.0, 0.0, -0.03],
            "tracking": True,
            "clutch": False,
            "event": "EMERGENCY_STOP",
            "normalized_event": "EMERGENCY_STOP",
            "gripper": 1.0,
            "emergency_stop": True,
        },
    ]

    for packet_seq, trace in enumerate(traces):
        source_timestamp_ns = 1_000_000 + packet_seq
        webxr.ingest_message(
            {
                "type": "webxr_control",
                "protocol_version": 1,
                "source_timestamp_ns": source_timestamp_ns,
                "position_m": trace["position"],
                "orientation_xyzw": [0.0, 0.0, 0.0, 1.0],
                "tracking": trace["tracking"],
                "clutch": trace["clutch"],
                "gripper": trace["gripper"],
                "emergency_stop": trace["emergency_stop"],
                "event": trace["event"],
            }
        )
        webxr_snapshot = webxr.latest_command()
        assert webxr_snapshot is not None
        if trace["tracking"]:
            pose_seq += 1
        native_payload = build_control_payload(
            session_id=SESSION_ID,
            packet_seq=packet_seq,
            pose_seq=pose_seq,
            source_timestamp_ns=source_timestamp_ns,
            position_m=trace["position"],
            orientation_xyzw=[0.0, 0.0, 0.0, 1.0],
            gripper=trace["gripper"],
            clutch=trace["clutch"],
            emergency_stop=trace["emergency_stop"],
            tracking_state="TRACKING" if trace["tracking"] else "PAUSED",
            event=trace["normalized_event"],
        )
        native_snapshot = decode_control_packet(
            encode_authenticated(native_payload, CREDENTIAL),
            credential=CREDENTIAL,
            expected_session_id=SESSION_ID,
            received_timestamp_ns=2_000_000 + packet_seq,
        )

        assert native_snapshot.pose_seq == webxr_snapshot.pose_seq
        assert native_snapshot.clutch == webxr_snapshot.clutch
        assert native_snapshot.emergency_stop == webxr_snapshot.emergency_stop
        assert native_snapshot.gripper == webxr_snapshot.gripper
        assert native_snapshot.tracking_state is webxr_snapshot.tracking_state
        assert native_snapshot.event is webxr_snapshot.event
        np.testing.assert_allclose(native_snapshot.position_m, webxr_snapshot.position_m)
        np.testing.assert_allclose(
            native_snapshot.orientation_xyzw,
            webxr_snapshot.orientation_xyzw,
        )

        native_action = native_adapter.action(
            native_snapshot,
            native_environment,
            timed_out=False,
        )
        webxr_action = webxr_adapter.action(
            webxr_snapshot,
            webxr_environment,
            timed_out=False,
        )
        np.testing.assert_allclose(native_action, webxr_action, atol=1e-7)
        assert native_adapter.state is webxr_adapter.state
        assert native_adapter.reason == webxr_adapter.reason
