from __future__ import annotations

import numpy as np
import pytest

from telephone.teleop.force_plot import ForcePlot, ForcePlotConfig


class _FakeCv2:
    error = RuntimeError
    FONT_HERSHEY_SIMPLEX = 0
    LINE_AA = 16
    WINDOW_AUTOSIZE = 1
    WND_PROP_VISIBLE = 4

    def __init__(self) -> None:
        self.shown: list[np.ndarray] = []
        self.destroyed: list[str] = []
        self.visible = 1.0

    def namedWindow(self, *args, **kwargs) -> None:  # noqa: N802 - OpenCV spelling
        return None

    def imshow(self, name, image) -> None:
        self.shown.append(image)

    def waitKey(self, delay):  # noqa: N802
        return -1

    def getWindowProperty(self, name, prop):  # noqa: N802
        return self.visible

    def destroyWindow(self, name) -> None:  # noqa: N802
        self.destroyed.append(name)

    def rectangle(self, *args, **kwargs) -> None: ...
    def line(self, *args, **kwargs) -> None: ...
    def polylines(self, *args, **kwargs) -> None: ...
    def putText(self, *args, **kwargs) -> None: ...  # noqa: N802


def _plot(**kwargs):
    fake = _FakeCv2()
    return ForcePlot(ForcePlotConfig(**kwargs), cv2_module=fake), fake


class TestForcePlot:
    def test_axis_grows_to_keep_a_hard_press_on_screen(self) -> None:
        plot, _ = _plot(initial_max_n=20.0)

        plot.record(60.0)

        assert plot._axis_max > 60.0

    def test_axis_never_shrinks_below_its_starting_range(self) -> None:
        # A quiet stretch must not zoom in until light contacts fill the window.
        plot, _ = _plot(initial_max_n=20.0)

        for _ in range(50):
            plot.record(0.4)

        assert plot._axis_max == pytest.approx(20.0)

    def test_non_finite_samples_are_recorded_as_no_contact(self) -> None:
        plot, _ = _plot()

        plot.record(float("nan"))
        plot.record(-3.0)

        assert list(plot._samples) == [0.0, 0.0]

    def test_history_is_bounded(self) -> None:
        plot, _ = _plot(history=10)

        for value in range(40):
            plot.record(float(value))

        assert len(plot._samples) == 10

    def test_closing_the_window_stops_the_plot(self) -> None:
        plot, fake = _plot()
        plot.record(5.0)
        assert plot.pump() is True

        fake.visible = 0.0

        assert plot.pump() is False
        assert plot.pump() is False
        assert fake.destroyed == ["Telephone Contact Force"]
