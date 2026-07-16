"""PC-side camera adjustment and non-blocking live preview."""

from __future__ import annotations

import os
import warnings
from collections.abc import Callable
from threading import Event, Thread
from typing import Any, Protocol

import numpy as np

from telephone.control.pose_utils import rotation_vector_to_matrix
from telephone.envs.base.camera import CameraPose
from telephone.envs.base.environment import TelephoneEnvironment
from telephone.errors import ConfigurationError


class CameraWindow(Protocol):
    def show(self, frame: np.ndarray, lines: tuple[str, ...] = ()) -> None: ...

    def read_key(self) -> int: ...

    def close(self) -> None: ...


# GUI backends use overlapping integer codes (the old arrow aliases collide
# with ASCII Q/S/R/T), so camera commands use backend-independent values.
KEY_LEFT = 0x110001
KEY_UP = 0x110002
KEY_RIGHT = 0x110003
KEY_DOWN = 0x110004


class OpenCvCameraWindow:
    """OpenCV/Qt GUI backend that coexists with MuJoCo's OpenGL windows.

    pygame/SDL cannot share a process with MuJoCo's GLFW rendering: once MuJoCo
    makes its GL context current on the main thread, the SDL window stops
    presenting and the preview freezes even though ``show`` keeps receiving
    fresh frames. OpenCV's HighGUI (built here against Qt, ``QT OpenGL
    support: NO``) draws through Qt/X11 without an OpenGL context, so it repaints
    correctly next to the passive MuJoCo viewer.
    """

    # waitKeyEx returns X11 keysyms for arrows under the Qt/GTK backends and the
    # historical Win32 codes on Windows; normalize both to backend-independent
    # values so the controller stays GUI-agnostic.
    _ARROW_KEYS = {
        65361: KEY_LEFT,
        2424832: KEY_LEFT,
        65362: KEY_UP,
        2490368: KEY_UP,
        65363: KEY_RIGHT,
        2555904: KEY_RIGHT,
        65364: KEY_DOWN,
        2621440: KEY_DOWN,
    }

    def __init__(self, title: str, *, cv2_module: Any | None = None) -> None:
        if cv2_module is None:
            import cv2

            cv2_module = cv2
        self.cv2 = cv2_module
        self.title = title
        self._created = False

    def show(self, frame: np.ndarray, lines: tuple[str, ...] = ()) -> None:
        cv2 = self.cv2
        if not self._created:
            cv2.namedWindow(self.title, cv2.WINDOW_AUTOSIZE | cv2.WINDOW_GUI_NORMAL)
            self._created = True
        cv2.imshow(self.title, self._compose(frame, lines))
        # imshow only paints while HighGUI pumps its event loop; read_key's
        # waitKeyEx does that on the very next controller iteration, so avoid a
        # waitKey here that could swallow the user's keypress.

    def read_key(self) -> int:
        code = int(self.cv2.waitKeyEx(15))
        if code < 0:
            return -1
        if code in self._ARROW_KEYS:
            return self._ARROW_KEYS[code]
        if code < 256:
            return code
        # Unmapped extended keys (function keys, bare modifiers) are ignored.
        return -1

    def close(self) -> None:
        if not self._created:
            return
        self.cv2.destroyWindow(self.title)
        # Let Qt process the destroy request so the window actually disappears.
        self.cv2.waitKey(1)
        self._created = False

    def _compose(self, frame: np.ndarray, lines: tuple[str, ...]) -> np.ndarray:
        cv2 = self.cv2
        image = np.ascontiguousarray(frame[:, :, ::-1])  # RGB -> BGR for OpenCV
        image = cv2.resize(
            image,
            (image.shape[1] * 2, image.shape[0] * 2),
            interpolation=cv2.INTER_NEAREST,
        )
        if not lines:
            return image
        strip = np.full((24 * len(lines) + 16, image.shape[1], 3), (23, 17, 13), dtype=np.uint8)
        for row, line in enumerate(lines):
            cv2.putText(
                strip,
                line,
                (8, 24 * row + 22),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.5,
                (246, 240, 235),
                1,
                cv2.LINE_AA,
            )
        return np.concatenate((image, strip), axis=0)


class PygameCameraWindow:
    """Small GUI backend that coexists with LeRobot's headless OpenCV dependency."""

    def __init__(self, title: str, *, pygame_module: Any | None = None) -> None:
        if pygame_module is None:
            os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
            with warnings.catch_warnings():
                warnings.filterwarnings(
                    "ignore",
                    message="pkg_resources is deprecated as an API.*",
                    category=UserWarning,
                )
                import pygame

            pygame_module = pygame
        self.pygame = pygame_module
        self.title = title
        self._screen = None
        self._clock = None
        self._font = None

    def show(self, frame: np.ndarray, lines: tuple[str, ...] = ()) -> None:
        pygame = self.pygame
        if self._screen is None:
            pygame.display.init()
            pygame.font.init()
            width = max(512, int(frame.shape[1]) * 2)
            height = int(frame.shape[0]) * 2 + (24 * len(lines) + 16 if lines else 0)
            self._screen = pygame.display.set_mode((width, height))
            pygame.display.set_caption(self.title)
            pygame.key.set_repeat(250, 40)
            pygame.key.start_text_input()
            self._clock = pygame.time.Clock()
            self._font = pygame.font.Font(None, 22)
        assert self._screen is not None
        surface = pygame.surfarray.make_surface(np.transpose(frame, (1, 0, 2)))
        target_width = self._screen.get_width()
        target_height = target_width * frame.shape[0] // frame.shape[1]
        surface = pygame.transform.smoothscale(surface, (target_width, target_height))
        self._screen.fill((13, 17, 23))
        self._screen.blit(surface, (0, 0))
        assert self._font is not None
        for row, line in enumerate(lines):
            label = self._font.render(line, True, (235, 240, 246))
            self._screen.blit(label, (8, target_height + 8 + row * 24))
        pygame.display.flip()
        pygame.event.pump()
        focus = "keyboard ready" if pygame.key.get_focused() else "click this window"
        pygame.display.set_caption(f"{self.title} — {focus}")

    def read_key(self) -> int:
        pygame = self.pygame
        if self._clock is not None:
            self._clock.tick(60)
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                return 27
            if event.type != pygame.KEYDOWN:
                continue
            special = {
                pygame.K_RETURN: 13,
                pygame.K_ESCAPE: 27,
                pygame.K_BACKSPACE: 8,
                pygame.K_LEFT: KEY_LEFT,
                pygame.K_UP: KEY_UP,
                pygame.K_RIGHT: KEY_RIGHT,
                pygame.K_DOWN: KEY_DOWN,
            }
            if event.key in special:
                return special[event.key]
            letters = {
                pygame.K_w: "w",
                pygame.K_a: "a",
                pygame.K_s: "s",
                pygame.K_d: "d",
                pygame.K_q: "q",
                pygame.K_e: "e",
                pygame.K_z: "z",
                pygame.K_x: "x",
            }
            if event.key in letters:
                character = letters[event.key]
                if getattr(event, "mod", pygame.key.get_mods()) & pygame.KMOD_SHIFT:
                    character = character.upper()
                return ord(character)
            text = getattr(event, "unicode", "")
            if len(text) == 1:
                return ord(text)
        return -1

    def close(self) -> None:
        if self._screen is None:
            return
        self.pygame.key.stop_text_input()
        self.pygame.display.quit()
        self._screen = None


def _quaternion_xyzw_to_matrix(quaternion: np.ndarray) -> np.ndarray:
    x, y, z, w = np.asarray(quaternion, dtype=np.float64)
    norm = float(np.linalg.norm([x, y, z, w]))
    x, y, z, w = np.array([x, y, z, w], dtype=np.float64) / norm
    return np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
        ],
        dtype=np.float64,
    )


def _matrix_to_quaternion_xyzw(rotation: np.ndarray) -> np.ndarray:
    matrix = np.asarray(rotation, dtype=np.float64)
    trace = float(np.trace(matrix))
    if trace > 0.0:
        scale = np.sqrt(trace + 1.0) * 2.0
        quaternion = np.array(
            [
                (matrix[2, 1] - matrix[1, 2]) / scale,
                (matrix[0, 2] - matrix[2, 0]) / scale,
                (matrix[1, 0] - matrix[0, 1]) / scale,
                0.25 * scale,
            ]
        )
    else:
        diagonal = np.diag(matrix)
        index = int(np.argmax(diagonal))
        if index == 0:
            scale = np.sqrt(1.0 + matrix[0, 0] - matrix[1, 1] - matrix[2, 2]) * 2.0
            quaternion = np.array(
                [
                    0.25 * scale,
                    (matrix[0, 1] + matrix[1, 0]) / scale,
                    (matrix[0, 2] + matrix[2, 0]) / scale,
                    (matrix[2, 1] - matrix[1, 2]) / scale,
                ]
            )
        elif index == 1:
            scale = np.sqrt(1.0 + matrix[1, 1] - matrix[0, 0] - matrix[2, 2]) * 2.0
            quaternion = np.array(
                [
                    (matrix[0, 1] + matrix[1, 0]) / scale,
                    0.25 * scale,
                    (matrix[1, 2] + matrix[2, 1]) / scale,
                    (matrix[0, 2] - matrix[2, 0]) / scale,
                ]
            )
        else:
            scale = np.sqrt(1.0 + matrix[2, 2] - matrix[0, 0] - matrix[1, 1]) * 2.0
            quaternion = np.array(
                [
                    (matrix[0, 2] + matrix[2, 0]) / scale,
                    (matrix[1, 2] + matrix[2, 1]) / scale,
                    0.25 * scale,
                    (matrix[1, 0] - matrix[0, 1]) / scale,
                ]
            )
    return quaternion / np.linalg.norm(quaternion)


class CameraSetupController:
    WINDOW_NAME = "Telephone Camera Setup"

    def __init__(
        self,
        environment: TelephoneEnvironment,
        *,
        window: CameraWindow | None = None,
        key_reader: Callable[[], int] | None = None,
    ) -> None:
        self.environment = environment
        self.window = OpenCvCameraWindow(self.WINDOW_NAME) if window is None else window
        self._key_reader = key_reader

    def run(self, camera_ids: tuple[str, ...], *, stop_event: Event | None = None) -> bool:
        if not camera_ids:
            return True
        stop = Event() if stop_event is None else stop_event
        index = 0
        originals = {camera_id: self.environment.get_camera_pose(camera_id) for camera_id in camera_ids}
        revisions = {camera_id: 0 for camera_id in camera_ids}
        displayed_frames: dict[str, np.ndarray] = {}
        displayed_index: int | None = None
        completed = False
        try:
            while 0 <= index < len(camera_ids) and not stop.is_set():
                camera_id = camera_ids[index]
                pose = self.environment.get_camera_pose(camera_id)
                if displayed_index != index:
                    displayed_frames[camera_id] = self._show_pose(
                        camera_id,
                        index,
                        len(camera_ids),
                        pose,
                        revision=revisions[camera_id],
                    )
                    displayed_index = index
                key = self._read_key()
                if key in {13, 10}:
                    index += 1
                    continue
                if key in {8, 127}:
                    index = max(0, index - 1)
                    continue
                if key == 27:
                    return False
                updated = self._updated_pose(pose, key)
                if updated is not None:
                    try:
                        self.environment.set_camera_pose(camera_id, updated)
                    except ConfigurationError:
                        pass
                    else:
                        # Refresh synchronously in the same key event. Do not
                        # depend on the next event-loop iteration to repaint.
                        revisions[camera_id] += 1
                        previous = displayed_frames[camera_id]
                        displayed_frames[camera_id] = self._show_pose(
                            camera_id,
                            index,
                            len(camera_ids),
                            updated,
                            revision=revisions[camera_id],
                            previous_frame=previous,
                        )
            completed = index == len(camera_ids)
            return completed
        finally:
            if not completed:
                for camera_id, original in originals.items():
                    self.environment.set_camera_pose(camera_id, original)
            self.environment.set_camera_setup_marker(None)
            self.environment.close_human_viewer()
            self.window.close()

    def _read_key(self) -> int:
        return int(self._key_reader()) if self._key_reader is not None else self.window.read_key()

    def _show_pose(
        self,
        camera_id: str,
        index: int,
        total: int,
        pose: CameraPose,
        *,
        revision: int,
        previous_frame: np.ndarray | None = None,
    ) -> np.ndarray:
        # The fixed overview + red marker live in the MuJoCo window, so the
        # setup window shows only the selected camera's own view.
        self.environment.set_camera_setup_marker(pose)
        frame = self.environment.camera_frame(camera_id)
        self.environment.render()
        frame_delta = (
            None
            if previous_frame is None
            else float(
                np.mean(
                    np.abs(frame.astype(np.int16) - previous_frame.astype(np.int16))
                )
            )
        )
        self.window.show(
            frame,
            self._labels(
                camera_id,
                index,
                total,
                pose,
                revision=revision,
                frame_delta=frame_delta,
            ),
        )
        return frame

    @staticmethod
    def _labels(
        camera_id: str,
        index: int,
        total: int,
        pose: CameraPose,
        *,
        revision: int,
        frame_delta: float | None,
    ) -> tuple[str, ...]:
        return (
            f"Camera {index + 1}/{total}: {camera_id} | update #{revision}",
            "This window: selected camera view | red marker is in the MuJoCo window",
            "Keyboard focus: Telephone Camera Setup window",
            "WASD move | Q/E up/down | arrows pitch/yaw | Z/X roll",
            "Shift here = fine | Enter confirm | Backspace previous | Esc cancel",
            "position: " + " ".join(f"{value:+.3f}" for value in pose.position_world_m),
            "render delta: initial" if frame_delta is None else f"render delta: {frame_delta:.3f}",
        )

    def _updated_pose(self, pose: CameraPose, key: int) -> CameraPose | None:
        character = chr(key) if 0 <= key < 256 else ""
        fine = character.isupper()
        character = character.lower()
        translation_step = 0.01 if fine else 0.05
        rotation_step = np.deg2rad(2.0 if fine else 5.0)
        rotation = _quaternion_xyzw_to_matrix(pose.quaternion_world_xyzw)
        position = pose.position_world_m.copy()
        if character == "w":
            position -= translation_step * rotation[:, 2]
        elif character == "s":
            position += translation_step * rotation[:, 2]
        elif character == "a":
            position -= translation_step * rotation[:, 0]
        elif character == "d":
            position += translation_step * rotation[:, 0]
        elif character == "q":
            position[2] += translation_step
        elif character == "e":
            position[2] -= translation_step
        else:
            axis = self._rotation_axis_for_key(key, character)
            if axis is None:
                return None
            axis_vector, sign = axis
            rotation = rotation @ rotation_vector_to_matrix(axis_vector * rotation_step * sign)
        return CameraPose(position, _matrix_to_quaternion_xyzw(rotation))

    @staticmethod
    def _rotation_axis_for_key(key: int, character: str) -> tuple[np.ndarray, float] | None:
        if key in {KEY_LEFT, 2424832}:
            return np.array([0.0, 1.0, 0.0]), 1.0
        if key in {KEY_RIGHT, 2555904}:
            return np.array([0.0, 1.0, 0.0]), -1.0
        if key in {KEY_UP, 2490368}:
            return np.array([1.0, 0.0, 0.0]), 1.0
        if key in {KEY_DOWN, 2621440}:
            return np.array([1.0, 0.0, 0.0]), -1.0
        if character == "z":
            return np.array([0.0, 0.0, 1.0]), 1.0
        if character == "x":
            return np.array([0.0, 0.0, 1.0]), -1.0
        return None


class CameraPreview:
    WINDOW_NAME = "Telephone Cameras"

    def __init__(
        self,
        environment: TelephoneEnvironment,
        *,
        window_factory: Callable[[str], CameraWindow] = OpenCvCameraWindow,
    ) -> None:
        self.environment = environment
        self._window_factory = window_factory
        self._stop = Event()
        self._thread: Thread | None = None
        self._window: CameraWindow | None = None
        self._threaded = True

    def start(self, *, threaded: bool = True) -> None:
        if self._thread is not None or self._window is not None or not self.environment.camera_ids():
            return
        self._stop.clear()
        self._threaded = bool(threaded)
        if self._threaded:
            self._thread = Thread(target=self._run, name="telephone-camera-preview", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=2.0)
        elif self._window is not None:
            self._window.close()
            self._window = None

    def pump(self) -> bool:
        """Draw one preview frame on the calling thread."""
        if self._threaded or self._stop.is_set():
            return False
        if self._window is None:
            self._window = self._window_factory(self.WINDOW_NAME)
        if not self._draw_once(self._window):
            self._window.close()
            self._window = None
            return False
        return True

    def _run(self) -> None:
        self._window = self._window_factory(self.WINDOW_NAME)
        try:
            while not self._stop.wait(1.0 / 30.0):
                if not self._draw_once(self._window):
                    return
        finally:
            self._window.close()
            self._window = None

    def _draw_once(self, window: CameraWindow) -> bool:
        frames = self.environment.latest_camera_frames()
        ordered = [
            frames[camera_id]
            for camera_id in self.environment.camera_ids()
            if camera_id in frames
        ]
        if not ordered:
            return True
        window.show(self._mosaic(ordered))
        return window.read_key() != 27

    @staticmethod
    def _mosaic(frames: list[np.ndarray]) -> np.ndarray:
        if len(frames) == 1:
            return frames[0]
        if len(frames) == 2:
            return np.concatenate(frames, axis=1)
        blank = np.zeros_like(frames[0])
        top = np.concatenate(frames[:2], axis=1)
        bottom = np.concatenate([frames[2], blank], axis=1)
        return np.concatenate([top, bottom], axis=0)
