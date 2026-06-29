from __future__ import annotations

import math
import threading

import numpy as np

from teleop_algo.phone_state import TeleopTarget


def _read_xyz(obj) -> np.ndarray | None:
    if not isinstance(obj, dict):
        return None
    if obj.get("x") is None or obj.get("y") is None or obj.get("z") is None:
        return None
    return np.array([obj["x"], obj["y"], obj["z"]], dtype=np.float64)


def _read_quat(obj) -> np.ndarray | None:
    if not isinstance(obj, dict):
        return None
    if any(obj.get(k) is None for k in ("x", "y", "z", "w")):
        return None
    return np.array([obj["x"], obj["y"], obj["z"], obj["w"]], dtype=np.float64)


def _quat_to_matrix(q: np.ndarray) -> np.ndarray:
    """WebXR quaternion [x, y, z, w] -> 3x3 rotation matrix."""
    x, y, z, w = q
    n = x * x + y * y + z * z + w * w
    if n < 1e-12:
        return np.eye(3, dtype=np.float64)
    s = 2.0 / n
    return np.array(
        [
            [1.0 - s * (y * y + z * z), s * (x * y - z * w), s * (x * z + y * w)],
            [s * (x * y + z * w), 1.0 - s * (x * x + z * z), s * (y * z - x * w)],
            [s * (x * z - y * w), s * (y * z + x * w), 1.0 - s * (x * x + y * y)],
        ],
        dtype=np.float64,
    )


def _scale_rotation(R: np.ndarray, s: float) -> np.ndarray:
    """Scale the magnitude of a rotation by ``s`` (via axis-angle)."""
    angle = math.acos(float(np.clip((np.trace(R) - 1.0) / 2.0, -1.0, 1.0)))
    if angle < 1e-8:
        return np.eye(3, dtype=np.float64)
    axis = np.array([R[2, 1] - R[1, 2], R[0, 2] - R[2, 0], R[1, 0] - R[0, 1]], dtype=np.float64)
    axis = axis / (2.0 * math.sin(angle))
    new_angle = angle * s
    K = np.array(
        [[0.0, -axis[2], axis[1]], [axis[2], 0.0, -axis[0]], [-axis[1], axis[0], 0.0]],
        dtype=np.float64,
    )
    return np.eye(3) + math.sin(new_angle) * K + (1.0 - math.cos(new_angle)) * (K @ K)


class WebXRTeleopState:
    """Thread-safe state for WebXR (ARCore) 6DOF pose teleoperation.

    Unlike the iOS accelerometer path, the phone reports an absolute tracked
    pose (position + orientation). The EE target is driven by the *delta* of
    that pose relative to an engage-time reference, so there is no integration
    and no drift. Exposes the same interface as ``PhoneTeleopState`` so the
    controller and web server are unchanged.
    """

    def __init__(self, config):
        self.config = config
        self._lock = threading.Lock()

        self._latest_pos: np.ndarray | None = None
        self._latest_quat: np.ndarray | None = None

        self._pos0: np.ndarray | None = None
        self._rot0_xr: np.ndarray | None = None
        self._ee_pos0: np.ndarray | None = None
        self._ee_rot0: np.ndarray | None = None
        self._target_pos: np.ndarray | None = None
        self._target_rot: np.ndarray | None = None

        self._calibrated = False
        self._engaged = False
        self._was_engaged = False
        self._calibration_requested = False
        self._packet_count = 0

    def ingest_packet(self, packet: dict) -> None:
        pos = _read_xyz(packet.get("pos"))
        quat = _read_quat(packet.get("quat"))
        engage = bool(packet.get("enable", True))

        with self._lock:
            self._packet_count += 1
            if pos is not None:
                self._latest_pos = pos
            if quat is not None:
                self._latest_quat = quat

            if packet.get("zero", False):
                self._calibration_requested = True
                return

            if not self._calibrated:
                return

            self._update_engage_locked(engage)
            if not self._engaged:
                return
            if pos is not None and quat is not None:
                self._update_target_locked(pos, quat)

    def request_calibration(self) -> None:
        with self._lock:
            self._calibration_requested = True

    def consume_calibration_request(self) -> bool:
        with self._lock:
            if not self._calibration_requested:
                return False
            self._calibration_requested = False
            return True

    def calibrate(self, ee_position: np.ndarray, ee_rotation: np.ndarray) -> None:
        with self._lock:
            self._ee_pos0 = np.asarray(ee_position, dtype=np.float64).copy()
            self._ee_rot0 = np.asarray(ee_rotation, dtype=np.float64).copy()
            self._target_pos = self._ee_pos0.copy()
            self._target_rot = self._ee_rot0.copy()
            self._pos0 = None if self._latest_pos is None else self._latest_pos.copy()
            self._rot0_xr = None if self._latest_quat is None else _quat_to_matrix(self._latest_quat)
            self._calibrated = True
            self._engaged = False
            self._was_engaged = False

    def target_pose(self) -> TeleopTarget | None:
        with self._lock:
            if not self._calibrated or self._target_pos is None or self._target_rot is None:
                return None
            return TeleopTarget(
                position=self._target_pos.copy(),
                rotation=self._target_rot.copy(),
                calibrated=True,
            )

    def status(self) -> dict:
        with self._lock:
            return {
                "calibrated": self._calibrated,
                "engaged": self._engaged,
                "packet_count": self._packet_count,
                "target_pos": None if self._target_pos is None else self._target_pos.copy(),
                "tracking": self._latest_pos is not None,
            }

    def _update_engage_locked(self, engage: bool) -> None:
        if engage and not self._was_engaged:
            # rising edge: clutch in. Re-base the pose reference to the current
            # phone pose and continue the EE from where it is, so no jump.
            if self._latest_pos is not None:
                self._pos0 = self._latest_pos.copy()
            if self._latest_quat is not None:
                self._rot0_xr = _quat_to_matrix(self._latest_quat)
            if self._target_pos is not None:
                self._ee_pos0 = self._target_pos.copy()
            if self._target_rot is not None:
                self._ee_rot0 = self._target_rot.copy()
        self._engaged = engage
        self._was_engaged = engage

    def _update_target_locked(self, pos: np.ndarray, quat: np.ndarray) -> None:
        if self._pos0 is None or self._ee_pos0 is None:
            return

        axis_map = np.asarray(self.config.pos_axis_map, dtype=np.float64)
        scale = np.asarray(self.config.position_scale, dtype=np.float64)

        dp_xr = pos - self._pos0
        dp_robot = (axis_map @ dp_xr) * scale
        target = self._ee_pos0 + dp_robot
        self._target_pos = np.clip(
            target,
            np.asarray(self.config.workspace_min, dtype=np.float64),
            np.asarray(self.config.workspace_max, dtype=np.float64),
        )

        if self._rot0_xr is None or self._ee_rot0 is None:
            return
        r_cur = _quat_to_matrix(quat)
        r_delta_xr = r_cur @ self._rot0_xr.T
        # express the phone's rotation delta in the robot frame (similarity
        # transform with the same axis map; always yields a proper rotation).
        r_delta_robot = axis_map @ r_delta_xr @ axis_map.T
        s = float(self.config.orientation_scale)
        if abs(s - 1.0) > 1e-6:
            r_delta_robot = _scale_rotation(r_delta_robot, s)
        self._target_rot = r_delta_robot @ self._ee_rot0
