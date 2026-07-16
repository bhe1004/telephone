from __future__ import annotations

import json
from collections import namedtuple
from pathlib import Path

import numpy as np
import pytest

from telephone.datasets.lerobot_writer import LeRobotDatasetWriter, recover_pending_episode
from telephone.envs.base.specs import ObservationOption
from telephone.errors import RecordingError


def _state_option() -> ObservationOption:
    return ObservationOption(
        id="state",
        dataset_key="observation.state",
        shape=(22,),
        dtype=np.dtype(np.float32),
        description="state",
        required=True,
        default=True,
    )


def test_lerobot_writer_round_trip_and_current_episode_abort(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HF_HOME", str(tmp_path / "cache" / "huggingface"))
    monkeypatch.setenv("HF_DATASETS_CACHE", str(tmp_path / "cache" / "datasets"))
    state = _state_option()
    front = ObservationOption(
        id="front",
        dataset_key="observation.images.front",
        shape=(8, 8, 3),
        dtype=np.dtype(np.uint8),
        description="front",
        default=True,
    )
    root = tmp_path / "writer-round-trip"
    writer = LeRobotDatasetWriter(
        root=root,
        dataset_name="writer-round-trip",
        robot_type="Franka-v0",
        observation_spec=(state, front),
        dataset_metadata={"environment": "LiftCube-v0"},
        use_videos=False,
    )
    writer.start_episode("lift the cube", {"seed": 1})
    for index in range(2):
        writer.add_frame(
            {
                "observation.state": np.full(22, index, dtype=np.float32),
                "observation.images.front": np.full((8, 8, 3), index * 20, dtype=np.uint8),
            },
            np.full(7, index, dtype=np.float32),
            control_timestamp_ns=1_000_000_000 + index * 34_000_000,
            segment_index=index,
            reward=float(index),
            terminated=False,
            truncated=False,
            success=bool(index),
        )
    writer.finish_episode({"success": True})

    writer.start_episode("lift the cube", {"seed": 2})
    writer.add_frame(
        {
            "observation.state": np.zeros(22, dtype=np.float32),
            "observation.images.front": np.zeros((8, 8, 3), dtype=np.uint8),
        },
        np.zeros(7, dtype=np.float32),
        control_timestamp_ns=2_000_000_000,
        segment_index=0,
        reward=0.0,
        terminated=False,
        truncated=False,
        success=False,
    )
    writer.abort_episode()
    writer.close()

    from lerobot.datasets.lerobot_dataset import LeRobotDataset

    loaded = LeRobotDataset(repo_id="telephone/writer-round-trip", root=root)
    assert len(loaded) == 2
    assert loaded.num_episodes == 1
    assert float(loaded[1]["timestamp"]) == pytest.approx(1.0 / 30.0)
    assert int(loaded[1]["telephone.segment_index"].item()) == 1
    assert int(loaded[1]["telephone.control_timestamp_ns"].item()) == 1_034_000_000
    assert bool(loaded[1]["telephone.success"].item()) is True

    metadata = json.loads((root / "meta" / "telephone.json").read_text(encoding="utf-8"))
    episodes = (root / "meta" / "telephone_episodes.jsonl").read_text(encoding="utf-8").splitlines()
    assert metadata["fps"] == 30
    assert metadata["environment"] == "LiftCube-v0"
    assert len(episodes) == 1


def test_writer_never_overwrites_and_removes_an_empty_owned_dataset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HF_HOME", str(tmp_path / "cache" / "huggingface"))
    monkeypatch.setenv("HF_DATASETS_CACHE", str(tmp_path / "cache" / "datasets"))
    existing = tmp_path / "existing"
    existing.mkdir()
    with pytest.raises(RecordingError, match="already exists"):
        LeRobotDatasetWriter(
            root=existing,
            dataset_name="existing",
            robot_type="Franka-v0",
            observation_spec=(_state_option(),),
            dataset_metadata={},
            use_videos=False,
        )

    empty = tmp_path / "empty"
    writer = LeRobotDatasetWriter(
        root=empty,
        dataset_name="empty",
        robot_type="Franka-v0",
        observation_spec=(_state_option(),),
        dataset_metadata={},
        use_videos=False,
    )
    assert empty.is_dir()
    writer.close()
    assert not empty.exists()


def test_writer_round_trips_three_selected_camera_observations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HF_HOME", str(tmp_path / "cache" / "huggingface"))
    monkeypatch.setenv("HF_DATASETS_CACHE", str(tmp_path / "cache" / "datasets"))
    cameras = tuple(
        ObservationOption(
            id=camera_id,
            dataset_key=f"observation.images.{camera_id}",
            shape=(8, 8, 3),
            dtype=np.dtype(np.uint8),
            description=camera_id,
        )
        for camera_id in ("front", "side", "top")
    )
    root = tmp_path / "three-cameras"
    writer = LeRobotDatasetWriter(
        root=root,
        dataset_name="three-cameras",
        robot_type="Franka-v0",
        observation_spec=(_state_option(), *cameras),
        dataset_metadata={"cameras": [camera.id for camera in cameras]},
        use_videos=False,
    )
    frame = {"observation.state": np.zeros(22, dtype=np.float32)}
    for index, camera in enumerate(cameras):
        frame[camera.dataset_key] = np.full((8, 8, 3), 20 * (index + 1), dtype=np.uint8)
    writer.start_episode(
        "lift",
        {"cameras": [{"id": camera.id, "observation_key": camera.dataset_key} for camera in cameras]},
    )
    writer.add_frame(
        frame,
        np.zeros(7, dtype=np.float32),
        control_timestamp_ns=1,
        segment_index=0,
        reward=0.0,
        terminated=False,
        truncated=False,
        success=False,
    )
    writer.finish_episode({"success": False})
    writer.close()

    from lerobot.datasets.lerobot_dataset import LeRobotDataset

    loaded = LeRobotDataset(repo_id="telephone/three-cameras", root=root)
    assert len(loaded) == 1
    for camera in cameras:
        assert tuple(loaded[0][camera.dataset_key].shape) == (3, 8, 8)
    episode_record = json.loads(
        (root / "meta" / "telephone_episodes.jsonl").read_text(encoding="utf-8")
    )
    assert [camera["id"] for camera in episode_record["start"]["cameras"]] == [
        "front",
        "side",
        "top",
    ]


def test_writer_retries_metadata_after_lerobot_episode_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HF_HOME", str(tmp_path / "cache" / "huggingface"))
    monkeypatch.setenv("HF_DATASETS_CACHE", str(tmp_path / "cache" / "datasets"))
    root = tmp_path / "retry-metadata"
    writer = LeRobotDatasetWriter(
        root=root,
        dataset_name="retry-metadata",
        robot_type="Franka-v0",
        observation_spec=(_state_option(),),
        dataset_metadata={"environment": "LiftCube-v0"},
        use_videos=False,
    )
    writer.start_episode("lift", {"seed": 1})
    writer.add_frame(
        {"observation.state": np.zeros(22, dtype=np.float32)},
        np.zeros(7, dtype=np.float32),
        control_timestamp_ns=1,
        segment_index=0,
        reward=0.0,
        terminated=False,
        truncated=False,
        success=False,
    )
    original = writer._write_episode_records
    failures = 0

    def fail_once(records):
        nonlocal failures
        failures += 1
        if failures == 1:
            raise RecordingError("simulated metadata write failure")
        return original(records)

    monkeypatch.setattr(writer, "_write_episode_records", fail_once)
    with pytest.raises(RecordingError, match="simulated metadata"):
        writer.finish_episode({"success": False})
    assert writer.episodes_written == 0
    assert (root / "meta" / "telephone_pending_episode.json").is_file()

    writer.finish_episode({"success": False})
    writer.close()
    from lerobot.datasets.lerobot_dataset import LeRobotDataset

    loaded = LeRobotDataset(repo_id="telephone/retry-metadata", root=root)
    assert loaded.num_episodes == 1
    assert writer.episodes_written == 1
    assert not (root / "meta" / "telephone_pending_episode.json").exists()


def test_recover_pending_episode_restores_missing_telephone_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HF_HOME", str(tmp_path / "cache" / "huggingface"))
    monkeypatch.setenv("HF_DATASETS_CACHE", str(tmp_path / "cache" / "datasets"))
    root = tmp_path / "recover-metadata"
    writer = LeRobotDatasetWriter(
        root=root,
        dataset_name="recover-metadata",
        robot_type="Franka-v0",
        observation_spec=(_state_option(),),
        dataset_metadata={"environment": "LiftCube-v0"},
        use_videos=False,
    )
    writer.start_episode("lift", {"seed": 1})
    writer.add_frame(
        {"observation.state": np.zeros(22, dtype=np.float32)},
        np.zeros(7, dtype=np.float32),
        control_timestamp_ns=1,
        segment_index=0,
        reward=0.0,
        terminated=False,
        truncated=False,
        success=False,
    )
    writer.finish_episode({"success": False})
    writer.close()

    episodes_path = root / "meta" / "telephone_episodes.jsonl"
    record = json.loads(episodes_path.read_text(encoding="utf-8"))
    episodes_path.unlink()
    pending_path = root / "meta" / "telephone_pending_episode.json"
    pending_path.write_text(json.dumps(record), encoding="utf-8")

    assert recover_pending_episode(root) is True
    assert json.loads(episodes_path.read_text(encoding="utf-8"))["episode_index"] == 0
    assert not pending_path.exists()
    assert recover_pending_episode(root) is False


def test_writer_rechecks_disk_reserve_during_episode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HF_HOME", str(tmp_path / "cache" / "huggingface"))
    monkeypatch.setenv("HF_DATASETS_CACHE", str(tmp_path / "cache" / "datasets"))
    root = tmp_path / "disk-reserve"
    writer = LeRobotDatasetWriter(
        root=root,
        dataset_name="disk-reserve",
        robot_type="Franka-v0",
        observation_spec=(_state_option(),),
        dataset_metadata={},
        use_videos=False,
    )
    writer.start_episode("lift", {"seed": 1})
    DiskUsage = namedtuple("DiskUsage", "total used free")
    monkeypatch.setattr("telephone.datasets.lerobot_writer.shutil.disk_usage", lambda _: DiskUsage(1, 1, 0))

    with pytest.raises(RecordingError, match="Not enough free disk space"):
        writer.add_frame(
            {"observation.state": np.zeros(22, dtype=np.float32)},
            np.zeros(7, dtype=np.float32),
            control_timestamp_ns=1,
            segment_index=0,
            reward=0.0,
            terminated=False,
            truncated=False,
            success=False,
        )
    writer.close()
    assert not root.exists()
