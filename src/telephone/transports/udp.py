"""Authenticated latest-value UDP teleoperation transport."""

from __future__ import annotations

import socket
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from threading import Event, RLock, Thread

from telephone.errors import AuthenticationError, ProtocolError, TransportError
from telephone.logging_config import get_logger
from telephone.protocol.haptic import HapticState
from telephone.protocol.snapshot import TeleopEvent, TeleopSnapshot
from telephone.protocol.udp import decode_control_packet, encode_haptic_packet
from telephone.utils.thread_safe_latest import ThreadSafeLatest

LOGGER = get_logger(__name__)
Endpoint = tuple[str, int]


@dataclass(frozen=True)
class UdpSessionConfig:
    bind_host: str = "0.0.0.0"
    bind_port: int = 5555
    packet_timeout_s: float = 0.2
    socket_poll_s: float = 0.02
    max_packet_bytes: int = 4096

    def __post_init__(self) -> None:
        if not isinstance(self.bind_host, str) or not self.bind_host:
            raise ValueError("bind_host must be a non-empty string.")
        if isinstance(self.bind_port, bool) or not 0 <= self.bind_port <= 65535:
            raise ValueError("bind_port must be within [0, 65535].")
        if self.packet_timeout_s <= 0 or self.socket_poll_s <= 0:
            raise ValueError("UDP timeout values must be positive.")
        if self.max_packet_bytes < 512:
            raise ValueError("max_packet_bytes must be at least 512.")


@dataclass(frozen=True)
class UdpSessionMetrics:
    datagrams_received: int
    snapshots_published: int
    malformed_packets: int
    authentication_failures: int
    stale_packets: int
    oversized_packets: int
    feedback_sent: int
    latest_version: int
    packet_age_s: float | None


class UdpTeleopSession:
    def __init__(
        self,
        *,
        session_id: str,
        credential: str,
        config: UdpSessionConfig | None = None,
        clock_ns: Callable[[], int] = time.monotonic_ns,
    ) -> None:
        if not session_id or not credential:
            raise ValueError("session_id and credential must be non-empty.")
        self.session_id = session_id
        self._credential = credential
        self.config = UdpSessionConfig() if config is None else config
        self._clock_ns = clock_ns
        self._lock = RLock()
        self._latest = ThreadSafeLatest[TeleopSnapshot]()
        self._feedback = ThreadSafeLatest[HapticState]()
        self._feedback_version_sent = 0
        self._last_feedback_seq = -1
        self._socket: socket.socket | None = None
        self._thread: Thread | None = None
        self._stop_event = Event()
        self._endpoint: Endpoint | None = None
        self._last_packet_seq: int | None = None
        self._last_pose_seq: int | None = None
        self._last_source_timestamp_ns: int | None = None
        self._last_received_ns: int | None = None
        self._emergency_stop_latched = False
        self._worker_error: BaseException | None = None
        self._datagrams_received = 0
        self._snapshots_published = 0
        self._malformed_packets = 0
        self._authentication_failures = 0
        self._stale_packets = 0
        self._oversized_packets = 0
        self._feedback_sent = 0

    @property
    def running(self) -> bool:
        with self._lock:
            return self._thread is not None

    @property
    def bound_address(self) -> Endpoint:
        with self._lock:
            if self._socket is None:
                raise TransportError("UDP session has not started.")
            host, port = self._socket.getsockname()[:2]
            return str(host), int(port)

    def start(self) -> None:
        with self._lock:
            if self._thread is not None:
                return
            udp_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                udp_socket.bind((self.config.bind_host, self.config.bind_port))
                udp_socket.settimeout(self.config.socket_poll_s)
            except OSError as error:
                udp_socket.close()
                raise TransportError(
                    f"Could not bind UDP teleoperation on {self.config.bind_host}:{self.config.bind_port}."
                ) from error
            self._socket = udp_socket
            self._stop_event.clear()
            self._worker_error = None
            thread = Thread(target=self._receive_loop, name="telephone-udp-receiver", daemon=True)
            self._thread = thread
            thread.start()

    def stop(self) -> None:
        with self._lock:
            thread = self._thread
            udp_socket = self._socket
            self._stop_event.set()
        if udp_socket is not None:
            # The runner publishes a final NONE state before shutdown. Give that
            # latest value one best-effort send while the learned endpoint and
            # socket are still valid.
            self._flush_feedback(udp_socket)
        with self._lock:
            self._thread = None
            self._socket = None
        if udp_socket is not None:
            udp_socket.close()
        if thread is not None:
            thread.join(timeout=3.0)
            if thread.is_alive():
                raise TransportError("UDP receiver did not stop within 3 seconds.")
        with self._lock:
            self._endpoint = None
            self._last_packet_seq = None
            self._last_pose_seq = None
            self._last_source_timestamp_ns = None
            self._last_received_ns = None
            self._emergency_stop_latched = False
            self._latest.clear()
            self._feedback.clear()
            self._last_feedback_seq = -1

    def latest_command(self) -> TeleopSnapshot | None:
        return self._latest.snapshot().value

    def send_haptic(self, state: HapticState) -> None:
        if state.session_id != self.session_id:
            raise TransportError("Haptic feedback belongs to a different session.")
        with self._lock:
            if state.feedback_seq <= self._last_feedback_seq:
                raise TransportError("Haptic feedback sequence must increase monotonically.")
            self._last_feedback_seq = state.feedback_seq
            self._feedback.publish(state)

    def next_feedback_sequence(self) -> int:
        with self._lock:
            return self._last_feedback_seq + 1

    def is_timed_out(self) -> bool:
        with self._lock:
            last_received_ns = self._last_received_ns
        if last_received_ns is None:
            return True
        return (self._clock_ns() - last_received_ns) / 1e9 > self.config.packet_timeout_s

    def packet_age_s(self) -> float | None:
        with self._lock:
            last_received_ns = self._last_received_ns
        if last_received_ns is None:
            return None
        return max(0.0, (self._clock_ns() - last_received_ns) / 1e9)

    def clear_emergency_stop(self) -> None:
        with self._lock:
            self._emergency_stop_latched = False
            latest = self._latest.snapshot().value
            if latest is not None:
                self._latest.publish(replace(latest, emergency_stop=False))

    def raise_worker_error(self) -> None:
        with self._lock:
            error = self._worker_error
        if error is not None:
            raise TransportError("UDP receiver worker failed.") from error

    def metrics(self) -> UdpSessionMetrics:
        latest = self._latest.snapshot()
        with self._lock:
            return UdpSessionMetrics(
                datagrams_received=self._datagrams_received,
                snapshots_published=self._snapshots_published,
                malformed_packets=self._malformed_packets,
                authentication_failures=self._authentication_failures,
                stale_packets=self._stale_packets,
                oversized_packets=self._oversized_packets,
                feedback_sent=self._feedback_sent,
                latest_version=latest.version,
                packet_age_s=self.packet_age_s(),
            )

    def _receive_loop(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                udp_socket = self._socket
            if udp_socket is None:
                return
            try:
                data, endpoint = udp_socket.recvfrom(self.config.max_packet_bytes + 1)
            except TimeoutError:
                self._flush_feedback(udp_socket)
                continue
            except OSError as error:
                if self._stop_event.is_set():
                    return
                self._set_worker_error(error)
                return

            received_ns = self._clock_ns()
            with self._lock:
                self._datagrams_received += 1
            if len(data) > self.config.max_packet_bytes:
                with self._lock:
                    self._oversized_packets += 1
                continue
            try:
                snapshot = decode_control_packet(
                    data,
                    credential=self._credential,
                    expected_session_id=self.session_id,
                    received_timestamp_ns=received_ns,
                )
            except AuthenticationError:
                with self._lock:
                    self._authentication_failures += 1
                continue
            except ProtocolError:
                with self._lock:
                    self._malformed_packets += 1
                continue
            self._publish_if_fresh(snapshot, (str(endpoint[0]), int(endpoint[1])))
            self._flush_feedback(udp_socket)

    def _publish_if_fresh(self, snapshot: TeleopSnapshot, endpoint: Endpoint) -> None:
        with self._lock:
            timed_out = (
                self._last_received_ns is not None
                and (snapshot.received_timestamp_ns - self._last_received_ns) / 1e9
                > self.config.packet_timeout_s
            )
            reset_sequence = snapshot.event is TeleopEvent.SESSION_STARTED and (
                self._last_packet_seq is None or timed_out
            )
            if self._last_packet_seq is None and snapshot.event is not TeleopEvent.SESSION_STARTED:
                self._stale_packets += 1
                return
            if timed_out and snapshot.event is not TeleopEvent.SESSION_STARTED:
                self._stale_packets += 1
                return
            if snapshot.event is TeleopEvent.SESSION_STARTED and not reset_sequence:
                self._stale_packets += 1
                return
            if (
                reset_sequence
                and self._last_source_timestamp_ns is not None
                and snapshot.source_timestamp_ns is not None
                and snapshot.source_timestamp_ns <= self._last_source_timestamp_ns
            ):
                self._stale_packets += 1
                return
            if not reset_sequence and (
                self._last_packet_seq is not None and snapshot.packet_seq <= self._last_packet_seq
            ):
                self._stale_packets += 1
                return
            if (
                not reset_sequence
                and self._last_pose_seq is not None
                and snapshot.pose_seq < self._last_pose_seq
            ):
                self._stale_packets += 1
                return
            if snapshot.emergency_stop or snapshot.event is TeleopEvent.EMERGENCY_STOP:
                self._emergency_stop_latched = True
            if self._emergency_stop_latched and not snapshot.emergency_stop:
                snapshot = replace(snapshot, emergency_stop=True)
            self._last_packet_seq = snapshot.packet_seq
            self._last_pose_seq = snapshot.pose_seq
            if snapshot.source_timestamp_ns is not None:
                self._last_source_timestamp_ns = max(
                    snapshot.source_timestamp_ns,
                    self._last_source_timestamp_ns or 0,
                )
            self._last_received_ns = snapshot.received_timestamp_ns
            self._endpoint = endpoint
            self._snapshots_published += 1
            self._latest.publish(snapshot)

    def _flush_feedback(self, udp_socket: socket.socket) -> None:
        latest = self._feedback.snapshot()
        with self._lock:
            endpoint = self._endpoint
            already_sent = latest.version == self._feedback_version_sent
        if latest.value is None or endpoint is None or already_sent:
            return
        try:
            udp_socket.sendto(encode_haptic_packet(latest.value, self._credential), endpoint)
        except OSError as error:
            if not self._stop_event.is_set():
                LOGGER.warning("Could not send UDP haptic feedback: %s", error)
            return
        with self._lock:
            self._feedback_version_sent = latest.version
            self._feedback_sent += 1

    def _set_worker_error(self, error: BaseException) -> None:
        with self._lock:
            self._worker_error = error

    def __enter__(self) -> UdpTeleopSession:
        self.start()
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.stop()
