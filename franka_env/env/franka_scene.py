from dataclasses import dataclass

import mujoco
import numpy as np

from franka_env.config import RobotConfig


@dataclass(frozen=True)
class FrankaIds:
    arm_qpos_idx: np.ndarray
    arm_dof_idx: np.ndarray
    ee_body_id: int
    target_body_id: int
    n_arm: int


class FrankaScene:
    """Owns MuJoCo model/data and hides raw id lookups from planner code."""

    def __init__(self, config: RobotConfig, obstacles=None):
        self.config = config
        self.obstacle_specs = list(obstacles) if obstacles else []
        self.model = self._load_model()
        self.data = mujoco.MjData(self.model)
        if config.disable_gravity:
            self.model.opt.gravity[:] = 0.0
        self.ids = self._build_ids()
        self.obstacles = self._index_obstacles()

    def _load_model(self) -> mujoco.MjModel:
        if not self.obstacle_specs:
            return mujoco.MjModel.from_xml_path(str(self.config.xml_path))
        # Inject obstacles from the config list as static (welded) non-colliding
        # bodies via MjSpec. Static bodies add no dof/qpos, so the arm index layout
        # is unchanged and behaviour with an empty list is identical to before.
        spec = mujoco.MjSpec.from_file(str(self.config.xml_path))
        for obstacle in self.obstacle_specs:
            body = spec.worldbody.add_body(
                name=obstacle.name,
                pos=np.asarray(obstacle.pos, dtype=np.float64),
            )
            geom = body.add_geom(
                type=mujoco.mjtGeom.mjGEOM_SPHERE,
                size=[float(obstacle.size), 0.0, 0.0],
                rgba=np.asarray(obstacle.rgba, dtype=np.float64),
            )
            geom.name = f"{obstacle.name}_geom"
            geom.contype = 0
            geom.conaffinity = 0
        return spec.compile()

    def _index_obstacles(self) -> list[dict]:
        indexed = []
        for obstacle in self.obstacle_specs:
            body_id = self.optional_body_id(obstacle.name)
            if body_id is None:
                continue
            indexed.append({"name": obstacle.name, "body_id": body_id, "size": float(obstacle.size)})
        return indexed

    def obstacle_states(self) -> list[dict]:
        """Current world position + size of each spawned obstacle (for observation)."""
        return [
            {
                "name": obs["name"],
                "position": self.data.xpos[obs["body_id"]].copy(),
                "size": obs["size"],
            }
            for obs in self.obstacles
        ]

    def _build_ids(self) -> FrankaIds:
        joint_ids = [
            mujoco.mj_name2id(self.model, mujoco.mjtObj.mjOBJ_JOINT, name)
            for name in self.config.arm_joint_names
        ]
        if any(jid < 0 for jid in joint_ids):
            missing = [name for name, jid in zip(self.config.arm_joint_names, joint_ids) if jid < 0]
            raise ValueError(f"Missing Franka joints in XML: {missing}")

        return FrankaIds(
            arm_qpos_idx=np.asarray([self.model.jnt_qposadr[jid] for jid in joint_ids], dtype=np.int32),
            arm_dof_idx=np.asarray([self.model.jnt_dofadr[jid] for jid in joint_ids], dtype=np.int32),
            ee_body_id=self.body_id(self.config.ee_body_name),
            target_body_id=self.body_id(self.config.target_body_name),
            n_arm=len(joint_ids),
        )

    def body_id(self, name: str) -> int:
        body_id = mujoco.mj_name2id(self.model, mujoco.mjtObj.mjOBJ_BODY, name)
        if body_id < 0:
            raise ValueError(f"Missing body in XML: {name}")
        return body_id

    def optional_body_id(self, name: str) -> int | None:
        body_id = mujoco.mj_name2id(self.model, mujoco.mjtObj.mjOBJ_BODY, name)
        return None if body_id < 0 else body_id

    def reset(self, q_arm: np.ndarray | None = None) -> None:
        self.data.qpos[:] = 0.0
        self.data.qvel[:] = 0.0
        self.data.ctrl[:] = 0.0
        q_arm = self.config.q_init if q_arm is None else q_arm
        self.set_arm_qpos(q_arm)
        self.forward()

    def set_arm_qpos(self, q_arm: np.ndarray) -> None:
        self.data.qpos[self.ids.arm_qpos_idx] = q_arm

    def set_target_position(self, target_pos: np.ndarray) -> None:
        mocap_id = self.model.body_mocapid[self.ids.target_body_id]
        if mocap_id >= 0:
            self.data.mocap_pos[mocap_id] = target_pos
        self.forward()

    def ee_position(self, data: mujoco.MjData | None = None) -> np.ndarray:
        d = self.data if data is None else data
        return d.xpos[self.ids.ee_body_id].copy()

    def ee_rotation(self, data: mujoco.MjData | None = None) -> np.ndarray:
        d = self.data if data is None else data
        return d.xmat[self.ids.ee_body_id].reshape(3, 3).copy()

    def ee_quaternion(self, data: mujoco.MjData | None = None) -> np.ndarray:
        d = self.data if data is None else data
        return d.xquat[self.ids.ee_body_id].copy()

    def target_position(self, data: mujoco.MjData | None = None) -> np.ndarray:
        d = self.data if data is None else data
        return d.xpos[self.ids.target_body_id].copy()

    def forward(self, data: mujoco.MjData | None = None) -> None:
        mujoco.mj_forward(self.model, self.data if data is None else data)

    def step(self, data: mujoco.MjData | None = None) -> None:
        mujoco.mj_step(self.model, self.data if data is None else data)

    def make_data(self) -> mujoco.MjData:
        return mujoco.MjData(self.model)
