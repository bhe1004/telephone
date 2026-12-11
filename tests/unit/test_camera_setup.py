from __future__ import annotations

import time
from collections import deque
from threading import Thread, get_ident

import numpy as np
import pytest

from telephone.environment import make
from telephone.errors import ProtocolError
from telephone.protocol.camera import parse_camera_configuration
from telephone.teleop.camera_setup import (
    KEY_DOWN,
    KEY_LEFT,
    KEY_RIGHT,
    KEY_UP,
    CameraPreview,
    CameraSetupController,
    OpenCvCameraWindow,
    PygameCameraWindow,
)
from telephone.teleop.webxr_session import WebXRTeleopRuntime


class _FakeWindow:
    def show(self, _frame, _lines=()):
        return None

    def read_key(self):
        return -1

    def close(self):
        return None


class _CaptureWindow(_FakeWindow):
    def __init__(self):
        self.frames = []
        self.lines = []

    def show(self, frame, lines=()):
        self.frames.append(frame.copy())
        self.lines.append(tuple(lines))


class _FakeCv2:
    """Minimal cv2 stand-in recording draw calls and replaying key codes."""

    WINDOW_AUTOSIZE = 1
    WINDOW_GUI_NORMAL = 16
    FONT_HERSHEY_SIMPLEX = 0
    LINE_AA = 16
    INTER_NEAREST = 0

    def __init__(self, key_codes=()):
        self.key_codes = deque(key_codes)
        self.shown = []
        self.windows = []
        self.destroyed = []

    def namedWindow(self, title, flags):
        self.windows.append((title, flags))

    def imshow(self, title, image):
        self.shown.append((title, np.asarray(image).copy()))

    def waitKeyEx(self, _delay):
        return self.key_codes.popleft() if self.key_codes else -1

    def waitKey(self, _delay):
        return -1

    def destroyWindow(self, title):
        self.destroyed.append(title)

    def resize(self, image, size, interpolation=0):
        width, height = size
        row_factor = height // image.shape[0]
        col_factor = width // image.shape[1]
        return np.repeat(np.repeat(image, row_factor, axis=0), col_factor, axis=1)

    def putText(self, *_args, **_kwargs):
        return None


def test_opencv_window_translates_backend_keys_to_shared_codes() -> None:
    fake = _FakeCv2(key_codes=[65361, 65362, 65363, 65364, ord("w"), 13, 27, 8, 65505, -1])
    window = OpenCvCameraWindow("keys", cv2_module=fake)
    assert window.read_key() == KEY_LEFT
    assert window.read_key() == KEY_UP
    assert window.read_key() == KEY_RIGHT
    assert window.read_key() == KEY_DOWN
    assert window.read_key() == ord("w")
    assert window.read_key() == 13
    assert window.read_key() == 27
    assert window.read_key() == 8
    assert window.read_key() == -1  # bare modifier keysym is ignored
    assert window.read_key() == -1  # no event


def test_opencv_window_converts_rgb_to_bgr_and_adds_label_strip() -> None:
    fake = _FakeCv2()
    window = OpenCvCameraWindow("frame", cv2_module=fake)
    frame = np.zeros((4, 6, 3), dtype=np.uint8)
    frame[..., 0] = 200  # pure red in RGB
    window.show(frame, ("line one", "line two"))
    window.show(frame)

    assert fake.windows == [("frame", fake.WINDOW_AUTOSIZE | fake.WINDOW_GUI_NORMAL)]
    with_labels = fake.shown[0][1]
    without_labels = fake.shown[1][1]
    # 2x upscale of the image, plus a label strip only on the first show.
    assert without_labels.shape == (8, 12, 3)
    assert with_labels.shape[0] > without_labels.shape[0]
    assert with_labels.shape[1] == without_labels.shape[1]
    # Red in RGB must land in the BGR blue channel for OpenCV.
    assert without_labels[0, 0, 2] == 200
    assert without_labels[0, 0, 0] == 0


def test_pygame_reads_physical_w_key_when_unicode_is_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SDL_VIDEODRIVER", "dummy")
    window = PygameCameraWindow("keyboard-test")
    try:
        window.show(np.zeros((16, 16, 3), dtype=np.uint8))
        pygame = window.pygame
        pygame.event.post(
            pygame.event.Event(
                pygame.KEYDOWN,
                key=pygame.K_w,
                unicode="",
                mod=pygame.KMOD_NONE,
            )
        )
        assert window.read_key() == ord("w")
    finally:
        window.close()


def test_camera_configuration_message_enforces_zero_to_three_unique_ids() -> None:
    parsed = parse_camera_configuration(
        {
            "type": "webxr_camera_config",
            "protocol_version": 1,
            "camera_ids": ["front", "side", "top"],
            "adjust": True,
        }
    )
    assert parsed.camera_ids == ("front", "side", "top")
    assert parsed.adjust is True

    with pytest.raises(ProtocolError, match="at least one"):
        parse_camera_configuration(
            {
                "type": "webxr_camera_config",
                "protocol_version": 1,
                "camera_ids": [],
                "adjust": True,
            }
        )
    with pytest.raises(ProtocolError, match="At most"):
        parse_camera_configuration(
            {
                "type": "webxr_camera_config",
                "protocol_version": 1,
                "camera_ids": ["a", "b", "c", "d"],
                "adjust": False,
            }
        )


def test_camera_setup_moves_and_confirms_each_camera_without_stepping_physics() -> None:
    env = make(
        environment="LiftCube-v0",
        robot="Franka-v0",
        observations=["state"],
        render_mode="rgb_array",
    )
    keys = deque([ord("w"), 13, 13])
    try:
        env.configure_cameras(("front", "side"))
        env.reset(seed=7)
        initial_time = float(env.scene.data.time)
        original = env.get_camera_pose("front")
        controller = CameraSetupController(
            env,
            window=_FakeWindow(),
            key_reader=lambda: keys.popleft(),
        )

        assert controller.run(("front", "side")) is True
        assert float(env.scene.data.time) == initial_time
        assert not np.allclose(
            env.get_camera_pose("front").position_world_m,
            original.position_world_m,
        )
        assert all(env.scene.model.geom_rgba[geom_id, 3] == 0.0 for geom_id in env._camera_marker_geom_ids)
    finally:
        env.close()


def test_preview_mosaic_uses_one_two_or_three_cached_frames() -> None:
    first = np.full((2, 3, 3), 1, dtype=np.uint8)
    second = np.full((2, 3, 3), 2, dtype=np.uint8)
    third = np.full((2, 3, 3), 3, dtype=np.uint8)

    assert CameraPreview._mosaic([first]).shape == (2, 3, 3)
    assert CameraPreview._mosaic([first, second]).shape == (2, 6, 3)
    mosaic = CameraPreview._mosaic([first, second, third])
    assert mosaic.shape == (4, 6, 3)
    np.testing.assert_array_equal(mosaic[2:, :3], third)


def test_canceling_camera_setup_restores_original_pose() -> None:
    env = make(
        environment="LiftCube-v0",
        robot="Franka-v0",
        observations=["state"],
        render_mode="rgb_array",
    )
    keys = deque([ord("w"), 27])
    try:
        env.configure_cameras(("front",))
        env.reset(seed=8)
        original = env.get_camera_pose("front")
        controller = CameraSetupController(
            env,
            window=_FakeWindow(),
            key_reader=lambda: keys.popleft(),
        )

        assert controller.run(("front",)) is False
        restored = env.get_camera_pose("front")
        np.testing.assert_allclose(restored.position_world_m, original.position_world_m)
        np.testing.assert_allclose(restored.quaternion_world_xyzw, original.quaternion_world_xyzw)
    finally:
        env.close()


def test_setup_window_arrow_rotates_camera_and_refreshes_preview() -> None:
    env = make(
        environment="LiftCube-v0",
        robot="Franka-v0",
        observations=["state"],
        render_mode="rgb_array",
    )
    window = _CaptureWindow()
    keys = deque([KEY_LEFT, 13])
    try:
        env.configure_cameras(("front",))
        env.reset(seed=9)
        original = env.get_camera_pose("front")
        controller = CameraSetupController(env, window=window, key_reader=keys.popleft)

        assert controller.run(("front",)) is True
        updated = env.get_camera_pose("front")
        np.testing.assert_allclose(updated.position_world_m, original.position_world_m)
        assert not np.allclose(
            updated.quaternion_world_xyzw,
            original.quaternion_world_xyzw,
        )
        assert len(window.frames) >= 2
        # Setup window shows only the selected camera view (no overview pane).
        assert window.frames[-1].shape == (256, 256, 3)
        assert np.mean(
            np.abs(window.frames[-1].astype(np.int16) - window.frames[0].astype(np.int16))
        ) > 1.0
        assert "update #1" in window.lines[-1][0]
        assert window.lines[-1][-1] != "render delta: 0.000"
    finally:
        env.close()


def test_webxr_dispatches_camera_gui_to_cli_thread() -> None:
    env = make(
        environment="LiftCube-v0",
        robot="Franka-v0",
        observations=["state"],
        render_mode="rgb_array",
    )
    setup_thread_ids = []

    class _Setup:
        def run(self, _camera_ids, *, stop_event):
            assert not stop_event.is_set()
            setup_thread_ids.append(get_ident())
            return True

    class _Runner:
        running = True

        def start(self):
            return None

        def stop(self):
            return None

    runtime = WebXRTeleopRuntime(
        environment=env,
        session_id="camera-main-thread-session",
        access_token="camera-main-thread-token",
        require_camera_configuration=True,
        gui_on_main_thread=True,
        camera_setup_factory=lambda _environment: _Setup(),
    )
    runtime._create_runner = lambda _recorder: _Runner()
    configuration = parse_camera_configuration(
        {
            "type": "webxr_camera_config",
            "protocol_version": 1,
            "camera_ids": ["front"],
            "adjust": True,
        }
    )
    result = []
    worker = Thread(target=lambda: result.append(runtime._configure_cameras_and_start(configuration)))
    worker.start()
    try:
        deadline = time.monotonic() + 2.0
        while runtime._main_thread_setup is None:
            if time.monotonic() >= deadline:
                raise AssertionError("Camera setup was not handed to the CLI thread.")
            time.sleep(0.005)
        cli_thread_id = get_ident()
        runtime.process_gui_events()
        worker.join(timeout=2.0)

        assert not worker.is_alive()
        assert result == [True]
        assert setup_thread_ids == [cli_thread_id]
    finally:
        runtime.stop()
        env.close()


def test_phone_end_session_stops_a_camera_setup_in_progress() -> None:
    env = make(
        environment="LiftCube-v0",
        robot="Franka-v0",
        observations=["state"],
        render_mode="rgb_array",
    )

    class _WaitingSetup:
        def run(self, _camera_ids, *, stop_event):
            deadline = time.monotonic() + 2.0
            while not stop_event.is_set():
                if time.monotonic() >= deadline:
                    raise AssertionError("Camera setup ignored the phone's End-session request.")
                time.sleep(0.005)
            return False

    runtime = WebXRTeleopRuntime(
        environment=env,
        session_id="camera-end-session",
        access_token="camera-end-session-token",
        require_camera_configuration=True,
        gui_on_main_thread=True,
        camera_setup_factory=lambda _environment: _WaitingSetup(),
    )
    configuration = parse_camera_configuration(
        {
            "type": "webxr_camera_config",
            "protocol_version": 1,
            "camera_ids": ["front"],
            "adjust": True,
        }
    )
    result = []
    worker = Thread(target=lambda: result.append(runtime._configure_cameras_and_start(configuration)))
    worker.start()
    try:
        deadline = time.monotonic() + 2.0
        while runtime._main_thread_setup is None:
            if time.monotonic() >= deadline:
                raise AssertionError("Camera setup was not handed to the CLI thread.")
            time.sleep(0.005)
        with runtime.session._lock:
            runtime.session._stop_requested = True
        runtime.process_gui_events()
        worker.join(timeout=2.0)

        assert not worker.is_alive()
        assert result == [False]
        assert runtime.stop_requested()
    finally:
        runtime.stop()
        env.close()
