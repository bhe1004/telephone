"""Reliable episode lifecycle commands for recording runtimes."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class RecordingCommand(str, Enum):
    START_EPISODE = "START_EPISODE"
    FINISH_EPISODE = "FINISH_EPISODE"
    SAVE_EPISODE = "SAVE_EPISODE"
    RETRY_EPISODE = "RETRY_EPISODE"
    DISCARD_EPISODE = "DISCARD_EPISODE"


@dataclass(frozen=True)
class RecordingCommandRequest:
    command: RecordingCommand
    client_id: str | None = None
    command_seq: int | None = None
    duplicate: bool = False
