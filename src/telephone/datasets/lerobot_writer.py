"""LeRobot 0.4.4 adapter and on-disk Telephone metadata."""

from __future__ import annotations

import json
import os
import shutil
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

import numpy as np

from telephone.envs.base.specs import ObservationOption
from telephone.errors import RecordingError

LEROBOT_VERSION = "0.4.4"
RECORDING_FPS = 30
MIN_FREE_BYTES = 128 * 1024 * 1024
DISK_CHECK_INTERVAL_FRAMES = 30
PENDING_EPISODE_FILENAME = "telephone_pending_episode.json"


def _json_value(value: Any) -> Any:
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    return value


class LeRobotDatasetWriter:
    """Lossless single-session writer for one new local LeRobot dataset."""

    def __init__(
        self,
        *,
        root: Path,
        dataset_name: str,
        robot_type: str,
        observation_spec: tuple[ObservationOption, ...],
        dataset_metadata: dict[str, Any],
        fps: int = RECORDING_FPS,
        use_videos: bool = True,
        action_shape: tuple[int, ...] = (7,),
        action_names: tuple[str, ...] | None = None,
    ) -> None:
        if fps != RECORDING_FPS:
            raise RecordingError(f"Telephone v1 datasets require fps={RECORDING_FPS}, got {fps}.")
        self.root = Path(root).expanduser().resolve()
        if self.root.exists():
            raise RecordingError(
                f"Dataset path already exists: {self.root}",
                hint="Choose a new dataset name; Telephone never overwrites recorded data.",
            )
        try:
            self.root.parent.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise RecordingError(f"Could not create dataset parent directory: {self.root.parent}.") from error
        self._ensure_disk_reserve(self.root.parent)
        try:
            installed_lerobot = version("lerobot")
        except PackageNotFoundError as error:
            raise RecordingError(
                f"Telephone requires lerobot=={LEROBOT_VERSION}, but LeRobot is not installed.",
                hint="Install the pinned Telephone dependencies and run `telephone doctor`.",
            ) from error
        if installed_lerobot != LEROBOT_VERSION:
            raise RecordingError(
                f"Telephone requires lerobot=={LEROBOT_VERSION}; found {installed_lerobot}.",
                hint="Install the pinned Telephone dependencies and run `telephone doctor`.",
            )

        from lerobot.datasets.lerobot_dataset import LeRobotDataset

        features = self._features(
            observation_spec,
            use_videos=use_videos,
            action_shape=tuple(action_shape),
            action_names=action_names,
        )
        try:
            self._dataset = LeRobotDataset.create(
                repo_id=f"telephone/{dataset_name}",
                fps=fps,
                features=features,
                root=self.root,
                robot_type=robot_type,
                use_videos=use_videos,
                video_backend="pyav" if use_videos else None,
                encoder_threads=1 if use_videos else None,
            )
        except Exception as error:
            if self.root.is_dir():
                shutil.rmtree(self.root)
            raise RecordingError(f"Could not create LeRobot dataset at {self.root}.") from error

        self._task: str | None = None
        self._episode_metadata: dict[str, Any] | None = None
        self._episode_frames = 0
        self._episodes_written = 0
        self._closed = False
        self._episode_records: list[dict[str, Any]] = []
        self._pending_record: dict[str, Any] | None = None
        self._pending_episode_saved = False
        try:
            self._write_json_atomic(
                self.root / "meta" / "telephone.json",
                {
                    "format": "telephone.lerobot.v1",
                    "lerobot_version": LEROBOT_VERSION,
                    "fps": fps,
                    "dataset_name": dataset_name,
                    **dataset_metadata,
                },
            )
        except Exception:
            if self.root.is_dir():
                shutil.rmtree(self.root)
            raise

    @staticmethod
    def _features(
        observation_spec: tuple[ObservationOption, ...],
        *,
        use_videos: bool,
        action_shape: tuple[int, ...] = (7,),
        action_names: tuple[str, ...] | None = None,
    ) -> dict[str, dict[str, Any]]:
        features: dict[str, dict[str, Any]] = {
            "action": {
                "dtype": "float32",
                "shape": action_shape,
                "names": None if action_names is None else list(action_names),
            },
            "telephone.control_timestamp_ns": {
                "dtype": "int64",
                "shape": (1,),
                "names": ["control_timestamp_ns"],
            },
            "telephone.segment_index": {
                "dtype": "int64",
                "shape": (1,),
                "names": ["segment_index"],
            },
            "next.reward": {"dtype": "float32", "shape": (1,), "names": None},
            "next.done": {"dtype": "bool", "shape": (1,), "names": None},
            "telephone.success": {"dtype": "bool", "shape": (1,), "names": None},
        }
        for option in observation_spec:
            if option.dtype == np.dtype(np.uint8) and len(option.shape) == 3:
                height, width, channels = option.shape
                if channels != 3:
                    raise RecordingError(f"Image observation {option.id!r} must have three channels.")
                features[option.dataset_key] = {
                    "dtype": "video" if use_videos else "image",
                    "shape": (channels, height, width),
                    "names": ["channels", "height", "width"],
                }
            else:
                features[option.dataset_key] = {
                    "dtype": option.dtype.name,
                    "shape": option.shape,
                    "names": None,
                }
        return features

    @property
    def episodes_written(self) -> int:
        return self._episodes_written

    def start_episode(self, task: str, metadata: dict[str, Any]) -> None:
        self._ensure_open()
        if self._task is not None:
            raise RecordingError("A dataset episode is already active.")
        if not isinstance(task, str) or not task.strip():
            raise RecordingError("Episode task must be a non-empty string.")
        self._ensure_disk_reserve(self.root)
        self._task = task.strip()
        self._episode_metadata = _json_value(metadata)
        self._episode_frames = 0

    def add_frame(
        self,
        observation: dict[str, np.ndarray],
        action: np.ndarray,
        *,
        control_timestamp_ns: int,
        segment_index: int,
        reward: float,
        terminated: bool,
        truncated: bool,
        success: bool,
    ) -> None:
        self._ensure_open()
        if self._task is None:
            raise RecordingError("Start an episode before adding frames.")
        if self._episode_frames % DISK_CHECK_INTERVAL_FRAMES == 0:
            self._ensure_disk_reserve(self.root)
        frame: dict[str, Any] = {
            key: np.asarray(value).copy() for key, value in observation.items()
        }
        frame.update(
            {
                "action": np.asarray(action, dtype=np.float32).copy(),
                "telephone.control_timestamp_ns": np.array([control_timestamp_ns], dtype=np.int64),
                "telephone.segment_index": np.array([segment_index], dtype=np.int64),
                "next.reward": np.array([reward], dtype=np.float32),
                "next.done": np.array([terminated or truncated], dtype=np.bool_),
                "telephone.success": np.array([success], dtype=np.bool_),
                "task": self._task,
            }
        )
        try:
            self._dataset.add_frame(frame)
        except Exception as error:
            raise RecordingError("LeRobot rejected a Telephone dataset frame.") from error
        self._episode_frames += 1

    def finish_episode(self, metadata: dict[str, Any]) -> None:
        self._ensure_open()
        if self._task is None or self._episode_metadata is None:
            raise RecordingError("No dataset episode is active.")
        if self._episode_frames == 0:
            raise RecordingError("An empty episode cannot be saved.")
        self._ensure_disk_reserve(self.root)
        if self._pending_record is None:
            record = {
                "episode_index": self._episodes_written,
                "frames": self._episode_frames,
                "task": self._task,
                "start": self._episode_metadata,
                "result": _json_value(metadata),
            }
            self._write_json_atomic(self._pending_path, record)
            self._pending_record = record
        if not self._pending_episode_saved:
            try:
                self._dataset.save_episode(parallel_encoding=False)
            except Exception as error:
                raise RecordingError("Could not commit the current LeRobot episode.") from error
            self._pending_episode_saved = True
        self._complete_pending_commit()

    def _complete_pending_commit(self) -> None:
        assert self._pending_record is not None
        candidate_records = [*self._episode_records, self._pending_record]
        self._write_episode_records(candidate_records)
        self._episode_records = candidate_records
        self._episodes_written += 1
        self._task = None
        self._episode_metadata = None
        self._episode_frames = 0
        self._pending_record = None
        self._pending_episode_saved = False
        self._remove_pending_journal()

    def abort_episode(self) -> None:
        if self._closed or self._task is None:
            return
        if self._pending_episode_saved:
            raise RecordingError(
                "The LeRobot episode is already committed and cannot be discarded.",
                hint="Retry Save to finish the Telephone metadata commit.",
            )
        try:
            self._dataset.clear_episode_buffer(delete_images=True)
        except Exception as error:
            raise RecordingError("Could not discard the current LeRobot episode buffer.") from error
        finally:
            self._task = None
            self._episode_metadata = None
            self._episode_frames = 0
            self._pending_record = None
            self._pending_episode_saved = False
            self._remove_pending_journal()

    def close(self) -> None:
        if self._closed:
            return
        if self._task is not None:
            if self._pending_episode_saved:
                self._complete_pending_commit()
            else:
                self.abort_episode()
        try:
            self._dataset.finalize()
        except Exception as error:
            raise RecordingError("Could not finalize the LeRobot dataset.") from error
        finally:
            self._closed = True
        if self._episodes_written == 0 and self.root.is_dir():
            shutil.rmtree(self.root)

    @property
    def _pending_path(self) -> Path:
        return self.root / "meta" / PENDING_EPISODE_FILENAME

    def _write_episode_records(self, records: list[dict[str, Any]]) -> None:
        path = self.root / "meta" / "telephone_episodes.jsonl"
        temporary = path.with_suffix(path.suffix + ".tmp")
        try:
            with temporary.open("w", encoding="utf-8") as file:
                for record in records:
                    file.write(json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n")
                file.flush()
                os.fsync(file.fileno())
            temporary.replace(path)
            self._fsync_directory(path.parent)
        except OSError as error:
            raise RecordingError(
                "Could not commit Telephone episode metadata.",
                hint="Free disk space if needed, then retry Save.",
            ) from error

    @staticmethod
    def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        try:
            with temporary.open("w", encoding="utf-8") as file:
                json.dump(_json_value(payload), file, indent=2, sort_keys=True)
                file.write("\n")
                file.flush()
                os.fsync(file.fileno())
            temporary.replace(path)
            LeRobotDatasetWriter._fsync_directory(path.parent)
        except OSError as error:
            raise RecordingError(f"Could not atomically write dataset metadata: {path}.") from error

    def _remove_pending_journal(self) -> None:
        try:
            self._pending_path.unlink(missing_ok=True)
            self._fsync_directory(self._pending_path.parent)
        except OSError:
            # A stale journal is safe: recovery checks for an existing episode
            # record before removing it.
            pass

    @staticmethod
    def _ensure_disk_reserve(path: Path) -> None:
        try:
            free_bytes = shutil.disk_usage(path).free
        except OSError as error:
            raise RecordingError(f"Could not check free disk space under {path}.") from error
        if free_bytes < MIN_FREE_BYTES:
            raise RecordingError(
                f"Not enough free disk space under {path}.",
                hint="Free at least 128 MiB, then retry the current recording operation.",
            )

    @staticmethod
    def _fsync_directory(path: Path) -> None:
        try:
            descriptor = os.open(path, os.O_RDONLY)
        except OSError:
            return
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def _ensure_open(self) -> None:
        if self._closed:
            raise RecordingError("Dataset writer is closed.")


def recover_pending_episode(root: Path) -> bool:
    """Repair Telephone metadata after LeRobot committed but the process stopped early."""
    dataset_root = Path(root).expanduser().resolve()
    pending_path = dataset_root / "meta" / PENDING_EPISODE_FILENAME
    if not pending_path.is_file():
        return False
    try:
        pending = json.loads(pending_path.read_text(encoding="utf-8"))
        info = json.loads((dataset_root / "meta" / "info.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RecordingError(
            f"Could not read pending dataset recovery metadata under {dataset_root}."
        ) from error
    if not isinstance(pending, dict) or not isinstance(pending.get("episode_index"), int):
        raise RecordingError("Pending Telephone episode metadata is malformed.")
    episode_index = int(pending["episode_index"])
    episodes_path = dataset_root / "meta" / "telephone_episodes.jsonl"
    records: list[dict[str, Any]] = []
    if episodes_path.exists():
        try:
            for line in episodes_path.read_text(encoding="utf-8").splitlines():
                value = json.loads(line)
                if not isinstance(value, dict):
                    raise ValueError
                records.append(value)
        except (OSError, json.JSONDecodeError, ValueError) as error:
            raise RecordingError(
                "Telephone episode metadata is malformed and cannot be recovered."
            ) from error
    if not any(record.get("episode_index") == episode_index for record in records):
        total_episodes = info.get("total_episodes")
        if isinstance(total_episodes, bool) or not isinstance(total_episodes, int):
            raise RecordingError("LeRobot info.json has no valid total_episodes value.")
        if total_episodes <= episode_index:
            raise RecordingError(
                "The pending episode was not committed by LeRobot and cannot be recovered.",
                hint="Keep the dataset for inspection; do not treat the pending episode as complete.",
            )
        records.append(pending)
        temporary = episodes_path.with_suffix(episodes_path.suffix + ".tmp")
        try:
            with temporary.open("w", encoding="utf-8") as file:
                for record in records:
                    file.write(json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n")
                file.flush()
                os.fsync(file.fileno())
            temporary.replace(episodes_path)
            LeRobotDatasetWriter._fsync_directory(episodes_path.parent)
        except OSError as error:
            raise RecordingError("Could not write recovered Telephone episode metadata.") from error
    try:
        pending_path.unlink()
        LeRobotDatasetWriter._fsync_directory(pending_path.parent)
    except OSError as error:
        raise RecordingError("Recovered the episode but could not remove its pending journal.") from error
    return True
