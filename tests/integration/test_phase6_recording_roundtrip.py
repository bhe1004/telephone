from __future__ import annotations

import json
import time
from pathlib import Path

import numpy as np
import pytest

from telephone.datasets.lerobot_writer import LeRobotDatasetWriter
from telephone.datasets.recorder import ActiveTimeRecorder, RecordingState
from telephone.datasets.replay import replay_episode
from telephone.environment import make
from telephone.protocol.snapshot import TeleopEvent, TeleopSnapshot, TrackingState

SESSION_ID = "session-phase6-roundtrip-0123456789abcdef"


def _snapshot(*, packet_seq: int, clutch: bool) -> TeleopSnapshot:
    now = time.monotonic_ns()
    return TeleopSnapshot(
        packet_seq=packet_seq,
        pose_seq=packet_seq,
        received_timestamp_ns=now,
        source_timestamp_ns=now,
        session_id=SESSION_ID,
        session_active=True,
        clutch=clutch,
        emergency_stop=False,
        position_m=np.zeros(3),
        orientation_xyzw=np.array([0.0, 0.0, 0.0, 1.0]),
        gripper=0.0,
        tracking_state=TrackingState.TRACKING,
        event=TeleopEvent.CLUTCH_PRESSED if clutch else TeleopEvent.CLUTCH_RELEASED,
    )


def test_lift_cube_active_time_video_dataset_round_trip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HF_HOME", str(tmp_path / "cache" / "huggingface"))
    monkeypatch.setenv("HF_DATASETS_CACHE", str(tmp_path / "cache" / "datasets"))
    root = tmp_path / "lift-cube-phase6"
    environment = make(
        environment="LiftCube-v0",
        robot="Franka-v0",
        observations=["state", "front"],
        max_episode_steps=None,
        terminate_on_success=False,
    )
    environment.reset(seed=20)
    writer = LeRobotDatasetWriter(
        root=root,
        dataset_name="lift-cube-phase6",
        robot_type="Franka-v0",
        observation_spec=environment.observation_spec,
        dataset_metadata={
            "environment": "LiftCube-v0",
            "robot": "Franka-v0",
            "observations": ["state", "front"],
        },
    )
    recorder = ActiveTimeRecorder(
        environment=environment,
        writer=writer,
        task="Lift the cube from the table.",
        target_episodes=1,
        base_seed=20,
    )
    try:
        recorder.begin_episode()
        physics_time_before = float(environment.scene.data.time)
        for index in range(3):
            result = recorder.process(
                _snapshot(packet_seq=index, clutch=True),
                environment.zero_action(),
                control_active=True,
                control_timestamp_ns=1_000_000_000 + index * 33_333_333,
            )
            assert result.stepped

        paused = recorder.process(
            _snapshot(packet_seq=3, clutch=False),
            environment.zero_action(),
            control_active=False,
            control_timestamp_ns=2_000_000_000,
        )
        assert not paused.stepped
        assert float(environment.scene.data.time) - physics_time_before == pytest.approx(3.0 / 30.0)
        recorder.finish_episode()
        recorder.save_episode()
        assert recorder.state is RecordingState.COMPLETE
    finally:
        recorder.close()
        environment.close()

    from lerobot.datasets.lerobot_dataset import LeRobotDataset

    loaded = LeRobotDataset(
        repo_id="telephone/lift-cube-phase6",
        root=root,
        video_backend="pyav",
    )
    assert len(loaded) == 3
    assert loaded.num_episodes == 1
    assert float(loaded[2]["timestamp"]) == pytest.approx(2.0 / 30.0)
    assert tuple(loaded[0]["observation.state"].shape) == (22,)
    assert tuple(loaded[0]["observation.images.front"].shape) == (3, 256, 256)
    assert tuple(loaded[0]["action"].shape) == (7,)
    episode_record = json.loads(
        (root / "meta" / "telephone_episodes.jsonl").read_text(encoding="utf-8")
    )
    assert len(episode_record["result"]["final_observation_state"]) == 22

    replay = replay_episode(root, episode_index=0, render_mode=None, realtime=False)
    assert replay.frames == 3
    assert replay.episode_index == 0
    assert replay.state_rmse < 1e-6
    assert replay.state_max_abs_error < 1e-6

    episode_record["result"]["final_observation_state"][0] += 1.0
    (root / "meta" / "telephone_episodes.jsonl").write_text(
        json.dumps(episode_record) + "\n",
        encoding="utf-8",
    )
    final_state_mismatch = replay_episode(root, episode_index=0, render_mode=None, realtime=False)
    assert final_state_mismatch.state_max_abs_error == pytest.approx(1.0)
