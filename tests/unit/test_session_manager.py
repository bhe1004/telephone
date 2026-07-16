from __future__ import annotations

import pytest

from telephone.coordinator.session_manager import SessionManager, SessionState
from telephone.errors import LifecycleError, SessionBusyError


def test_session_lifecycle_returns_to_idle() -> None:
    sessions = SessionManager()

    sessions.begin("session-1")
    assert sessions.snapshot().state is SessionState.STARTING
    sessions.mark_running("session-1")
    assert sessions.snapshot().state is SessionState.RUNNING
    sessions.begin_finish("session-1")
    sessions.begin_finish("session-1")
    assert sessions.snapshot().state is SessionState.FINISHING
    sessions.finish("session-1")

    assert sessions.snapshot().state is SessionState.IDLE
    assert sessions.snapshot().session_id is None


def test_only_one_session_can_own_runtime() -> None:
    sessions = SessionManager()
    sessions.begin("owner")

    with pytest.raises(SessionBusyError, match="already owns"):
        sessions.begin("contender")


def test_invalid_owner_cannot_advance_or_abort_session() -> None:
    sessions = SessionManager()
    sessions.begin("owner")

    with pytest.raises(LifecycleError, match="Invalid session transition"):
        sessions.mark_running("other")
    with pytest.raises(LifecycleError, match="does not own"):
        sessions.abort("other")

    sessions.abort("owner")
    assert sessions.snapshot().state is SessionState.IDLE


def test_abort_active_atomically_releases_current_owner() -> None:
    sessions = SessionManager()
    sessions.begin("owner")
    sessions.mark_running("owner")

    previous = sessions.abort_active()

    assert previous.state is SessionState.RUNNING
    assert previous.session_id == "owner"
    assert sessions.snapshot().state is SessionState.IDLE
    assert sessions.snapshot().session_id is None
