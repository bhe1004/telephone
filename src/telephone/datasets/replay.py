"""Replay recorded Telephone actions through the public environment contract."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from telephone.control.selection import DEFAULT_CONTROLLER
from telephone.datasets.lerobot_writer import recover_pending_episode
from telephone.environment import make
from telephone.errors import RecordingError


@dataclass(frozen=True)
class ReplayResult:
    dataset_root: Path
    episode_index: int
    frames: int
    success: bool
    task_state: dict[str, Any]
    state_rmse: float
    state_max_abs_error: float


def _load_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RecordingError(f"Could not read Telephone metadata: {path}") from error
    if not isinstance(value, dict):
        raise RecordingError(f"Telephone metadata must be an object: {path}")
    return value


def _episode_record(root: Path, episode_index: int) -> dict[str, Any]:
    path = root / "meta" / "telephone_episodes.jsonl"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as error:
        raise RecordingError(f"Could not read episode metadata: {path}") from error
    for line in lines:
        try:
            record = json.loads(line)
        except json.JSONDecodeError as error:
            raise RecordingError(f"Episode metadata is malformed: {path}") from error
        if record.get("episode_index") == episode_index:
            return record
    raise RecordingError(f"Dataset has no Telephone episode {episode_index}.")


def replay_episode(
    dataset_root: Path,
    *,
    episode_index: int = 0,
    render_mode: str | None = "human",
    realtime: bool = True,
) -> ReplayResult:
    root = Path(dataset_root).expanduser().resolve()
    recover_pending_episode(root)
    metadata = _load_json(root / "meta" / "telephone.json")
    if metadata.get("format") != "telephone.lerobot.v1" or metadata.get("fps") != 30:
        raise RecordingError("Dataset is not a supported 30 Hz Telephone LeRobot dataset.")
    episode = _episode_record(root, episode_index)
    environment_id = metadata.get("environment")
    robot_id = metadata.get("robot")
    dataset_name = metadata.get("dataset_name")
    observations = metadata.get("observations", ["state", "front"])
    if not isinstance(environment_id, str) or not isinstance(robot_id, str):
        raise RecordingError("Dataset metadata is missing environment or robot IDs.")
    if not isinstance(dataset_name, str):
        raise RecordingError("Dataset metadata is missing dataset_name.")
    if not isinstance(observations, list) or any(not isinstance(item, str) for item in observations):
        raise RecordingError("Dataset metadata has invalid observations.")

    from lerobot.datasets.lerobot_dataset import LeRobotDataset

    try:
        dataset = LeRobotDataset(repo_id=f"telephone/{dataset_name}", root=root, video_backend="pyav")
    except Exception as error:
        raise RecordingError(f"Could not open LeRobot dataset: {root}") from error
    episode_indices = np.asarray(dataset.hf_dataset["episode_index"], dtype=np.int64)
    frame_indices = np.flatnonzero(episode_indices == episode_index)
    if frame_indices.size == 0:
        raise RecordingError(f"LeRobot dataset has no frames for episode {episode_index}.")
    actions = [
        np.asarray(dataset.hf_dataset[int(index)]["action"], dtype=np.float32)
        for index in frame_indices
    ]
    recorded_states = [
        np.asarray(dataset.hf_dataset[int(index)]["observation.state"], dtype=np.float32)
        for index in frame_indices
    ]

    start = episode.get("start", {})
    seed = start.get("episode_seed", start.get("seed"))
    cube_position = start.get("initial_cube_position")
    reset_options = None if cube_position is None else {"cube_position": cube_position}
    # Replay under the controller that recorded the episode; episodes recorded
    # before the choice existed were all driven by the IK + joint PD controller.
    recorded_controller = start.get("controller")
    controller_id = (
        recorded_controller.get("id", DEFAULT_CONTROLLER)
        if isinstance(recorded_controller, dict)
        else DEFAULT_CONTROLLER
    )
    environment = make(
        environment=environment_id,
        robot=robot_id,
        observations=observations,
        render_mode=render_mode,
        max_episode_steps=None,
        terminate_on_success=False,
        controller=controller_id,
    )
    period = 1.0 / 30.0
    deadline = time.monotonic()
    try:
        environment.reset(seed=seed, options=reset_options)
        environment.settle()
        squared_error_sum = 0.0
        error_values = 0
        max_abs_error = 0.0
        for action, recorded_state in zip(actions, recorded_states, strict=True):
            replay_state = environment.get_robot_state()
            error = np.asarray(replay_state, dtype=np.float64) - recorded_state
            squared_error_sum += float(np.dot(error, error))
            error_values += int(error.size)
            max_abs_error = max(max_abs_error, float(np.max(np.abs(error))))
            environment.step(action)
            environment.render()
            if realtime:
                deadline += period
                remaining = deadline - time.monotonic()
                if remaining > 0:
                    time.sleep(remaining)
                else:
                    deadline = time.monotonic()
        final_recorded_state = episode.get("result", {}).get("final_observation_state")
        if final_recorded_state is not None:
            final_recorded_state = np.asarray(final_recorded_state, dtype=np.float32)
            replay_state = environment.get_robot_state()
            if final_recorded_state.shape != replay_state.shape:
                raise RecordingError("Episode final_observation_state has an invalid shape.")
            error = np.asarray(replay_state, dtype=np.float64) - final_recorded_state
            squared_error_sum += float(np.dot(error, error))
            error_values += int(error.size)
            max_abs_error = max(max_abs_error, float(np.max(np.abs(error))))
        task_state = environment.get_task_state()
        return ReplayResult(
            dataset_root=root,
            episode_index=episode_index,
            frames=len(actions),
            success=environment.is_success(),
            task_state=task_state,
            state_rmse=float(np.sqrt(squared_error_sum / error_values)),
            state_max_abs_error=max_abs_error,
        )
    finally:
        environment.close()
