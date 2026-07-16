"""Dataset writer protocol kept independent from LeRobot imports."""

from __future__ import annotations

from typing import Any, Protocol

import numpy as np


class DatasetWriter(Protocol):
    root: Any

    @property
    def episodes_written(self) -> int: ...

    def start_episode(self, task: str, metadata: dict[str, Any]) -> None: ...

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
    ) -> None: ...

    def finish_episode(self, metadata: dict[str, Any]) -> None: ...

    def abort_episode(self) -> None: ...

    def close(self) -> None: ...
