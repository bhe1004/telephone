from __future__ import annotations

import json
import subprocess
import sys
import threading
from pathlib import Path

import pytest

import telephone.coordinator.control_plane as control_plane_module
from telephone.coordinator.catalog import build_runtime_catalog
from telephone.coordinator.control_plane import CoordinatorControlPlane
from telephone.coordinator.session_manager import SessionManager, SessionState
from telephone.errors import AuthenticationError, RequestValidationError, SessionStartError
from telephone.protocol.pairing import PairingManager

FIXTURE_ROOT = Path(__file__).resolve().parents[2] / "contracts" / "v1" / "fixtures"


def _request(name: str) -> dict:
    return json.loads((FIXTURE_ROOT / name).read_text(encoding="utf-8"))


def _paired_control_plane() -> tuple[CoordinatorControlPlane, str]:
    control_plane = CoordinatorControlPlane(sessions=SessionManager(), catalog=build_runtime_catalog())
    offer = control_plane.start(endpoint="inprocess://test")
    credential = control_plane.pair_app(
        pairing_session_id=offer.pairing_session_id,
        secret=offer.secret,
        client_id="test-phone",
    )
    control_plane.get_catalog(credential.token)
    return control_plane, credential.token


def test_invalid_request_does_not_claim_runtime_or_stop_control_plane() -> None:
    control_plane, credential = _paired_control_plane()
    try:
        with pytest.raises(RequestValidationError):
            control_plane.start_session(credential, _request("start_session.record.invalid.json"))

        assert control_plane.sessions.snapshot().state is SessionState.IDLE
        assert control_plane.active_snapshot() is None
        assert control_plane.status()["pairing"]["state"] == "PAIRED"
        assert control_plane.events(credential)[-1].event.value == "SESSION_ERROR"
    finally:
        control_plane.stop()


def test_reconnect_authentication_binds_credential_to_original_client_id() -> None:
    control_plane, credential = _paired_control_plane()
    try:
        authenticated = control_plane.authenticate_app(credential, client_id="test-phone")
        assert authenticated.client_id == "test-phone"

        with pytest.raises(AuthenticationError, match="Missing or invalid"):
            control_plane.authenticate_app(credential, client_id="different-phone")
    finally:
        control_plane.stop()


def test_runtime_creation_failure_releases_session_owner(monkeypatch) -> None:
    control_plane, credential = _paired_control_plane()

    def fail_make(**kwargs):
        raise RuntimeError("synthetic model failure")

    monkeypatch.setattr(control_plane_module, "make", fail_make)
    try:
        with pytest.raises(SessionStartError, match="could not start"):
            control_plane.start_session(credential, _request("start_session.teleop.valid.json"))

        assert control_plane.sessions.snapshot().state is SessionState.IDLE
        assert control_plane.active_snapshot() is None
        assert control_plane.events(credential)[-1].detail["code"] == "RUNTIME_START_FAILED"
    finally:
        control_plane.stop()


def test_pairing_and_catalog_do_not_import_mujoco_or_construct_environment() -> None:
    code = """
import sys
from telephone.coordinator.catalog import build_runtime_catalog
from telephone.coordinator.control_plane import CoordinatorControlPlane
from telephone.coordinator.session_manager import SessionManager

control = CoordinatorControlPlane(sessions=SessionManager(), catalog=build_runtime_catalog())
offer = control.start(endpoint='inprocess://test')
credential = control.pair_app(
    pairing_session_id=offer.pairing_session_id,
    secret=offer.secret,
    client_id='test-phone',
)
control.get_catalog(credential.token)
print('mujoco' in sys.modules)
control.stop()
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        check=True,
        capture_output=True,
        text=True,
    )

    assert result.stdout.strip() == "False"


def test_expired_offer_is_rotated_without_restarting_control_plane() -> None:
    now = [100.0]
    pairing = PairingManager(clock=lambda: now[0], offer_ttl_seconds=5)
    control_plane = CoordinatorControlPlane(
        sessions=SessionManager(),
        catalog=build_runtime_catalog(),
        pairing=pairing,
        pairing_watchdog_interval_seconds=60.0,
    )
    first = control_plane.start(endpoint="inprocess://test")
    try:
        now[0] = first.expires_at
        renewed = control_plane.pairing_offer()

        assert renewed.pairing_session_id != first.pairing_session_id
        assert control_plane.status()["pairing"]["state"] == "OFFERED"
    finally:
        control_plane.stop()


def test_expired_credential_closes_active_session_and_allows_repair(monkeypatch) -> None:
    now = [200.0]
    pairing = PairingManager(clock=lambda: now[0], credential_ttl_seconds=10)
    control_plane = CoordinatorControlPlane(
        sessions=SessionManager(),
        catalog=build_runtime_catalog(),
        pairing=pairing,
        pairing_watchdog_interval_seconds=0.01,
    )
    closed = []
    closed_event = threading.Event()

    class FakeEnvironment:
        def reset(self):
            return {}, {}

        def close(self):
            closed.append(True)
            closed_event.set()

    monkeypatch.setattr(control_plane_module, "make", lambda **kwargs: FakeEnvironment())
    offer = control_plane.start(endpoint="inprocess://test")
    credential = control_plane.pair_app(
        pairing_session_id=offer.pairing_session_id,
        secret=offer.secret,
        client_id="first-phone",
    )
    control_plane.get_catalog(credential.token)
    started = control_plane.start_session(credential.token, _request("start_session.teleop.valid.json"))
    try:
        now[0] = credential.expires_at
        assert closed_event.wait(timeout=1.0)

        assert closed == [True]
        assert control_plane.active_snapshot() is None
        assert control_plane.sessions.snapshot().state is SessionState.IDLE
        renewed = control_plane.pairing_offer()
        assert renewed.pairing_session_id != offer.pairing_session_id
        with pytest.raises(AuthenticationError):
            control_plane.events(credential.token)

        repaired = control_plane.pair_app(
            pairing_session_id=renewed.pairing_session_id,
            secret=renewed.secret,
            client_id="second-phone",
        )
        assert control_plane.get_catalog(repaired.token)["type"] == "runtime_catalog"
        assert started.session_id is not None
    finally:
        control_plane.stop()


def test_control_plane_status_is_an_atomic_session_snapshot(monkeypatch) -> None:
    control_plane, credential = _paired_control_plane()
    reset_entered = threading.Event()
    release_reset = threading.Event()
    status: dict = {}

    class BlockingEnvironment:
        def reset(self):
            reset_entered.set()
            assert release_reset.wait(timeout=2.0)
            return {}, {}

        def close(self):
            pass

    monkeypatch.setattr(control_plane_module, "make", lambda **kwargs: BlockingEnvironment())
    starter = threading.Thread(
        target=lambda: control_plane.start_session(
            credential,
            _request("start_session.teleop.valid.json"),
        )
    )
    status_reader = threading.Thread(target=lambda: status.update(control_plane.status()))
    try:
        starter.start()
        assert reset_entered.wait(timeout=2.0)
        status_reader.start()
        release_reset.set()
        starter.join(timeout=2.0)
        status_reader.join(timeout=2.0)

        assert not starter.is_alive()
        assert not status_reader.is_alive()
        assert status["session"]["state"] == "RUNNING"
        assert status["session"]["id"] == status["active_session"]["id"]
    finally:
        release_reset.set()
        starter.join(timeout=2.0)
        status_reader.join(timeout=2.0)
        control_plane.stop()


@pytest.mark.parametrize(
    ("worker_error", "expected_code"),
    [
        (RuntimeError("synthetic worker failure"), "RUNTIME_WORKER_FAILED"),
        (None, "RUNTIME_ENDED_UNEXPECTEDLY"),
    ],
)
def test_poll_cleans_up_failed_or_unexpectedly_ended_runtime(
    monkeypatch, worker_error, expected_code
) -> None:
    control_plane, credential = _paired_control_plane()
    closed = []

    class FakeEnvironment:
        def reset(self):
            return {}, {}

        def close(self):
            closed.append(True)

    class FakeRuntime:
        running = True
        stopped = False
        error = None

        def start(self):
            pass

        def stop(self):
            self.stopped = True
            self.running = False

        def clear_emergency_stop(self):
            pass

        def raise_worker_error(self):
            if self.error is not None:
                raise self.error

        def is_running(self):
            return self.running

        def transport_descriptor(self):
            return {"type": "udp", "port": 12345}

        def status(self):
            return {"runner": {"running": self.running}}

    runtime = FakeRuntime()
    monkeypatch.setattr(control_plane_module, "make", lambda **kwargs: FakeEnvironment())
    control_plane._session_runtime_factory = lambda **kwargs: runtime
    try:
        started = control_plane.start_session(credential, _request("start_session.teleop.valid.json"))
        runtime.error = worker_error
        if worker_error is None:
            runtime.running = False

        control_plane.poll()

        assert control_plane.active_snapshot() is None
        assert control_plane.sessions.snapshot().state is SessionState.IDLE
        assert runtime.stopped is True
        assert closed == [True]
        errors = [
            event
            for event in control_plane.events(credential)
            if event.event.value == "SESSION_ERROR" and event.session_id == started.session_id
        ]
        assert errors[-1].detail["code"] == expected_code
    finally:
        control_plane.stop()
