from __future__ import annotations

import json
import socket
import time

import pytest

from telephone.errors import TransportError
from telephone.protocol.haptic import HapticState
from telephone.protocol.udp import (
    build_control_payload,
    encode_authenticated,
    verify_auth_tag,
)
from telephone.transports.mock_phone import MockPhoneSender
from telephone.transports.udp import UdpSessionConfig, UdpTeleopSession

SESSION_ID = "session-0123456789abcdef0123456789abcdef"
CREDENTIAL = "phase4-test-credential-with-at-least-thirty-two-characters"


def _wait_until(predicate, *, timeout_s: float = 2.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("condition did not become true before timeout")


def _session(*, timeout_s: float = 0.2) -> UdpTeleopSession:
    return UdpTeleopSession(
        session_id=SESSION_ID,
        credential=CREDENTIAL,
        config=UdpSessionConfig(
            bind_host="127.0.0.1",
            bind_port=0,
            packet_timeout_s=timeout_s,
            socket_poll_s=0.005,
        ),
    )


def test_udp_100hz_burst_keeps_only_latest_and_returns_authenticated_feedback() -> None:
    session = _session()
    session.start()
    destination = session.bound_address
    try:
        with MockPhoneSender(
            destination=destination,
            session_id=SESSION_ID,
            credential=CREDENTIAL,
        ) as phone:
            phone.send_burst(100, rate_hz=100.0, position=lambda index: [index * 0.0001, 0.0, 0.0])
            _wait_until(lambda: session.metrics().snapshots_published == 100)

            latest = session.latest_command()
            metrics = session.metrics()
            assert latest is not None
            assert latest.packet_seq == 99
            assert latest.pose_seq == 100
            assert metrics.datagrams_received == 100
            assert metrics.snapshots_published == 100
            assert metrics.latest_version == 100
            assert metrics.stale_packets == 0

            session.send_haptic(
                HapticState(
                    session_id=SESSION_ID,
                    feedback_seq=3,
                    source_timestamp_ns=time.monotonic_ns(),
                    mode="NONE",
                    intensity=0.0,
                    ttl_ms=100,
                )
            )
            feedback = phone.receive_feedback()
            assert feedback["type"] == "udp_haptic"
            assert feedback["feedback_seq"] == 3
            assert feedback["intensity"] == 0.0
            verify_auth_tag(feedback, CREDENTIAL)
            assert session.next_feedback_sequence() == 4
            with pytest.raises(TransportError, match="monotonically"):
                session.send_haptic(
                    HapticState(
                        session_id=SESSION_ID,
                        feedback_seq=3,
                        source_timestamp_ns=time.monotonic_ns(),
                        mode="NONE",
                        intensity=0.0,
                        ttl_ms=100,
                    )
                )
    finally:
        session.stop()


def test_udp_rejects_malformed_unauthenticated_duplicate_and_old_pose_packets() -> None:
    session = _session()
    session.start()
    destination = session.bound_address
    raw = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        raw.sendto(b"not-json", destination)
        raw.sendto(b"x" * 4097, destination)
        valid = build_control_payload(
            session_id=SESSION_ID,
            packet_seq=0,
            pose_seq=0,
            source_timestamp_ns=1,
            position_m=[0.0, 0.0, 0.0],
            orientation_xyzw=[0.0, 0.0, 0.0, 1.0],
            gripper=0.0,
            event="SESSION_STARTED",
        )
        raw.sendto(encode_authenticated(valid, "wrong-credential-value-which-is-long-enough"), destination)
        raw.sendto(encode_authenticated(valid, CREDENTIAL), destination)
        raw.sendto(encode_authenticated(valid, CREDENTIAL), destination)
        old_pose = dict(valid)
        old_pose.update({"packet_seq": 1, "pose_seq": 0, "event": "POSE"})
        raw.sendto(encode_authenticated(old_pose, CREDENTIAL), destination)
        regressed_pose = dict(valid)
        regressed_pose.update({"packet_seq": 2, "pose_seq": -1, "event": "POSE"})
        raw.sendto(json.dumps(regressed_pose).encode(), destination)

        _wait_until(lambda: session.metrics().datagrams_received == 7)
        metrics = session.metrics()
        assert metrics.malformed_packets == 2
        assert metrics.authentication_failures == 1
        assert metrics.stale_packets == 1
        assert metrics.oversized_packets == 1
        assert metrics.snapshots_published == 2
    finally:
        raw.close()
        session.stop()


def test_udp_timeout_estop_latch_and_explicit_clear() -> None:
    session = _session(timeout_s=0.05)
    session.start()
    try:
        with MockPhoneSender(
            destination=session.bound_address,
            session_id=SESSION_ID,
            credential=CREDENTIAL,
        ) as phone:
            phone.send(event="SESSION_STARTED", clutch=False)
            phone.send(event="EMERGENCY_STOP", emergency_stop=True, clutch=True)
            phone.send(event="POSE", emergency_stop=False, clutch=True)
            _wait_until(lambda: session.metrics().snapshots_published == 3)
            assert session.latest_command().emergency_stop is True

            session.clear_emergency_stop()
            assert session.latest_command().emergency_stop is False
            assert session.latest_command().clutch is True
            _wait_until(session.is_timed_out, timeout_s=1.0)
    finally:
        session.stop()


def test_udp_reconnect_after_timeout_requires_session_started_and_resets_sequence() -> None:
    session = _session(timeout_s=0.03)
    session.start()
    try:
        with MockPhoneSender(
            destination=session.bound_address,
            session_id=SESSION_ID,
            credential=CREDENTIAL,
        ) as first_phone:
            first_phone.send(event="SESSION_STARTED", position_m=[0.01, 0.0, 0.0])
            _wait_until(lambda: session.metrics().snapshots_published == 1)

        _wait_until(session.is_timed_out, timeout_s=1.0)
        with MockPhoneSender(
            destination=session.bound_address,
            session_id=SESSION_ID,
            credential=CREDENTIAL,
        ) as reconnected_phone:
            reconnected_phone.send(event="POSE", position_m=[9.0, 0.0, 0.0])
            reconnected_phone.send(event="SESSION_STARTED", position_m=[0.02, 0.0, 0.0])
            _wait_until(lambda: session.metrics().datagrams_received == 3)

        latest = session.latest_command()
        assert latest is not None
        assert latest.packet_seq == 1
        assert latest.event.value == "SESSION_STARTED"
        assert latest.position_m.tolist() == [0.02, 0.0, 0.0]
        assert session.metrics().stale_packets == 1
        assert session.metrics().snapshots_published == 2
    finally:
        session.stop()


def test_udp_rejects_replayed_session_started_after_timeout() -> None:
    session = _session(timeout_s=0.03)
    session.start()
    raw = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    first = build_control_payload(
        session_id=SESSION_ID,
        packet_seq=0,
        pose_seq=0,
        source_timestamp_ns=100,
        position_m=[0.0, 0.0, 0.0],
        orientation_xyzw=[0.0, 0.0, 0.0, 1.0],
        gripper=0.0,
        event="SESSION_STARTED",
    )
    try:
        datagram = encode_authenticated(first, CREDENTIAL)
        raw.sendto(datagram, session.bound_address)
        _wait_until(lambda: session.metrics().snapshots_published == 1)
        _wait_until(session.is_timed_out, timeout_s=1.0)

        raw.sendto(datagram, session.bound_address)
        fresh = dict(first)
        fresh["source_timestamp_ns"] = 101
        raw.sendto(encode_authenticated(fresh, CREDENTIAL), session.bound_address)
        _wait_until(lambda: session.metrics().datagrams_received == 3)

        assert session.metrics().stale_packets == 1
        assert session.metrics().snapshots_published == 2
        assert session.latest_command().source_timestamp_ns == 101
    finally:
        raw.close()
        session.stop()
