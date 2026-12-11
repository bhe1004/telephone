from __future__ import annotations

import threading
import time

import pytest

import telephone.teleop.session as session_module
from telephone.errors import LifecycleError
from telephone.teleop.session import UdpTeleopRuntime


class _Environment:
    def __init__(self) -> None:
        self.configured: list[tuple[str, ...]] = []
        self.resets = 0
        self.transfers = 0
        self.viewer_closed = False

    def camera_ids(self) -> tuple[str, ...]:
        return ("front",)

    def configure_cameras(self, camera_ids: tuple[str, ...]) -> None:
        self.configured.append(camera_ids)

    def reset(self):
        self.resets += 1
        return {}, {}

    def prepare_for_thread_transfer(self) -> None:
        self.transfers += 1

    def close_human_viewer(self) -> None:
        self.viewer_closed = True


class _Session:
    def __init__(self, **kwargs) -> None:
        self.running = False
        self.bound_address = ("127.0.0.1", 5555)

    def start(self) -> None:
        self.running = True

    def stop(self) -> None:
        self.running = False

    def clear_emergency_stop(self) -> None:
        return None

    def raise_worker_error(self) -> None:
        return None

    def metrics(self):
        return type(
            "Metrics",
            (),
            {
                "datagrams_received": 0,
                "snapshots_published": 0,
                "malformed_packets": 0,
                "authentication_failures": 0,
                "stale_packets": 0,
            },
        )()


class _Runner:
    def __init__(self, *, session, **kwargs) -> None:
        self.session = session
        self.running = False

    def start(self) -> None:
        self.session.start()
        self.running = True

    def stop(self) -> None:
        self.running = False
        self.session.stop()

    def clear_emergency_stop(self) -> None:
        return None

    def submit_recording_command(self, command: str) -> None:
        return None

    def raise_worker_error(self) -> None:
        return None

    def metrics(self):
        return type(
            "Metrics",
            (),
            {
                "running": self.running,
                "steps": 0,
                "pose_applied_steps": 0,
                "overruns": 0,
                "last_action": None,
                "last_ee_position": None,
                "safety_state": "DISCONNECTED",
                "safety_reason": "no_authenticated_snapshot",
                "packet_age_s": None,
                "exit_reason": None,
                "worker_error_type": None,
                "haptic_mode": "NONE",
                "haptic_intensity": 0.0,
                "body_contact_force_n": 0.0,
                "grasp_contact_force_n": 0.0,
                "haptic_messages_sent": 0,
                "recording_state": None,
            },
        )()


class _Setup:
    def __init__(self, completed: bool, calls: list[int]) -> None:
        self.completed = completed
        self.calls = calls

    def run(self, camera_ids, *, stop_event) -> bool:
        self.calls.append(threading.get_ident())
        return self.completed


@pytest.fixture
def fake_runtime_types(monkeypatch):
    monkeypatch.setattr(session_module, "UdpTeleopSession", _Session)
    monkeypatch.setattr(session_module, "TeleopRunner", _Runner)


def test_udp_camera_setup_gates_runner_and_dispatches_gui_to_main_thread(
    fake_runtime_types,
) -> None:
    environment = _Environment()
    setup_threads: list[int] = []
    runtime = UdpTeleopRuntime(
        environment=environment,
        session_id="session-0123456789abcdef0123456789abcdef",
        credential="credential",
        require_camera_configuration=True,
        gui_on_main_thread=True,
        camera_setup_factory=lambda _environment: _Setup(True, setup_threads),
    )
    runtime.start()

    assert runtime.session.running is True
    assert runtime.runner.running is False
    assert runtime.camera_setup_status()["state"] == "REQUIRED"
    with pytest.raises(LifecycleError, match="Finish camera configuration"):
        runtime.submit_recording_command("START_EPISODE")

    result: dict = {}
    worker = threading.Thread(
        target=lambda: result.update(
            runtime.configure_cameras(("front",), adjust_on_pc=True)
        )
    )
    worker.start()
    deadline = time.monotonic() + 1.0
    while runtime.camera_setup_status()["state"] != "CONFIGURING":
        if time.monotonic() >= deadline:
            raise AssertionError("Camera setup did not enter CONFIGURING.")
        time.sleep(0.001)
    runtime.process_gui_events()
    worker.join(timeout=1.0)

    assert not worker.is_alive()
    assert result["state"] == "COMPLETE"
    assert setup_threads == [threading.get_ident()]
    assert environment.configured == [("front",)]
    assert environment.resets == 1
    assert environment.transfers == 3
    assert runtime.runner.running is True

    runtime.stop()
    assert runtime.session.running is False
    assert environment.viewer_closed is True


def test_udp_camera_setup_rejects_selection_mismatch_and_allows_retry_after_cancel(
    fake_runtime_types,
) -> None:
    environment = _Environment()
    outcomes = iter((False, True))
    runtime = UdpTeleopRuntime(
        environment=environment,
        session_id="session-0123456789abcdef0123456789abcdef",
        credential="credential",
        require_camera_configuration=True,
        camera_setup_factory=lambda _environment: _Setup(next(outcomes), []),
    )
    runtime.start()
    try:
        with pytest.raises(LifecycleError, match="exactly match"):
            runtime.configure_cameras(("side",), adjust_on_pc=False)

        canceled = runtime.configure_cameras(("front",), adjust_on_pc=True)
        assert canceled["state"] == "CANCELED"
        assert runtime.runner.running is False

        completed = runtime.configure_cameras(("front",), adjust_on_pc=True)
        assert completed["state"] == "COMPLETE"
        assert runtime.runner.running is True
    finally:
        runtime.stop()
