"""Probe the exact LeRobot 0.4.4 dataset write/read API used by Telephone."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import tempfile
from importlib.metadata import version
from pathlib import Path

EXPECTED_LEROBOT_VERSION = "0.4.4"
REPO_ID = "telephone/phase0-probe"
FPS = 30
FRAME_COUNT = 3
IMAGE_HEIGHT = 16
IMAGE_WIDTH = 16
VIDEO_HEIGHT = 256
VIDEO_WIDTH = 256


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="Keep the generated dataset at this new path instead of using a temporary directory.",
    )
    return parser.parse_args()


def configure_cache(work_root: Path) -> None:
    cache_root = work_root / ".cache"
    os.environ["HF_HOME"] = str(cache_root / "huggingface")
    os.environ["HF_DATASETS_CACHE"] = str(cache_root / "datasets")


def make_frame(index: int):
    import numpy as np

    state = np.arange(22, dtype=np.float32) + np.float32(index)
    state[17:21] = np.array([0.0, 0.0, 0.0, 1.0], dtype=np.float32)
    state[21] = np.float32(index % 2)

    action = np.zeros(7, dtype=np.float32)
    action[0] = np.float32(0.001 * index)
    action[5] = np.float32(0.01 * index)
    action[6] = np.float32(index % 2)

    image = np.full((IMAGE_HEIGHT, IMAGE_WIDTH, 3), index * 20, dtype=np.uint8)
    return {
        "observation.state": state,
        "action": action,
        "observation.images.front": image,
        "telephone.control_timestamp_ns": np.array([1_000_000_000 + index * 33_500_000], dtype=np.int64),
        "task": "phase zero API probe",
    }


def run_probe(work_root: Path) -> dict:
    configure_cache(work_root)

    import numpy as np
    import torch
    from lerobot.datasets.lerobot_dataset import LeRobotDataset

    actual_version = version("lerobot")
    if actual_version != EXPECTED_LEROBOT_VERSION:
        raise AssertionError(
            f"This probe targets LeRobot {EXPECTED_LEROBOT_VERSION}, found {actual_version}."
        )

    dataset_root = work_root / "dataset"
    features = {
        "observation.state": {"dtype": "float32", "shape": (22,), "names": None},
        "action": {"dtype": "float32", "shape": (7,), "names": None},
        "observation.images.front": {
            "dtype": "image",
            "shape": (3, IMAGE_HEIGHT, IMAGE_WIDTH),
            "names": ["channels", "height", "width"],
        },
        "telephone.control_timestamp_ns": {
            "dtype": "int64",
            "shape": (1,),
            "names": ["control_timestamp_ns"],
        },
    }

    dataset = LeRobotDataset.create(
        repo_id=REPO_ID,
        fps=FPS,
        features=features,
        root=dataset_root,
        robot_type="Franka-v0",
        use_videos=False,
    )

    timestamp_rejection = None
    timestamp_frame = make_frame(0)
    timestamp_frame["timestamp"] = np.float32(0.0)
    try:
        dataset.add_frame(timestamp_frame)
    except ValueError as error:
        if "Extra features: {'timestamp'}" not in str(error):
            raise
        timestamp_rejection = "add_frame rejects explicit timestamp as an extra feature"
    if timestamp_rejection is None:
        raise AssertionError("LeRobot 0.4.4 timestamp behavior changed unexpectedly")

    for index in range(FRAME_COUNT):
        dataset.add_frame(make_frame(index))
    dataset.save_episode()
    dataset.finalize()

    loaded = LeRobotDataset(repo_id=REPO_ID, root=dataset_root)
    if len(loaded) != FRAME_COUNT or loaded.num_episodes != 1:
        raise AssertionError("round trip frame/episode count mismatch")

    sample = loaded[1]
    if tuple(sample["observation.state"].shape) != (22,):
        raise AssertionError("state shape mismatch after reload")
    if sample["observation.state"].dtype != torch.float32:
        raise AssertionError("state dtype mismatch after reload")
    if tuple(sample["action"].shape) != (7,) or sample["action"].dtype != torch.float32:
        raise AssertionError("action schema mismatch after reload")
    if tuple(sample["observation.images.front"].shape) != (3, IMAGE_HEIGHT, IMAGE_WIDTH):
        raise AssertionError("image shape/layout mismatch after reload")
    if sample["observation.images.front"].dtype != torch.float32:
        raise AssertionError("LeRobot image decode dtype changed unexpectedly")
    if not np.isclose(float(sample["timestamp"]), 1.0 / FPS, atol=1e-6):
        raise AssertionError("automatic timestamp is not frame_index / fps")
    if int(sample["telephone.control_timestamp_ns"].item()) != 1_033_500_000:
        raise AssertionError("control timestamp mismatch after reload")

    video_root = work_root / "video-dataset"
    video_features = {
        **features,
        "observation.images.front": {
            "dtype": "video",
            "shape": (3, VIDEO_HEIGHT, VIDEO_WIDTH),
            "names": ["channels", "height", "width"],
        },
    }
    video_dataset = LeRobotDataset.create(
        repo_id="telephone/phase0-video-probe",
        fps=FPS,
        features=video_features,
        root=video_root,
        robot_type="Franka-v0",
        use_videos=True,
        video_backend="pyav",
        encoder_threads=1,
    )
    for index in range(FRAME_COUNT):
        frame = make_frame(index)
        frame["observation.images.front"] = np.full(
            (VIDEO_HEIGHT, VIDEO_WIDTH, 3), index * 20, dtype=np.uint8
        )
        video_dataset.add_frame(frame)
    video_dataset.save_episode(parallel_encoding=False)
    video_dataset.finalize()

    loaded_video = LeRobotDataset(
        repo_id="telephone/phase0-video-probe",
        root=video_root,
        video_backend="pyav",
    )
    video_sample = loaded_video[1]
    if len(loaded_video) != FRAME_COUNT or loaded_video.num_episodes != 1:
        raise AssertionError("video round trip frame/episode count mismatch")
    if tuple(video_sample["observation.images.front"].shape) != (
        3,
        VIDEO_HEIGHT,
        VIDEO_WIDTH,
    ):
        raise AssertionError("video frame shape mismatch after reload")

    return {
        "status": "ok",
        "lerobot_version": actual_version,
        "repo_id": REPO_ID,
        "robot_type": loaded.meta.robot_type,
        "episodes": loaded.num_episodes,
        "frames": len(loaded),
        "state_shape": list(sample["observation.state"].shape),
        "action_shape": list(sample["action"].shape),
        "decoded_image_shape": list(sample["observation.images.front"].shape),
        "decoded_image_dtype": str(sample["observation.images.front"].dtype),
        "timestamp_frame_1": float(sample["timestamp"]),
        "control_timestamp_ns_frame_1": int(sample["telephone.control_timestamp_ns"].item()),
        "explicit_timestamp_behavior": timestamp_rejection,
        "video_round_trip": {
            "backend": "pyav",
            "episodes": loaded_video.num_episodes,
            "frames": len(loaded_video),
            "decoded_image_shape": list(video_sample["observation.images.front"].shape),
        },
        "dataset_root": str(dataset_root),
    }


def main() -> None:
    args = parse_args()
    temporary_root = None
    if args.root is None:
        temporary_root = Path(tempfile.mkdtemp(prefix="telephone-lerobot-044-"))
        work_root = temporary_root
    else:
        work_root = args.root.expanduser().resolve()
        if work_root.exists():
            raise FileExistsError(f"--root must not already exist: {work_root}")
        work_root.mkdir(parents=True)

    try:
        result = run_probe(work_root)
        if temporary_root is not None:
            result["dataset_root"] = "<temporary directory removed after probe>"
        print(json.dumps(result, indent=2, sort_keys=True))
    finally:
        if temporary_root is not None:
            shutil.rmtree(temporary_root, ignore_errors=True)


if __name__ == "__main__":
    main()
