"""Live strip chart of the measured contact force, for threshold tuning.

Choosing the vibration level edges needs the operator to see what force their
hand is actually producing; without it the only signal is whether the phone
buzzed, which is the very thing being calibrated.

The window is drawn with OpenCV's HighGUI rather than pygame/SDL: MuJoCo owns
the process's OpenGL context on the main thread, and an SDL window stops
presenting once that happens. This mirrors the camera preview for the same
reason.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from typing import Any

import numpy as np

WINDOW_NAME = "Telephone Contact Force"


@dataclass(frozen=True)
class ForcePlotConfig:
    width: int = 720
    height: int = 320
    #: Samples retained; at the 30 Hz control rate this is the visible time span.
    history: int = 300
    #: Starting y-axis top. The axis grows to fit peaks but never shrinks below this.
    initial_max_n: float = 20.0
    level_edges_n: tuple[float, ...] = (5.0, 15.0, 35.0)

    def __post_init__(self) -> None:
        if self.width < 200 or self.height < 120:
            raise ValueError("Force plot must be at least 200x120 pixels.")
        if self.history < 10:
            raise ValueError("Force plot needs at least 10 samples of history.")
        if not math.isfinite(self.initial_max_n) or self.initial_max_n <= 0.0:
            raise ValueError("initial_max_n must be finite and positive.")


class ForcePlot:
    """A rolling force trace with the vibration level edges drawn across it."""

    def __init__(self, config: ForcePlotConfig | None = None, *, cv2_module: Any | None = None) -> None:
        if cv2_module is None:
            import cv2

            cv2_module = cv2
        self.cv2 = cv2_module
        self.config = ForcePlotConfig() if config is None else config
        self._samples: deque[float] = deque(maxlen=self.config.history)
        self._axis_max = float(self.config.initial_max_n)
        self._opened = False
        self._closed = False
        self._status = ""
        self._peak_n = 0.0

    def record(self, force_n: float, *, status: str = "") -> None:
        value = float(force_n)
        if not math.isfinite(value) or value < 0.0:
            value = 0.0
        self._samples.append(value)
        self._status = status
        # Grow to fit a peak, with headroom, so a hard press stays on screen.
        self._axis_max = max(self._axis_max, value * 1.15)
        self._peak_n = max(self._peak_n, value)

    def pump(self) -> bool:
        """Draw one frame on the calling thread. False once the window is gone."""
        if self._closed:
            return False
        if not self._opened:
            self.cv2.namedWindow(WINDOW_NAME, self.cv2.WINDOW_AUTOSIZE)
            self._opened = True
        self.cv2.imshow(WINDOW_NAME, self._render())
        self.cv2.waitKey(1)
        try:
            visible = self.cv2.getWindowProperty(WINDOW_NAME, self.cv2.WND_PROP_VISIBLE)
        except self.cv2.error:
            visible = 0.0
        if visible < 1.0:
            self.close()
            return False
        return True

    def close(self) -> None:
        if self._opened and not self._closed:
            try:
                self.cv2.destroyWindow(WINDOW_NAME)
            except self.cv2.error:
                pass
        self._closed = True
        self._opened = False

    def _render(self) -> np.ndarray:
        width, height = self.config.width, self.config.height
        canvas = np.full((height, width, 3), 28, dtype=np.uint8)
        left, right, top, bottom = 62, width - 12, 26, height - 26
        plot_height = bottom - top

        def y_of(force: float) -> int:
            return int(bottom - (force / self._axis_max) * plot_height)

        self.cv2.rectangle(canvas, (left, top), (right, bottom), (70, 70, 70), 1)

        for index, edge in enumerate(self.config.level_edges_n):
            if edge >= self._axis_max:
                continue
            y = y_of(edge)
            self.cv2.line(canvas, (left, y), (right, y), (90, 140, 200), 1, self.cv2.LINE_AA)
            self.cv2.putText(canvas, f"L{index + 1} {edge:g}N", (4, y + 4),
                             self.cv2.FONT_HERSHEY_SIMPLEX, 0.38, (150, 190, 235), 1, self.cv2.LINE_AA)

        self.cv2.putText(canvas, f"{self._axis_max:.0f} N", (4, top + 4),
                         self.cv2.FONT_HERSHEY_SIMPLEX, 0.38, (170, 170, 170), 1, self.cv2.LINE_AA)
        self.cv2.putText(canvas, "0", (4, bottom + 4),
                         self.cv2.FONT_HERSHEY_SIMPLEX, 0.38, (170, 170, 170), 1, self.cv2.LINE_AA)

        if len(self._samples) >= 2:
            span = max(1, self.config.history - 1)
            points = np.array(
                [
                    (left + int((right - left) * index / span), y_of(value))
                    for index, value in enumerate(self._samples)
                ],
                dtype=np.int32,
            )
            self.cv2.polylines(canvas, [points.reshape(-1, 1, 2)], False,
                               (110, 230, 130), 2, self.cv2.LINE_AA)

        if self._peak_n > 0.0 and self._peak_n < self._axis_max:
            y = y_of(self._peak_n)
            self.cv2.line(canvas, (left, y), (right, y), (70, 190, 235), 1, self.cv2.LINE_AA)
            self.cv2.putText(canvas, f"peak {self._peak_n:.1f}N", (right - 96, y - 5),
                             self.cv2.FONT_HERSHEY_SIMPLEX, 0.40, (70, 190, 235), 1, self.cv2.LINE_AA)
        if self._samples:
            current = self._samples[-1]
            self.cv2.putText(canvas, f"{current:6.2f} N", (left + 8, top + 18),
                             self.cv2.FONT_HERSHEY_SIMPLEX, 0.62, (110, 230, 130), 2, self.cv2.LINE_AA)
        if self._status:
            self.cv2.putText(canvas, self._status, (left + 8, bottom - 8),
                             self.cv2.FONT_HERSHEY_SIMPLEX, 0.44, (200, 200, 200), 1, self.cv2.LINE_AA)
        return canvas
