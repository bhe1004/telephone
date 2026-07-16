"""Bounded latest-value handoff for network and simulation threads."""

from __future__ import annotations

from dataclasses import dataclass
from threading import Lock
from typing import Generic, TypeVar

T = TypeVar("T")


@dataclass(frozen=True)
class LatestSnapshot(Generic[T]):
    value: T | None
    version: int


class ThreadSafeLatest(Generic[T]):
    """Stores exactly one value; publishing replaces rather than queues."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._value: T | None = None
        self._version = 0

    def publish(self, value: T) -> int:
        with self._lock:
            self._value = value
            self._version += 1
            return self._version

    def snapshot(self) -> LatestSnapshot[T]:
        with self._lock:
            return LatestSnapshot(self._value, self._version)

    def clear(self) -> None:
        with self._lock:
            self._value = None
            self._version += 1
