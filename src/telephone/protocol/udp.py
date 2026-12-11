"""Canonical HMAC-authenticated UDP wire messages."""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import struct
from typing import Any

import numpy as np

from telephone.errors import AuthenticationError, ProtocolError
from telephone.protocol.constants import PROTOCOL_VERSION
from telephone.protocol.haptic import HapticState
from telephone.protocol.snapshot import TeleopEvent, TeleopSnapshot, TrackingState

UDP_CONTROL_TYPE = "udp_control"
UDP_FEEDBACK_TYPE = "udp_haptic"
AUTH_TAG_BYTES = 32
MAX_WIRE_INTEGER = (1 << 63) - 1
CONTROL_FIELDS = frozenset(
    {
        "type",
        "protocol_version",
        "packet_seq",
        "pose_seq",
        "source_timestamp_ns",
        "session_id",
        "session_active",
        "clutch",
        "emergency_stop",
        "position_m",
        "orientation_xyzw",
        "gripper",
        "tracking_state",
        "event",
        "auth_tag",
    }
)
HAPTIC_FIELDS = frozenset(
    {
        "type",
        "protocol_version",
        "session_id",
        "feedback_seq",
        "source_timestamp_ns",
        "mode",
        "intensity",
        "ttl_ms",
        "auth_tag",
    }
)


def _pack_u64(value: Any, name: str) -> bytes:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_WIRE_INTEGER:
        raise ValueError(f"{name} must be a signed 64-bit non-negative integer.")
    return struct.pack(">Q", value)


def _pack_optional_u64(value: Any, name: str) -> bytes:
    return b"\x00" if value is None else b"\x01" + _pack_u64(value, name)


def _pack_bool(value: Any, name: str) -> bytes:
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be a boolean.")
    return b"\x01" if value else b"\x00"


def _pack_string(value: Any, name: str) -> bytes:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string.")
    encoded = value.encode("utf-8")
    return struct.pack(">I", len(encoded)) + encoded


def _pack_float64(value: Any, name: str) -> bytes:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be numeric.")
    numeric = float(value)
    if not math.isfinite(numeric):
        raise ValueError(f"{name} must be finite.")
    if numeric == 0.0:
        numeric = 0.0  # Normalize negative zero across app implementations.
    return struct.pack(">d", numeric)


def _pack_vector(payload: dict[str, Any], name: str, length: int) -> bytes:
    value = payload.get(name)
    if not isinstance(value, list) or len(value) != length:
        raise ValueError(f"{name} must be an array of length {length}.")
    return b"".join(_pack_float64(item, f"{name}[{index}]") for index, item in enumerate(value))


def _authentication_preimage(payload: dict[str, Any]) -> bytes:
    message_type = payload.get("type")
    if message_type == UDP_CONTROL_TYPE:
        return b"".join(
            (
                b"telephone-udp-control-v1\x00",
                _pack_u64(payload.get("protocol_version"), "protocol_version"),
                _pack_u64(payload.get("packet_seq"), "packet_seq"),
                _pack_u64(payload.get("pose_seq"), "pose_seq"),
                _pack_optional_u64(payload.get("source_timestamp_ns"), "source_timestamp_ns"),
                _pack_string(payload.get("session_id"), "session_id"),
                _pack_bool(payload.get("session_active"), "session_active"),
                _pack_bool(payload.get("clutch"), "clutch"),
                _pack_bool(payload.get("emergency_stop"), "emergency_stop"),
                _pack_vector(payload, "position_m", 3),
                _pack_vector(payload, "orientation_xyzw", 4),
                _pack_float64(payload.get("gripper"), "gripper"),
                _pack_string(payload.get("tracking_state"), "tracking_state"),
                _pack_string(payload.get("event"), "event"),
            )
        )
    if message_type == UDP_FEEDBACK_TYPE:
        return b"".join(
            (
                b"telephone-udp-haptic-v1\x00",
                _pack_u64(payload.get("protocol_version"), "protocol_version"),
                _pack_string(payload.get("session_id"), "session_id"),
                _pack_u64(payload.get("feedback_seq"), "feedback_seq"),
                _pack_u64(payload.get("source_timestamp_ns"), "source_timestamp_ns"),
                _pack_string(payload.get("mode"), "mode"),
                _pack_float64(payload.get("intensity"), "intensity"),
                _pack_u64(payload.get("ttl_ms"), "ttl_ms"),
            )
        )
    raise ValueError("Authenticated UDP payload has an unsupported type.")


def authentication_preimage(payload: dict[str, Any]) -> bytes:
    """Return the protocol-v1 typed HMAC preimage for cross-language tests."""
    return _authentication_preimage(payload)


def _session_key(credential: str, session_id: str) -> bytes:
    if not credential or not session_id:
        raise ValueError("credential and session_id must be non-empty.")
    context = f"telephone-udp-v1:{session_id}".encode()
    return hmac.new(credential.encode(), context, hashlib.sha256).digest()


def sign_payload(payload: dict[str, Any], credential: str) -> str:
    session_id = payload.get("session_id")
    if not isinstance(session_id, str):
        raise ValueError("Authenticated UDP payload requires session_id.")
    return hmac.new(
        _session_key(credential, session_id),
        authentication_preimage(payload),
        hashlib.sha256,
    ).hexdigest()


def attach_auth_tag(payload: dict[str, Any], credential: str) -> dict[str, Any]:
    result = dict(payload)
    result["auth_tag"] = sign_payload(result, credential)
    return result


def encode_authenticated(payload: dict[str, Any], credential: str) -> bytes:
    signed = attach_auth_tag(payload, credential)
    return json.dumps(signed, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def verify_auth_tag(payload: dict[str, Any], credential: str) -> None:
    received = payload.get("auth_tag")
    if not isinstance(received, str) or len(received) != AUTH_TAG_BYTES * 2:
        raise AuthenticationError("UDP packet has a missing or malformed authentication tag.")
    expected = sign_payload(payload, credential)
    if not hmac.compare_digest(received, expected):
        raise AuthenticationError("UDP packet authentication failed.")


def _integer(payload: dict[str, Any], key: str, *, nullable: bool = False) -> int | None:
    value = payload.get(key)
    if nullable and value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0 or value > MAX_WIRE_INTEGER:
        suffix = " or null" if nullable else ""
        raise ProtocolError(f"{key} must be a signed 64-bit non-negative integer{suffix}.")
    return value


def _boolean(payload: dict[str, Any], key: str) -> bool:
    value = payload.get(key)
    if not isinstance(value, bool):
        raise ProtocolError(f"{key} must be a boolean.")
    return value


def _vector(payload: dict[str, Any], key: str, length: int) -> np.ndarray:
    value = payload.get(key)
    if not isinstance(value, list) or len(value) != length:
        raise ProtocolError(f"{key} must be an array of length {length}.")
    if any(isinstance(item, bool) or not isinstance(item, (int, float)) for item in value):
        raise ProtocolError(f"{key} must contain only numbers.")
    result = np.asarray(value, dtype=np.float64)
    if not np.all(np.isfinite(result)):
        raise ProtocolError(f"{key} must contain only finite numbers.")
    return result


def decode_control_packet(
    data: bytes,
    *,
    credential: str,
    expected_session_id: str,
    received_timestamp_ns: int,
) -> TeleopSnapshot:
    try:
        decoded = data.decode("utf-8")
        payload = json.loads(decoded)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ProtocolError("UDP control packet must be a UTF-8 JSON object.") from error
    if not isinstance(payload, dict):
        raise ProtocolError("UDP control packet must be a JSON object.")
    unknown = set(payload) - CONTROL_FIELDS
    missing = CONTROL_FIELDS - set(payload)
    if unknown or missing:
        raise ProtocolError(
            f"UDP control fields mismatch; missing={sorted(missing)}, unknown={sorted(unknown)}."
        )
    if payload.get("type") != UDP_CONTROL_TYPE:
        raise ProtocolError(f"type must be {UDP_CONTROL_TYPE!r}.")
    if payload.get("protocol_version") != PROTOCOL_VERSION:
        raise ProtocolError(f"Runtime requires protocol version {PROTOCOL_VERSION}.")
    session_id = payload.get("session_id")
    if session_id != expected_session_id:
        raise AuthenticationError("UDP packet belongs to a different session.")

    packet_seq = _integer(payload, "packet_seq")
    pose_seq = _integer(payload, "pose_seq")
    source_timestamp_ns = _integer(payload, "source_timestamp_ns", nullable=True)
    session_active = _boolean(payload, "session_active")
    clutch = _boolean(payload, "clutch")
    emergency_stop = _boolean(payload, "emergency_stop")
    position = _vector(payload, "position_m", 3)
    quaternion = _vector(payload, "orientation_xyzw", 4)
    gripper = payload.get("gripper")
    if isinstance(gripper, bool) or not isinstance(gripper, (int, float)):
        raise ProtocolError("gripper must be a number within [0, 1].")
    gripper = float(gripper)
    if not math.isfinite(gripper) or not 0.0 <= gripper <= 1.0:
        raise ProtocolError("gripper must be a finite number within [0, 1].")
    try:
        tracking = TrackingState(payload.get("tracking_state"))
        event = TeleopEvent(payload.get("event"))
    except ValueError as error:
        raise ProtocolError("UDP control packet contains an unsupported tracking state or event.") from error
    if event is TeleopEvent.SESSION_STARTED and source_timestamp_ns is None:
        raise ProtocolError("SESSION_STARTED requires source_timestamp_ns.")

    verify_auth_tag(payload, credential)
    try:
        return TeleopSnapshot(
            packet_seq=packet_seq,
            pose_seq=pose_seq,
            received_timestamp_ns=received_timestamp_ns,
            source_timestamp_ns=source_timestamp_ns,
            session_id=session_id,
            session_active=session_active,
            clutch=clutch,
            emergency_stop=emergency_stop,
            position_m=position,
            orientation_xyzw=quaternion,
            gripper=gripper,
            tracking_state=tracking,
            event=event,
        )
    except ValueError as error:
        raise ProtocolError(str(error)) from error


def encode_haptic_packet(state: HapticState, credential: str) -> bytes:
    payload = state.as_payload()
    payload["type"] = UDP_FEEDBACK_TYPE
    return encode_authenticated(payload, credential)


def decode_haptic_packet(
    data: bytes,
    *,
    credential: str,
    expected_session_id: str,
) -> HapticState:
    try:
        decoded = data.decode("utf-8")
        payload = json.loads(decoded)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ProtocolError("UDP haptic packet must be a UTF-8 JSON object.") from error
    if not isinstance(payload, dict):
        raise ProtocolError("UDP haptic packet must be a JSON object.")
    unknown = set(payload) - HAPTIC_FIELDS
    missing = HAPTIC_FIELDS - set(payload)
    if unknown or missing:
        raise ProtocolError(
            f"UDP haptic fields mismatch; missing={sorted(missing)}, unknown={sorted(unknown)}."
        )
    if payload.get("type") != UDP_FEEDBACK_TYPE:
        raise ProtocolError(f"type must be {UDP_FEEDBACK_TYPE!r}.")
    if payload.get("protocol_version") != PROTOCOL_VERSION:
        raise ProtocolError(f"Runtime requires protocol version {PROTOCOL_VERSION}.")
    session_id = payload.get("session_id")
    if session_id != expected_session_id:
        raise AuthenticationError("UDP haptic packet belongs to a different session.")

    feedback_seq = _integer(payload, "feedback_seq")
    source_timestamp_ns = _integer(payload, "source_timestamp_ns")
    ttl_ms = _integer(payload, "ttl_ms")
    mode = payload.get("mode")
    intensity = payload.get("intensity")
    if not isinstance(mode, str):
        raise ProtocolError("UDP haptic mode must be a string.")
    if isinstance(intensity, bool) or not isinstance(intensity, (int, float)):
        raise ProtocolError("UDP haptic intensity must be numeric.")
    numeric_intensity = float(intensity)
    if not math.isfinite(numeric_intensity) or not 0.0 <= numeric_intensity <= 1.0:
        raise ProtocolError("UDP haptic intensity must be finite and within [0, 1].")
    if not isinstance(ttl_ms, int) or not 1 <= ttl_ms <= 1000:
        raise ProtocolError("UDP haptic ttl_ms must be within [1, 1000].")
    verify_auth_tag(payload, credential)
    try:
        return HapticState(
            session_id=session_id,
            feedback_seq=feedback_seq,
            source_timestamp_ns=source_timestamp_ns,
            mode=mode,
            intensity=numeric_intensity,
            ttl_ms=ttl_ms,
        )
    except ValueError as error:
        raise ProtocolError(str(error)) from error


def build_control_payload(
    *,
    session_id: str,
    packet_seq: int,
    pose_seq: int,
    source_timestamp_ns: int | None,
    position_m: list[float],
    orientation_xyzw: list[float],
    gripper: float,
    session_active: bool = True,
    clutch: bool = False,
    emergency_stop: bool = False,
    tracking_state: str = "TRACKING",
    event: str = "POSE",
) -> dict[str, Any]:
    return {
        "type": UDP_CONTROL_TYPE,
        "protocol_version": PROTOCOL_VERSION,
        "packet_seq": packet_seq,
        "pose_seq": pose_seq,
        "source_timestamp_ns": source_timestamp_ns,
        "session_id": session_id,
        "session_active": session_active,
        "clutch": clutch,
        "emergency_stop": emergency_stop,
        "position_m": position_m,
        "orientation_xyzw": orientation_xyzw,
        "gripper": gripper,
        "tracking_state": tracking_state,
        "event": event,
    }
