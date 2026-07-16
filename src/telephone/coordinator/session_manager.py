"""Single-active-session lifecycle foundation."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from threading import RLock

from telephone.errors import LifecycleError, SessionBusyError


class SessionState(str, Enum):
    IDLE = "IDLE"
    STARTING = "STARTING"
    RUNNING = "RUNNING"
    FINISHING = "FINISHING"


@dataclass(frozen=True)
class SessionSnapshot:
    state: SessionState
    session_id: str | None


class SessionManager:
    """Tracks ownership without importing environments or transports."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._state = SessionState.IDLE
        self._session_id: str | None = None

    def snapshot(self) -> SessionSnapshot:
        with self._lock:
            return SessionSnapshot(state=self._state, session_id=self._session_id)

    def begin(self, session_id: str) -> None:
        if not isinstance(session_id, str) or not session_id.strip():
            raise LifecycleError("session_id must be a non-empty string")
        with self._lock:
            if self._state is not SessionState.IDLE:
                raise SessionBusyError(
                    f"Session {self._session_id!r} already owns the runtime.",
                    hint="Finish the active session before starting another one.",
                )
            self._session_id = session_id
            self._state = SessionState.STARTING

    def mark_running(self, session_id: str) -> None:
        with self._lock:
            self._expect(session_id, SessionState.STARTING)
            self._state = SessionState.RUNNING

    def begin_finish(self, session_id: str) -> None:
        with self._lock:
            if self._state is SessionState.FINISHING and self._session_id == session_id:
                return
            self._expect(session_id, SessionState.STARTING, SessionState.RUNNING)
            self._state = SessionState.FINISHING

    def finish(self, session_id: str) -> None:
        with self._lock:
            if self._state is SessionState.IDLE and self._session_id is None:
                return
            self._expect(session_id, SessionState.FINISHING)
            self._session_id = None
            self._state = SessionState.IDLE

    def abort(self, session_id: str) -> None:
        with self._lock:
            if self._state is SessionState.IDLE and self._session_id is None:
                return
            if self._session_id != session_id:
                raise LifecycleError(
                    f"Session {session_id!r} does not own the runtime; active={self._session_id!r}."
                )
            self._session_id = None
            self._state = SessionState.IDLE

    def abort_active(self) -> SessionSnapshot:
        """Atomically release the active session during runtime shutdown."""
        with self._lock:
            previous = SessionSnapshot(state=self._state, session_id=self._session_id)
            self._session_id = None
            self._state = SessionState.IDLE
            return previous

    def _expect(self, session_id: str, *states: SessionState) -> None:
        if self._session_id != session_id or self._state not in states:
            expected = ", ".join(state.value for state in states)
            raise LifecycleError(
                f"Invalid session transition for {session_id!r}: "
                f"state={self._state.value}, expected={expected}."
            )
