"""Transport-independent teleoperation session contract."""

from __future__ import annotations

from typing import Protocol

from telephone.protocol.haptic import HapticState
from telephone.protocol.snapshot import TeleopSnapshot


class TeleopSession(Protocol):
    session_id: str

    def start(self) -> None: ...

    def latest_command(self) -> TeleopSnapshot | None: ...

    def send_haptic(self, state: HapticState) -> None: ...

    def next_feedback_sequence(self) -> int: ...

    def is_timed_out(self) -> bool: ...

    def stop(self) -> None: ...

    def clear_emergency_stop(self) -> None: ...

    def raise_worker_error(self) -> None: ...
