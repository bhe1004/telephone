from __future__ import annotations

import math
import threading
from dataclasses import dataclass

import numpy as np

GRAVITY = 9.80665


@dataclass(frozen=True)
class TeleopTarget:
    position: np.ndarray
    rotation: np.ndarray
    calibrated: bool


def _angle_diff_deg(a: float, b: float) -> float:
    return (a - b + 180.0) % 360.0 - 180.0


def _deadband_vec(x: np.ndarray, threshold: float) -> np.ndarray:
    y = np.zeros_like(x)
    for i, value in enumerate(x):
        if abs(value) > threshold:
            y[i] = value - threshold * np.sign(value)
    return y


def _rot_x(angle: float) -> np.ndarray:
    c = math.cos(angle)
    s = math.sin(angle)
    return np.array([[1.0, 0.0, 0.0], [0.0, c, -s], [0.0, s, c]], dtype=np.float64)


def _rot_y(angle: float) -> np.ndarray:
    c = math.cos(angle)
    s = math.sin(angle)
    return np.array([[c, 0.0, s], [0.0, 1.0, 0.0], [-s, 0.0, c]], dtype=np.float64)


def _rot_z(angle: float) -> np.ndarray:
    c = math.cos(angle)
    s = math.sin(angle)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)


def _rpy_xyz_to_matrix(rpy: np.ndarray) -> np.ndarray:
    return _rot_z(float(rpy[2])) @ _rot_y(float(rpy[1])) @ _rot_x(float(rpy[0]))


def _device_orientation_matrix(ori_deg: np.ndarray) -> np.ndarray:
    """Body(device)->world(Earth, x=East,y=North,z=Up) rotation per the W3C
    DeviceOrientation convention R = Rz(alpha) Rx(beta) Ry(gamma).

    ``ori_deg`` is laid out as [gamma, beta, alpha] to match ``_read_orientation``.
    """
    gamma = math.radians(float(ori_deg[0]))
    beta = math.radians(float(ori_deg[1]))
    alpha = math.radians(float(ori_deg[2]))
    return _rot_z(alpha) @ _rot_x(beta) @ _rot_y(gamma)


def _read_xyz(obj) -> np.ndarray | None:
    if not isinstance(obj, dict):
        return None
    if obj.get("x") is None or obj.get("y") is None or obj.get("z") is None:
        return None
    return np.array([obj["x"], obj["y"], obj["z"]], dtype=np.float64)


def _read_orientation(obj) -> np.ndarray | None:
    if not isinstance(obj, dict):
        return None
    if obj.get("alpha") is None or obj.get("beta") is None or obj.get("gamma") is None:
        return None
    return np.array([obj["gamma"], obj["beta"], obj["alpha"]], dtype=np.float64)


def _read_gyro(obj) -> np.ndarray | None:
    """Angular velocity (deg/s) from devicemotion rotationRate."""
    if not isinstance(obj, dict):
        return None
    if obj.get("alpha") is None or obj.get("beta") is None or obj.get("gamma") is None:
        return None
    return np.array([obj["alpha"], obj["beta"], obj["gamma"]], dtype=np.float64)


class PhoneTeleopState:
    """Thread-safe phone sensor state and calibrated EE target pose.

    Position is driven by *velocity control*: the phone's linear acceleration
    is rotated into a fixed (gravity-aligned) frame, integrated once into a
    leaky velocity, and that velocity moves the EE target. Drift is bounded by
    a zero-velocity update (ZUPT), an engage clutch, and gating translation off
    while the phone is being rotated. Orientation drives EE rotation absolutely.
    """

    def __init__(self, config):
        self.config = config
        self._lock = threading.Lock()

        self._latest_acc: np.ndarray | None = None
        self._acc_source: str | None = None
        self._latest_ori: np.ndarray | None = None
        self._latest_gyro: np.ndarray | None = None

        self._acc_filt = np.zeros(3, dtype=np.float64)
        self._bias_world = np.zeros(3, dtype=np.float64)
        self._vel = np.zeros(3, dtype=np.float64)
        self._still_count = 0
        self._settle_remaining = 0.0
        self._last_packet_t: float | None = None

        self._ori0: np.ndarray | None = None
        self._yaw0: float = 0.0
        self._ee_rot0: np.ndarray | None = None
        self._target_pos: np.ndarray | None = None
        self._target_rot: np.ndarray | None = None

        self._calibrated = False
        self._engaged = False
        self._was_engaged = False
        self._calibration_requested = False
        self._packet_count = 0

    def ingest_packet(self, packet: dict) -> None:
        acc = _read_xyz(packet.get("accel"))
        acc_source = "accel" if acc is not None else None
        if acc is None and bool(self.config.use_accel_g_fallback):
            acc = _read_xyz(packet.get("accel_g"))
            acc_source = "accel_g" if acc is not None else None
        ori = _read_orientation(packet.get("orient"))
        gyro = _read_gyro(packet.get("gyro"))
        engage = bool(packet.get("enable", True))

        with self._lock:
            self._packet_count += 1
            if acc is not None:
                self._latest_acc = acc
                self._acc_source = acc_source
            if ori is not None:
                self._latest_ori = ori
            if gyro is not None:
                self._latest_gyro = gyro

            if packet.get("zero", False):
                self._calibration_requested = True
                self._last_packet_t = self._packet_time(packet)
                return

            if not self._calibrated:
                self._last_packet_t = self._packet_time(packet)
                return

            self._update_engage_locked(engage)

            dt = self._packet_dt_locked(packet)
            if not self._engaged:
                return
            if acc is not None:
                self._update_position_target_locked(acc, dt)
            if ori is not None:
                self._update_rotation_target_locked(ori)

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
            self._acc_filt[:] = 0.0
            self._bias_world[:] = 0.0
            self._vel[:] = 0.0
            self._still_count = 0
            self._settle_remaining = 0.0
            self._ori0 = None
            self._yaw0 = 0.0
            self._ee_rot0 = np.asarray(ee_rotation, dtype=np.float64).copy()
            self._target_pos = np.asarray(ee_position, dtype=np.float64).copy()
            self._target_rot = self._ee_rot0.copy()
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
                "vel": self._vel.copy(),
                "acc_source": self._acc_source,
            }

    def _packet_time(self, packet: dict) -> float | None:
        try:
            return float(packet["t"])
        except (KeyError, TypeError, ValueError):
            return None

    def _packet_dt_locked(self, packet: dict) -> float:
        t = self._packet_time(packet)
        if t is None or self._last_packet_t is None:
            self._last_packet_t = t
            return 1.0 / 60.0
        dt = float(np.clip(t - self._last_packet_t, 0.0, 0.05))
        self._last_packet_t = t
        return dt

    def _update_engage_locked(self, engage: bool) -> None:
        if engage and not self._was_engaged:
            # rising edge: clutch in. Freeze velocity, re-zero references so the
            # robot resumes from its current pose without jumping. Start a short
            # settle window so the press jolt / residual hand motion at the
            # moment of engage does not get integrated into the command.
            self._vel[:] = 0.0
            self._acc_filt[:] = self._latest_acc.copy() if self._latest_acc is not None else np.zeros(3)
            self._still_count = 0
            self._settle_remaining = float(self.config.engage_settle_time)
            if self._latest_ori is not None:
                self._ori0 = self._latest_ori.copy()
                self._yaw0 = math.radians(float(self._latest_ori[2]))
            if self._target_rot is not None:
                self._ee_rot0 = self._target_rot.copy()
        elif (not engage) and self._was_engaged:
            # falling edge: clutch out. Stop the robot where it is.
            self._vel[:] = 0.0
        self._engaged = engage
        self._was_engaged = engage

    def _gyro_norm_locked(self) -> float:
        if self._latest_gyro is None:
            return 0.0
        return float(np.linalg.norm(self._latest_gyro))

    def _update_position_target_locked(self, acc: np.ndarray, dt: float) -> None:
        if self._target_pos is None or self._ori0 is None or self._latest_ori is None:
            return

        alpha = float(self.config.accel_filter_alpha)
        self._acc_filt = (1.0 - alpha) * self._acc_filt + alpha * acc

        # Rotate the filtered acceleration into the world (Earth) frame FIRST, so
        # that bias is estimated and removed in the world frame. The residual of
        # iOS gravity removal is constant along world -z regardless of how the
        # phone is tilted; cancelling it here (not in body frame) stops it from
        # leaking into a runaway downward velocity.
        r_bw = _device_orientation_matrix(self._latest_ori)
        a_world_raw = r_bw @ self._acc_filt
        if self._acc_source == "accel_g":
            a_world_raw = a_world_raw - np.array([0.0, 0.0, GRAVITY], dtype=np.float64)

        # Settle window right after engage: don't integrate, just re-baseline the
        # world-frame bias to the current (assumed near-still) reading and hold
        # velocity at zero. Absorbs the button-press jolt / leftover hand motion.
        if self._settle_remaining > 0.0:
            self._settle_remaining -= dt
            self._bias_world = 0.8 * self._bias_world + 0.2 * a_world_raw
            self._vel[:] = 0.0
            return

        gyro_norm = self._gyro_norm_locked()
        a_world_dyn = a_world_raw - self._bias_world
        is_still = (
            np.linalg.norm(a_world_dyn) < float(self.config.zupt_accel_thresh)
            and gyro_norm < float(self.config.zupt_gyro_thresh)
        )
        if is_still:
            self._still_count += 1
            bias_alpha = float(self.config.bias_adapt_alpha)
            self._bias_world = (1.0 - bias_alpha) * self._bias_world + bias_alpha * a_world_raw
        else:
            self._still_count = 0

        # Zero-velocity update: clamp drift whenever the phone is at rest.
        if self._still_count >= int(self.config.zupt_count):
            self._vel[:] = 0.0
            return

        a_cmd_world = _deadband_vec(a_world_dyn, float(self.config.accel_deadband))

        # While the phone is being rotated (orientation command), suppress
        # translation: rotation injects spurious linear acceleration.
        rotating = gyro_norm > float(self.config.rot_gate_thresh)

        # Yaw-align so "forward at calibration" maps to the same robot axis, then
        # map the Earth frame into the robot base frame.
        a_aligned = _rot_z(-self._yaw0) @ a_cmd_world
        a_robot = np.asarray(self.config.world_to_robot, dtype=np.float64) @ a_aligned

        leak = float(self.config.vel_leak)
        if rotating:
            # decay only; do not accumulate command velocity
            self._vel *= max(0.0, 1.0 - leak * dt)
            return

        self._vel += a_robot * dt
        self._vel *= max(0.0, 1.0 - leak * dt)
        v_max = float(self.config.v_max)
        speed = float(np.linalg.norm(self._vel))
        if speed > v_max:
            self._vel *= v_max / speed

        dp = float(self.config.vel_gain) * self._vel * dt
        dp = np.clip(dp, -float(self.config.dp_max), float(self.config.dp_max))

        self._target_pos += dp
        self._target_pos = np.clip(
            self._target_pos,
            np.asarray(self.config.workspace_min, dtype=np.float64),
            np.asarray(self.config.workspace_max, dtype=np.float64),
        )

    def _update_rotation_target_locked(self, ori: np.ndarray) -> None:
        if self._ee_rot0 is None:
            return
        if self._ori0 is None:
            self._ori0 = ori.copy()

        dori_deg = np.array(
            [
                _angle_diff_deg(ori[0], self._ori0[0]),
                _angle_diff_deg(ori[1], self._ori0[1]),
                _angle_diff_deg(ori[2], self._ori0[2]),
            ],
            dtype=np.float64,
        )
        dori_deg = np.clip(
            dori_deg,
            -np.asarray(self.config.max_angle_deg, dtype=np.float64),
            np.asarray(self.config.max_angle_deg, dtype=np.float64),
        )
        dori_rad = np.deg2rad(dori_deg) * np.asarray(self.config.orientation_scale, dtype=np.float64)
        self._target_rot = self._ee_rot0 @ _rpy_xyz_to_matrix(dori_rad)
