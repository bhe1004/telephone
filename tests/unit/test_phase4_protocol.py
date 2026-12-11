from __future__ import annotations

import json

import pytest

from telephone.errors import AuthenticationError, ProtocolError
from telephone.protocol.haptic import HapticState
from telephone.protocol.snapshot import TeleopEvent, TeleopSnapshot, TrackingState
from telephone.protocol.udp import (
    attach_auth_tag,
    build_control_payload,
    decode_control_packet,
    decode_haptic_packet,
    encode_authenticated,
    encode_haptic_packet,
    verify_auth_tag,
)
from telephone.utils import ThreadSafeLatest

SESSION_ID = "session-0123456789abcdef0123456789abcdef"
CREDENTIAL = "phase4-test-credential-with-at-least-thirty-two-characters"


def _payload() -> dict:
    return build_control_payload(
        session_id=SESSION_ID,
        packet_seq=7,
        pose_seq=5,
        source_timestamp_ns=123,
        position_m=[0.1, -0.2, 0.3],
        orientation_xyzw=[0.0, 0.0, 0.0, 1.0],
        gripper=0.4,
        clutch=True,
        event="POSE",
    )


def test_authenticated_udp_payload_decodes_to_immutable_normalized_snapshot() -> None:
    snapshot = decode_control_packet(
        encode_authenticated(_payload(), CREDENTIAL),
        credential=CREDENTIAL,
        expected_session_id=SESSION_ID,
        received_timestamp_ns=456,
    )

    assert isinstance(snapshot, TeleopSnapshot)
    assert snapshot.tracking_state is TrackingState.TRACKING
    assert snapshot.event is TeleopEvent.POSE
    assert snapshot.received_timestamp_ns == 456
    assert not snapshot.position_m.flags.writeable
    assert not snapshot.orientation_xyzw.flags.writeable
    with pytest.raises(ValueError):
        snapshot.position_m[0] = 9.0


def test_tamper_wrong_session_and_malformed_numeric_values_are_rejected() -> None:
    signed = attach_auth_tag(_payload(), CREDENTIAL)
    signed["gripper"] = 0.9
    with pytest.raises(AuthenticationError, match="authentication"):
        decode_control_packet(
            json.dumps(signed).encode(),
            credential=CREDENTIAL,
            expected_session_id=SESSION_ID,
            received_timestamp_ns=1,
        )

    with pytest.raises(AuthenticationError, match="different session"):
        decode_control_packet(
            encode_authenticated(_payload(), CREDENTIAL),
            credential=CREDENTIAL,
            expected_session_id="session-different-0123456789abcdef",
            received_timestamp_ns=1,
        )

    malformed = _payload()
    malformed["position_m"] = [0.0, float("nan"), 0.0]
    with pytest.raises(ValueError):
        encode_authenticated(malformed, CREDENTIAL)
    with pytest.raises(ProtocolError, match="UTF-8 JSON"):
        decode_control_packet(
            b"not-json",
            credential=CREDENTIAL,
            expected_session_id=SESSION_ID,
            received_timestamp_ns=1,
        )

    oversized_integer = _payload()
    oversized_integer["source_timestamp_ns"] = 1 << 63
    oversized_integer["auth_tag"] = "0" * 64
    with pytest.raises(ProtocolError, match="signed 64-bit"):
        decode_control_packet(
            json.dumps(oversized_integer).encode(),
            credential=CREDENTIAL,
            expected_session_id=SESSION_ID,
            received_timestamp_ns=1,
        )


def test_hmac_signature_is_canonical_and_latest_container_never_queues() -> None:
    signed = attach_auth_tag(_payload(), CREDENTIAL)
    reordered = dict(reversed(list(signed.items())))
    verify_auth_tag(reordered, CREDENTIAL)

    exponent_payload = _payload()
    exponent_payload["position_m"][0] = 1e-7
    exponent_json = encode_authenticated(exponent_payload, CREDENTIAL)
    assert b"1e-07" in exponent_json
    alternate_json_number = exponent_json.replace(b"1e-07", b"0.0000001")
    decoded = decode_control_packet(
        alternate_json_number,
        credential=CREDENTIAL,
        expected_session_id=SESSION_ID,
        received_timestamp_ns=999,
    )
    assert decoded.position_m[0] == pytest.approx(1e-7)

    positive_zero = _payload()
    positive_zero["position_m"][0] = 0.0
    negative_zero = _payload()
    negative_zero["position_m"][0] = -0.0
    assert (
        attach_auth_tag(positive_zero, CREDENTIAL)["auth_tag"]
        == attach_auth_tag(negative_zero, CREDENTIAL)["auth_tag"]
    )

    latest = ThreadSafeLatest[int]()
    for value in range(10_000):
        latest.publish(value)
    snapshot = latest.snapshot()
    assert snapshot.value == 9_999
    assert snapshot.version == 10_000


def test_authenticated_haptic_packet_decodes_and_rejects_tampering() -> None:
    state = HapticState(
        session_id=SESSION_ID,
        feedback_seq=4,
        source_timestamp_ns=123456,
        mode="GRASP_HOLD",
        intensity=0.4,
        ttl_ms=250,
    )
    encoded = encode_haptic_packet(state, CREDENTIAL)

    assert decode_haptic_packet(
        encoded,
        credential=CREDENTIAL,
        expected_session_id=SESSION_ID,
    ) == state

    tampered = json.loads(encoded)
    tampered["intensity"] = 0.8
    with pytest.raises(AuthenticationError, match="authentication"):
        decode_haptic_packet(
            json.dumps(tampered).encode(),
            credential=CREDENTIAL,
            expected_session_id=SESSION_ID,
        )

    malformed = json.loads(encoded)
    malformed["intensity"] = float("nan")
    with pytest.raises(ProtocolError, match="finite"):
        decode_haptic_packet(
            json.dumps(malformed).encode(),
            credential=CREDENTIAL,
            expected_session_id=SESSION_ID,
        )
