from __future__ import annotations

from pathlib import Path

import numpy as np


class DemoRecorder:
    """Accumulates one teleop episode and saves it as a single ``.npz`` demo
    in the DIVAS demo format.

    Saved keys (see the demo spec):

    * ``q``  (T, 7) float64 - joint position trajectory (rad)         [required]
    * ``qd`` (T, 7) float64 - joint velocity trajectory (rad/s)       [required]
    * ``dt`` ()     float64 - control step interval (s), 0-d scalar   [required]
    * ``u``  (T, 7) float64 - control input (here: the joint command) [optional]
    * ``g``  (T,)   float64 - gripper signal per step                 [optional]
    * ``event_names`` (K,) str   / ``event_steps`` (K,) int64         [optional]

    ``event_names`` and ``event_steps`` are written together or not at all.
    Nothing is pickled: strings use a numpy string dtype so the file loads with
    ``allow_pickle=False``.
    """

    def __init__(self, dt: float, n_joints: int = 7):
        self.dt = float(dt)
        self.n_joints = int(n_joints)
        self._q: list[np.ndarray] = []
        self._qd: list[np.ndarray] = []
        self._u: list[np.ndarray] = []
        self._g: list[float] = []
        self._event_names: list[str] = []
        self._event_steps: list[int] = []
        self._recording = False

    @property
    def recording(self) -> bool:
        return self._recording

    def __len__(self) -> int:
        return len(self._q)

    def start(self) -> None:
        """Begin (or restart) a fresh episode, dropping any prior samples."""
        self._q.clear()
        self._qd.clear()
        self._u.clear()
        self._g.clear()
        self._event_names.clear()
        self._event_steps.clear()
        self._recording = True

    def record_step(
        self,
        q: np.ndarray,
        qd: np.ndarray,
        u: np.ndarray | None = None,
        g: float = 0.0,
    ) -> None:
        if not self._recording:
            return
        q = np.asarray(q, dtype=np.float64).reshape(-1)
        qd = np.asarray(qd, dtype=np.float64).reshape(-1)
        u = qd if u is None else np.asarray(u, dtype=np.float64).reshape(-1)
        self._q.append(q.copy())
        self._qd.append(qd.copy())
        self._u.append(u.copy())
        self._g.append(float(g))

    def mark_event(self, name: str) -> None:
        """Tag the index of the next step that will be recorded."""
        if not self._recording:
            return
        self._event_names.append(str(name))
        self._event_steps.append(len(self._q))

    def save(self, path: str | Path) -> Path:
        if not self._q:
            raise ValueError("no recorded steps to save")

        q = np.asarray(self._q, dtype=np.float64)
        qd = np.asarray(self._qd, dtype=np.float64)
        if q.shape != qd.shape:
            raise ValueError(f"q shape {q.shape} != qd shape {qd.shape}")

        arrays: dict[str, np.ndarray] = {
            "q": q,
            "qd": qd,
            "dt": np.asarray(self.dt, dtype=np.float64),
            "u": np.asarray(self._u, dtype=np.float64),
            "g": np.asarray(self._g, dtype=np.float64),
        }
        if self._event_names:
            arrays["event_names"] = np.asarray(self._event_names, dtype=np.str_)
            arrays["event_steps"] = np.asarray(self._event_steps, dtype=np.int64)

        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        np.savez(path, **arrays)
        return path
