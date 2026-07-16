"""Camera selection messages used by the temporary WebXR test client."""

from __future__ import annotations

from dataclasses import dataclass

from telephone.envs.base.camera import MAX_CAMERAS
from telephone.errors import ProtocolError
from telephone.protocol.constants import PROTOCOL_VERSION


@dataclass(frozen=True)
class CameraConfigurationRequest:
    camera_ids: tuple[str, ...]
    adjust: bool


def parse_camera_configuration(payload: object) -> CameraConfigurationRequest:
    if not isinstance(payload, dict):
        raise ProtocolError("Camera configuration must be an object.")
    allowed = {"type", "protocol_version", "camera_ids", "adjust"}
    if set(payload) - allowed:
        raise ProtocolError("Camera configuration contains unknown fields.")
    if payload.get("type") != "webxr_camera_config":
        raise ProtocolError("Unsupported camera configuration message type.")
    if payload.get("protocol_version") != PROTOCOL_VERSION:
        raise ProtocolError("Unsupported camera configuration protocol version.")
    camera_ids = payload.get("camera_ids")
    if not isinstance(camera_ids, list) or any(
        not isinstance(camera_id, str) or not camera_id for camera_id in camera_ids
    ):
        raise ProtocolError("camera_ids must be a list of non-empty camera IDs.")
    if len(camera_ids) > MAX_CAMERAS:
        raise ProtocolError(f"At most {MAX_CAMERAS} cameras may be selected.")
    if len(set(camera_ids)) != len(camera_ids):
        raise ProtocolError("camera_ids must not contain duplicates.")
    adjust = payload.get("adjust")
    if not isinstance(adjust, bool):
        raise ProtocolError("adjust must be a boolean.")
    if adjust and not camera_ids:
        raise ProtocolError("Camera adjustment requires at least one selected camera.")
    return CameraConfigurationRequest(camera_ids=tuple(camera_ids), adjust=adjust)
