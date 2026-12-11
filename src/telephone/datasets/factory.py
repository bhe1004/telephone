"""Coordinator-side recording composition."""

from __future__ import annotations

import subprocess
from dataclasses import fields
from pathlib import Path
from typing import Any

from telephone.coordinator.session_config import SessionConfig, SessionMode
from telephone.datasets.lerobot_writer import LeRobotDatasetWriter
from telephone.datasets.recorder import ActiveTimeRecorder
from telephone.envs.base.environment import TelephoneEnvironment
from telephone.version import __version__


def _git_revision() -> str | None:
    root = Path(__file__).resolve().parents[3]
    if not (root / ".git").exists():
        return None
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=root,
            check=True,
            capture_output=True,
            text=True,
            timeout=2.0,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    revision = result.stdout.strip()
    return revision if revision else None


def create_session_recorder(
    *,
    environment: TelephoneEnvironment,
    session_config: SessionConfig,
    dataset_root: Path,
    transport: str = "unknown",
    action_config: Any | None = None,
) -> ActiveTimeRecorder | None:
    if session_config.mode is not SessionMode.RECORD:
        return None
    assert session_config.dataset_name is not None
    assert session_config.task is not None
    assert session_config.episodes is not None
    git_revision = _git_revision()
    adapter_metadata = None
    if action_config is not None:
        # Every mapping setting, so an episode records exactly how the operator's
        # motion was scaled, smoothed and speed-limited.
        adapter_metadata = {
            item.name: (
                value.tolist() if hasattr(value := getattr(action_config, item.name), "tolist") else value
            )
            for item in fields(action_config)
        }
    writer = LeRobotDatasetWriter(
        root=dataset_root / session_config.dataset_name,
        dataset_name=session_config.dataset_name,
        robot_type=session_config.robot,
        observation_spec=environment.observation_spec,
        dataset_metadata={
            "telephone_version": __version__,
            "git_revision": git_revision,
            "environment": session_config.environment,
            "robot": session_config.robot,
            "observations": [option.id for option in environment.observation_spec],
            "dataset_profile": session_config.dataset_profile,
            "target_episodes": session_config.episodes,
        },
    )
    return ActiveTimeRecorder(
        environment=environment,
        writer=writer,
        task=session_config.task,
        target_episodes=session_config.episodes,
        session_metadata={
            "telephone_version": __version__,
            "git_revision": git_revision,
            "protocol_version": session_config.protocol_version,
            "session_config_version": session_config.session_config_version,
            "transport": transport,
            "adapter": adapter_metadata,
            "app_version": None,
        },
    )
