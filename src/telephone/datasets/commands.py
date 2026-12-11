"""Reliable episode lifecycle commands for recording runtimes."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from threading import Event, RLock

from telephone.errors import RecordingError


class RecordingCommand(str, Enum):
    START_EPISODE = "START_EPISODE"
    FINISH_EPISODE = "FINISH_EPISODE"
    SAVE_EPISODE = "SAVE_EPISODE"
    RETRY_EPISODE = "RETRY_EPISODE"
    DISCARD_EPISODE = "DISCARD_EPISODE"


@dataclass(frozen=True)
class RecordingCommandResult:
    command: RecordingCommand
    accepted: bool
    state: str
    frames: int
    completed_episodes: int
    target_episodes: int
    success: bool
    error: str | None


@dataclass
class RecordingCommandCompletion:
    _done: Event = field(default_factory=Event)
    _lock: RLock = field(default_factory=RLock)
    _result: RecordingCommandResult | None = None

    def resolve(self, result: RecordingCommandResult) -> None:
        with self._lock:
            if self._done.is_set():
                return
            self._result = result
            self._done.set()

    def wait(self, timeout_s: float) -> RecordingCommandResult:
        if not self._done.wait(timeout_s):
            raise RecordingError(
                "Recording command execution timed out.",
                hint="Keep the app connected and retry the identical native command sequence.",
            )
        with self._lock:
            result = self._result
        if result is None:  # pragma: no cover - Event publication guarantees the result
            raise RuntimeError("Recording command completed without a result.")
        return result


@dataclass(frozen=True)
class RecordingCommandRequest:
    command: RecordingCommand
    client_id: str | None = None
    command_seq: int | None = None
    duplicate: bool = False
    completion: RecordingCommandCompletion | None = None
