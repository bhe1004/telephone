"""Authenticated localhost mock phone used for UDP protocol and rate tests."""

from __future__ import annotations

import socket
import time
from collections.abc import Callable
from typing import Any

from telephone.protocol.udp import build_control_payload, encode_authenticated


class MockPhoneSender:
    def __init__(
        self,
        *,
        destination: tuple[str, int],
        session_id: str,
        credential: str,
    ) -> None:
        self.destination = destination
        self.session_id = session_id
        self.credential = credential
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.packet_seq = 0
        self.pose_seq = 0

    @property
    def local_address(self) -> tuple[str, int]:
        host, port = self.socket.getsockname()[:2]
        return str(host), int(port)

    def send(
        self,
        *,
        position_m: list[float] | None = None,
        orientation_xyzw: list[float] | None = None,
        gripper: float = 0.0,
        clutch: bool = False,
        emergency_stop: bool = False,
        session_active: bool = True,
        tracking_state: str = "TRACKING",
        event: str = "POSE",
        advance_pose: bool = True,
    ) -> None:
        if advance_pose:
            self.pose_seq += 1
        payload = build_control_payload(
            session_id=self.session_id,
            packet_seq=self.packet_seq,
            pose_seq=self.pose_seq,
            source_timestamp_ns=time.monotonic_ns(),
            position_m=[0.0, 0.0, 0.0] if position_m is None else position_m,
            orientation_xyzw=([0.0, 0.0, 0.0, 1.0] if orientation_xyzw is None else orientation_xyzw),
            gripper=gripper,
            session_active=session_active,
            clutch=clutch,
            emergency_stop=emergency_stop,
            tracking_state=tracking_state,
            event=event,
        )
        self.socket.sendto(encode_authenticated(payload, self.credential), self.destination)
        self.packet_seq += 1

    def send_burst(
        self,
        count: int,
        *,
        rate_hz: float = 100.0,
        position: Callable[[int], list[float]] | None = None,
    ) -> None:
        if count <= 0 or rate_hz <= 0:
            raise ValueError("count and rate_hz must be positive.")
        period = 1.0 / rate_hz
        deadline = time.monotonic()
        for index in range(count):
            self.send(
                position_m=[0.0, 0.0, 0.0] if position is None else position(index),
                clutch=index > 0,
                event="SESSION_STARTED" if index == 0 else "POSE",
            )
            deadline += period
            remaining = deadline - time.monotonic()
            if remaining > 0:
                time.sleep(remaining)

    def receive_feedback(self, *, timeout_s: float = 1.0) -> dict[str, Any]:
        import json

        self.socket.settimeout(timeout_s)
        data, _ = self.socket.recvfrom(4096)
        payload = json.loads(data.decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("Feedback must be a JSON object.")
        return payload

    def close(self) -> None:
        self.socket.close()

    def __enter__(self) -> MockPhoneSender:
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()
