"""Phone-editable, per-robot motion settings: store, layers, limits, transport and runner."""

from __future__ import annotations

import json
import stat
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from telephone.control.disturbance import DisturbanceEstimate
from telephone.datasets.recorder import RecordingStep
from telephone.errors import ConfigurationError
from telephone.haptics.state import ContactForces
from telephone.protocol.snapshot import TeleopEvent, TeleopSnapshot, TrackingState
from telephone.resources import read_text
from telephone.teleop.action_adapter import PhoneActionAdapter, PhoneActionConfig
from telephone.teleop.operator_settings import (
    PHONE_MOTION_LIMITS,
    OperatorSettings,
    OperatorSettingsError,
    RobotProfileStore,
    resolve_action_config,
    settings_status_payload,
)
from telephone.teleop.runner import TeleopRunner
from telephone.teleop.safety import SafetyState
from telephone.transports.webxr import SettingsRequest, WebXRTeleopSession

# --- profile store -----------------------------------------------------------


def test_store_round_trips_profiles_privately(tmp_path: Path) -> None:
    store = RobotProfileStore.in_directory(tmp_path)
    assert store.motion("Franka-v0") == {}
    assert not store.path.exists()

    store.set_motion("Franka-v0", {"translation_scale": 0.8})

    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    on_disk = json.loads(store.path.read_text())
    assert on_disk == {"profiles_version": 1, "robots": {"Franka-v0": {"motion": {"translation_scale": 0.8}}}}
    assert dict(RobotProfileStore.in_directory(tmp_path).motion("Franka-v0")) == {"translation_scale": 0.8}

    store.set_motion("Franka-v0", {})
    assert store.profiles() == {}


@pytest.mark.parametrize(
    "content, message",
    [
        ("{", "Invalid JSON"),
        (json.dumps({"robots": {}}), "Unsupported robot profiles"),
        (json.dumps({"profiles_version": 1, "robots": {"../x": {"motion": {}}}}), "Invalid robot profile id"),
        (
            json.dumps({"profiles_version": 1, "robots": {"Franka-v0": {"motion": {"warp": 1}}}}),
            "Unknown robot_profiles.Franka-v0.motion",
        ),
    ],
)
def test_store_rejects_bad_files(tmp_path: Path, content: str, message: str) -> None:
    (tmp_path / "robot_profiles.json").write_text(content)
    with pytest.raises(ConfigurationError, match=message):
        RobotProfileStore.in_directory(tmp_path)


def test_store_replace_all_validates_before_writing(tmp_path: Path) -> None:
    store = RobotProfileStore.in_directory(tmp_path)
    store.set_motion("Franka-v0", {"rotation_scale": 0.9})
    with pytest.raises(ConfigurationError):
        store.replace_all({"Franka-v0": {"motion": {"rotation_scale": -1}}})
    assert dict(store.motion("Franka-v0")) == {"rotation_scale": 0.9}

    assert store.replace_all({"Other-v0": {"motion": {"translation_scale": 1.5}}}) == {
        "Other-v0": {"motion": {"translation_scale": 1.5}}
    }
    assert store.motion("Franka-v0") == {}


# --- layers and phone limits -------------------------------------------------


def test_layers_resolve_defaults_shared_profile_then_run() -> None:
    config = resolve_action_config(
        shared={"translation_scale": 0.5, "rotation_scale": 0.5},
        profile={"translation_scale": 0.8, "max_linear_speed_m_s": 0.3},
        run={"max_linear_speed_m_s": 0.2},
    )
    assert config.translation_scale == 0.8          # profile beats shared
    assert config.rotation_scale == 0.5             # shared beats defaults
    assert config.max_linear_speed_m_s == 0.2       # this run beats the profile
    assert config.position_min_cutoff_hz == PhoneActionConfig().position_min_cutoff_hz


def test_phone_changes_are_bounded_and_saved_to_the_robot_profile(tmp_path: Path) -> None:
    store = RobotProfileStore.in_directory(tmp_path)
    settings = OperatorSettings(robot_id="Franka-v0", robot_name="Franka Research 3", store=store)

    config = settings.apply_phone({"translation_scale": 0.8, "position_min_cutoff_hz": 0.5})

    assert config.translation_scale == 0.8
    assert config.position_min_cutoff_hz == 0.5
    assert dict(store.motion("Franka-v0")) == {"position_min_cutoff_hz": 0.5, "translation_scale": 0.8}
    for values, code in [
        ({"translation_scale": 5.0}, "out_of_range"),
        ({"filter_enabled": False}, "invalid"),
        ({"rotation_scale": True}, "invalid"),
        ({}, "invalid"),
    ]:
        with pytest.raises(OperatorSettingsError) as refused:
            settings.apply_phone(values)
        assert refused.value.code == code
    # A refused request leaves the profile as it was.
    assert dict(store.motion("Franka-v0")) == {"position_min_cutoff_hz": 0.5, "translation_scale": 0.8}


def test_speed_change_scales_acceleration_by_the_same_ratio(tmp_path: Path) -> None:
    settings = OperatorSettings(robot_id="Franka-v0", store=RobotProfileStore.in_directory(tmp_path))
    defaults = PhoneActionConfig()

    config = settings.apply_phone({"max_linear_speed_m_s": defaults.max_linear_speed_m_s / 2})

    assert config.max_linear_acceleration_m_s2 == pytest.approx(defaults.max_linear_acceleration_m_s2 / 2)


def test_run_overrides_are_pinned_and_reset_returns_to_shared(tmp_path: Path) -> None:
    settings = OperatorSettings(
        robot_id="Franka-v0",
        store=RobotProfileStore.in_directory(tmp_path),
        shared={"translation_scale": 0.6},
        run={"rotation_scale": 1.5},
    )
    assert settings.pinned_fields() == ("rotation_scale",)
    with pytest.raises(OperatorSettingsError) as refused:
        settings.apply_phone({"rotation_scale": 1.0})
    assert refused.value.code == "pinned"

    settings.apply_phone({"translation_scale": 1.2})
    assert settings.config.translation_scale == 1.2
    assert settings.reset().translation_scale == 0.6
    assert settings.config.rotation_scale == 1.5


def test_status_payload_describes_the_settings_screen(tmp_path: Path) -> None:
    settings = OperatorSettings(
        robot_id="Franka-v0", robot_name="Franka Research 3", store=RobotProfileStore.in_directory(tmp_path)
    )
    settings.apply_phone({"translation_scale": 0.8})
    error = OperatorSettingsError("out_of_range", "too fast")

    payload = settings_status_payload(settings, locked=True, ack_seq=4, error=error)

    assert payload["type"] == "teleop_settings"
    assert payload["robot_name"] == "Franka Research 3"
    assert payload["persistent"] is True
    assert payload["values"]["translation_scale"] == 0.8
    assert payload["defaults"]["translation_scale"] == 1.0
    assert set(payload["limits"]) == set(PHONE_MOTION_LIMITS)
    assert payload["editable"] is False and payload["lock_reason"] == "episode_active"
    assert payload["ack_seq"] == 4
    assert payload["error"] == {"code": "out_of_range", "message": "too fast"}
    json.dumps(payload)


def test_without_a_store_changes_last_only_for_the_session() -> None:
    settings = OperatorSettings(robot_id="Franka-v0")
    settings.apply_phone({"translation_scale": 1.5})
    assert settings.persistent is False
    assert settings.config.translation_scale == 1.5
    assert OperatorSettings(robot_id="Franka-v0").config.translation_scale == 1.0


# --- adapter -------------------------------------------------------------------


class _Environment:
    def __init__(self) -> None:
        self.position = np.zeros(3)

    def step(self, action):
        return {}, 0.0, False, False, {}

    def zero_action(self):
        return np.zeros(7, dtype=np.float32)

    def get_ee_pose(self):
        return {"position": self.position.copy(), "quaternion_xyzw": np.array([0.0, 0.0, 0.0, 1.0])}

    def get_contact_forces(self) -> ContactForces:
        return ContactForces()

    def get_disturbance(self) -> DisturbanceEstimate:
        return DisturbanceEstimate.unavailable()

    def render(self):
        return None

    def prepare_for_thread_transfer(self) -> None:
        return None

    def release_thread_resources(self) -> None:
        return None


def _snapshot(*, clutch: bool, seq: int, x: float = 0.0) -> TeleopSnapshot:
    now = time.monotonic_ns()
    return TeleopSnapshot(
        packet_seq=seq,
        pose_seq=seq,
        received_timestamp_ns=now,
        source_timestamp_ns=now,
        session_id="settings-session-0123456789abcdef",
        session_active=True,
        clutch=clutch,
        emergency_stop=False,
        position_m=np.array([x, 0.0, 0.0]),
        orientation_xyzw=np.array([0.0, 0.0, 0.0, 1.0]),
        gripper=0.0,
        tracking_state=TrackingState.TRACKING,
        event=TeleopEvent.POSE,
    )


def test_adapter_reconfigures_only_between_clutch_presses() -> None:
    adapter = PhoneActionAdapter()
    environment = _Environment()
    adapter.action(_snapshot(clutch=True, seq=1), environment, timed_out=False)
    assert adapter.state is SafetyState.CONTROLLING
    with pytest.raises(RuntimeError, match="Release the clutch"):
        adapter.reconfigure(PhoneActionConfig(translation_scale=2.0))

    adapter.action(_snapshot(clutch=False, seq=2), environment, timed_out=False)
    adapter.reconfigure(PhoneActionConfig(translation_scale=2.0, filter_enabled=False,
                                          limit_setpoint_motion=False))
    adapter.action(_snapshot(clutch=True, seq=3), environment, timed_out=False)
    action = adapter.action(_snapshot(clutch=True, seq=4, x=-0.01), environment, timed_out=False)

    # Phone -x maps to robot +y; the new scale doubles it from a fresh reference.
    assert action[1] == pytest.approx(0.02)


# --- transport -----------------------------------------------------------------


def _webxr() -> WebXRTeleopSession:
    return WebXRTeleopSession(session_id="settings-session", access_token="token")


def test_webxr_settings_messages_are_shape_checked_and_queued() -> None:
    session = _webxr()
    header = {"type": "webxr_settings", "protocol_version": 1}
    session.ingest_message({**header, "settings_seq": 0, "motion": {"translation_scale": 0.8}})
    session.ingest_message({**header, "settings_seq": 1, "reset": True})
    for bad in [
        {"type": "webxr_settings", "protocol_version": 2, "settings_seq": 2, "reset": True},
        {"type": "webxr_settings", "protocol_version": 1, "settings_seq": -1, "reset": True},
        {"type": "webxr_settings", "protocol_version": 1, "settings_seq": 3},
        {"type": "webxr_settings", "protocol_version": 1, "settings_seq": 3, "reset": True,
         "motion": {"translation_scale": 1.0}},
        {"type": "webxr_settings", "protocol_version": 1, "settings_seq": 3, "motion": {"x": True}},
        {"type": "webxr_settings", "protocol_version": 1, "settings_seq": 3, "reset": True, "extra": 1},
    ]:
        session.ingest_message(bad)

    assert session.drain_settings_requests() == (
        SettingsRequest(seq=0, motion={"translation_scale": 0.8}),
        SettingsRequest(seq=1, motion={}, reset=True),
    )
    assert session.metrics().malformed_messages == 6
    assert session.drain_settings_requests() == ()


def test_settings_status_replay_does_not_repeat_acknowledgements() -> None:
    session = _webxr()
    session.send_settings_status({"type": "teleop_settings", "values": {}, "ack_seq": 3,
                                  "error": {"code": "invalid", "message": "no"}})
    session.send_session_info({"robot_name": "Franka Research 3"})
    assert session._latest_settings_status["ack_seq"] is None
    assert session._latest_settings_status["error"] is None
    assert session._session_info == {"robot_name": "Franka Research 3", "type": "session_info"}


# --- runner --------------------------------------------------------------------


class _Session:
    session_id = "settings-session-0123456789abcdef"

    def __init__(self) -> None:
        self.snapshot = _snapshot(clutch=False, seq=1)
        self.requests: list[SettingsRequest] = []
        self.statuses: list[dict] = []

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None

    def latest_command(self):
        return self.snapshot

    def next_feedback_sequence(self) -> int:
        return 0

    def send_haptic(self, state) -> None:
        return None

    def is_timed_out(self) -> bool:
        return False

    def clear_emergency_stop(self) -> None:
        return None

    def raise_worker_error(self) -> None:
        return None

    def drain_settings_requests(self):
        requests, self.requests = tuple(self.requests), []
        return requests

    def send_settings_status(self, payload: dict) -> None:
        self.statuses.append(payload)


class _Recorder:
    def __init__(self) -> None:
        self.state = "READY"
        self.session_metadata: dict = {"adapter": None}

    def metrics(self):
        return SimpleNamespace(
            state=SimpleNamespace(value=self.state), episode_index=0, target_episodes=2,
            completed_episodes=0, frames=0, segment_index=-1, success=False, failure=None,
        )

    def process(self, *args, **kwargs) -> RecordingStep:
        return RecordingStep(stepped=False)

    def close(self) -> None:
        return None


def _runner(tmp_path: Path, recorder=None) -> tuple[TeleopRunner, _Session, OperatorSettings]:
    session = _Session()
    settings = OperatorSettings(robot_id="Franka-v0", store=RobotProfileStore.in_directory(tmp_path))
    runner = TeleopRunner(
        environment=_Environment(), session=session, recorder=recorder, operator_settings=settings
    )
    return runner, session, settings


def test_runner_applies_phone_settings_and_updates_episode_metadata(tmp_path: Path) -> None:
    recorder = _Recorder()
    runner, session, settings = _runner(tmp_path, recorder)
    session.requests.append(SettingsRequest(seq=7, motion={"translation_scale": 0.7}))

    runner._apply_settings_requests()

    assert runner.adapter.config.translation_scale == 0.7
    assert recorder.session_metadata["adapter"]["translation_scale"] == 0.7
    assert session.statuses[-1]["ack_seq"] == 7
    assert session.statuses[-1]["error"] is None
    assert session.statuses[-1]["values"]["translation_scale"] == 0.7

    session.requests.append(SettingsRequest(seq=8, motion={"translation_scale": 9.0}))
    runner._apply_settings_requests()
    assert session.statuses[-1]["error"]["code"] == "out_of_range"
    assert runner.adapter.config.translation_scale == 0.7


def test_runner_locks_settings_during_an_episode(tmp_path: Path) -> None:
    recorder = _Recorder()
    runner, session, settings = _runner(tmp_path, recorder)
    runner._apply_settings_requests()
    assert session.statuses[-1]["editable"] is True

    recorder.state = "CAPTURING"
    runner._apply_settings_requests()
    assert session.statuses[-1]["editable"] is False  # the lock is announced without a request

    session.requests.append(SettingsRequest(seq=1, motion={"translation_scale": 0.7}))
    runner._apply_settings_requests()
    assert session.statuses[-1]["error"]["code"] == "episode_active"
    assert settings.config.translation_scale == 1.0

    recorder.state = "REVIEW"
    runner._apply_settings_requests()
    assert session.statuses[-1]["editable"] is True


def test_runner_waits_for_clutch_release_before_applying(tmp_path: Path) -> None:
    runner, session, settings = _runner(tmp_path)
    environment = runner.environment
    runner.adapter.action(_snapshot(clutch=True, seq=1), environment, timed_out=False)
    session.requests.append(SettingsRequest(seq=2, motion={"translation_scale": 0.7}))

    runner._apply_settings_requests()
    assert runner.adapter.config.translation_scale == 1.0  # still moving: deferred
    assert not any(status.get("ack_seq") == 2 for status in session.statuses)

    runner.adapter.action(_snapshot(clutch=False, seq=2), environment, timed_out=False)
    runner._apply_settings_requests()
    assert runner.adapter.config.translation_scale == 0.7
    assert session.statuses[-1]["ack_seq"] == 2


def test_runner_start_picks_up_settings_changed_before_it_existed(tmp_path: Path) -> None:
    runner, session, settings = _runner(tmp_path)
    settings.apply_phone({"rotation_scale": 0.5})
    runner.start()
    try:
        assert runner.adapter.config.rotation_scale == 0.5
    finally:
        runner.stop()


# --- phone page ------------------------------------------------------------------


def test_phone_page_has_one_start_button_three_controls_and_both_languages() -> None:
    page = read_text("telephone.transports.static", "webxr.html")

    # No neutral-pose step: every clutch press captures its own reference.
    assert "ORIGIN_RESET" not in page
    assert 'id="zero"' not in page
    # The control screen's three controls and the settings entry.
    for element in ('id="engage"', 'id="gripper"', 'id="estop"', 'id="open-settings"', 'id="primary"'):
        assert element in page
    # Both languages carry the same keys.
    assert "ko: {" in page and "en: {" in page
    assert '"telephone.language"' in page
    # Phone settings go to the PC; risky actions need a second deliberate input.
    assert 'type: "webxr_settings"' in page
    assert 'sendRecording("DISCARD_EPISODE")' in page and "}, 800);" in page
    assert "end_session_confirm" in page


# --- dashboard -------------------------------------------------------------------


def test_dashboard_reads_and_saves_robot_profiles(tmp_path: Path) -> None:
    from telephone.config import RuntimeConfig, RuntimePaths
    from telephone.coordinator import Coordinator

    paths = RuntimePaths(
        config_dir=tmp_path, data_dir=tmp_path, cache_dir=tmp_path, log_dir=tmp_path, dataset_root=tmp_path
    )
    coordinator = Coordinator(RuntimeConfig(paths=paths, dashboard_port=0), native_control_enabled=False)
    settings = coordinator._dashboard_settings()
    assert settings["robot_profiles"] == {}
    assert {"id": "Franka-v0", "label": "Franka Research 3"} in settings["robot_profile_robots"]
    assert set(settings["phone_motion_limits"]) == set(PHONE_MOTION_LIMITS)

    base = {"native_control_advertised_host": None, "default_dataset_root": str(tmp_path)}
    saved = coordinator._save_dashboard_settings(
        {**base, "robot_profiles": {"Franka-v0": {"motion": {"translation_scale": 0.6}}}}
    )
    assert saved["robot_profiles"] == {"Franka-v0": {"motion": {"translation_scale": 0.6}}}
    assert dict(RobotProfileStore.in_directory(tmp_path).motion("Franka-v0")) == {"translation_scale": 0.6}

    # A save without robot_profiles leaves the profiles alone.
    coordinator._save_dashboard_settings(base)
    assert dict(coordinator.robot_profiles.motion("Franka-v0")) == {"translation_scale": 0.6}
    with pytest.raises(ConfigurationError):
        coordinator._save_dashboard_settings({**base, "robot_profiles": {"Franka-v0": {"motion": {"x": 1}}}})
