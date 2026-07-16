from __future__ import annotations

import pytest

from telephone.haptics.contact import MujocoContactMonitor
from telephone.haptics.detector import ContactDetectorConfig, RobotContactDetector
from telephone.haptics.mapper import HapticMapper, HapticMapperConfig
from telephone.haptics.state import ContactForces, GraspContact, RobotContactState
from telephone.protocol.haptic import HapticState


def _grasp(*, object_body_id: int = 7, left: float = 3.0, right: float = 3.0) -> ContactForces:
    return ContactForces(
        grasp_contacts=(
            GraspContact(
                object_body_id=object_body_id,
                left_force_n=left,
                right_force_n=right,
            ),
        )
    )


def test_haptic_wire_intensity_semantics_are_strict() -> None:
    payload = HapticState(
        session_id="session-0123456789abcdef",
        feedback_seq=1,
        source_timestamp_ns=2,
        mode="BODY_COLLISION",
        intensity=0.75,
        ttl_ms=250,
    ).as_payload()
    assert payload["intensity"] == 0.75

    with pytest.raises(ValueError, match="zero intensity"):
        HapticState(
            session_id="session-0123456789abcdef",
            feedback_seq=1,
            source_timestamp_ns=2,
            mode="NONE",
            intensity=0.1,
            ttl_ms=250,
        ).as_payload()
    with pytest.raises(ValueError, match="positive intensity"):
        HapticState(
            session_id="session-0123456789abcdef",
            feedback_seq=1,
            source_timestamp_ns=2,
            mode="GRASP_HOLD",
            intensity=0.0,
            ttl_ms=250,
        ).as_payload()


def test_body_collision_uses_hysteresis_and_debounce() -> None:
    detector = RobotContactDetector(
        ContactDetectorConfig(
            body_on_debounce_s=0.04,
            body_off_debounce_s=0.06,
            grasp_on_debounce_s=0.0,
            grasp_off_debounce_s=0.0,
        )
    )
    assert not detector.update(ContactForces(body_force_n=10.0), gripper_command=0.0, now=0.00).body_collision
    assert not detector.update(ContactForces(body_force_n=10.0), gripper_command=0.0, now=0.03).body_collision
    assert detector.update(ContactForces(body_force_n=10.0), gripper_command=0.0, now=0.04).body_collision

    assert detector.update(ContactForces(body_force_n=3.0), gripper_command=0.0, now=0.05).body_collision
    assert detector.update(ContactForces(body_force_n=3.0), gripper_command=0.0, now=0.10).body_collision
    assert not detector.update(ContactForces(body_force_n=3.0), gripper_command=0.0, now=0.11).body_collision


def test_grasp_requires_both_fingers_same_object_and_closing_command() -> None:
    detector = RobotContactDetector(
        ContactDetectorConfig(
            body_on_debounce_s=0.0,
            body_off_debounce_s=0.0,
            grasp_on_debounce_s=0.08,
            grasp_off_debounce_s=0.10,
        )
    )
    assert not detector.update(_grasp(right=0.0), gripper_command=1.0, now=0.0).grasp_hold
    assert not detector.update(_grasp(), gripper_command=0.0, now=0.1).grasp_hold
    assert not detector.update(_grasp(), gripper_command=1.0, now=0.2).grasp_hold
    state = detector.update(_grasp(), gripper_command=1.0, now=0.28)
    assert state.grasp_hold
    assert state.grasp_object_body_id == 7

    different_object = _grasp(object_body_id=8)
    assert detector.update(different_object, gripper_command=1.0, now=0.30).grasp_hold
    assert detector.update(different_object, gripper_command=1.0, now=0.39).grasp_hold
    assert not detector.update(different_object, gripper_command=1.0, now=0.40).grasp_hold


def test_graspable_finger_contact_is_collision_until_stable_grasp() -> None:
    detector = RobotContactDetector(
        ContactDetectorConfig(
            body_on_debounce_s=0.0,
            body_off_debounce_s=0.0,
            grasp_on_debounce_s=0.08,
            grasp_off_debounce_s=0.0,
        )
    )
    unilateral = _grasp(left=10.0, right=0.0)
    state = detector.update(unilateral, gripper_command=1.0, now=0.0)
    assert state.body_collision
    assert not state.grasp_hold
    assert state.body_force_n == 10.0

    bilateral = _grasp(left=10.0, right=8.0)
    state = detector.update(bilateral, gripper_command=1.0, now=0.1)
    assert state.body_collision
    assert not state.grasp_hold
    state = detector.update(bilateral, gripper_command=1.0, now=0.181)
    assert not state.body_collision
    assert state.grasp_hold
    assert state.grasp_force_n == 8.0


def test_mapper_prioritizes_collision_and_bounds_transition_and_heartbeat_rate() -> None:
    mapper = HapticMapper(
        HapticMapperConfig(
            heartbeat_s=0.10,
            ttl_ms=250,
            intensity_delta=0.10,
            minimum_update_interval_s=0.05,
            smoothing_alpha=1.0,
        )
    )
    none = mapper.update(RobotContactState(False, False), now=0.0)
    assert none is not None and none.mode == "NONE" and none.intensity == 0.0

    state = RobotContactState(
        body_collision=True,
        grasp_hold=True,
        body_force_n=40.0,
        grasp_force_n=10.0,
        grasp_object_body_id=7,
    )
    collision = mapper.update(state, now=0.01)
    assert collision is not None and collision.mode == "BODY_COLLISION"
    assert 0.35 <= collision.intensity <= 1.0
    assert mapper.update(state, now=0.04) is None
    heartbeat = mapper.update(state, now=0.11)
    assert heartbeat is not None and heartbeat.mode == "BODY_COLLISION"

    grasp = mapper.update(
        RobotContactState(
            body_collision=False,
            grasp_hold=True,
            grasp_force_n=10.0,
            grasp_object_body_id=7,
        ),
        now=0.12,
    )
    assert grasp is not None and grasp.mode == "GRASP_HOLD"
    assert 0.25 <= grasp.intensity <= 0.70


def test_lift_cube_contact_geometry_groups_are_disjoint() -> None:
    from telephone.environment import make

    environment = make(
        environment="LiftCube-v0",
        robot="Franka-v0",
        observations=["state"],
    )
    try:
        environment.reset(seed=0)
        monitor = environment.contact_monitor
        assert monitor.body_geoms
        assert monitor.left_finger_geoms
        assert monitor.right_finger_geoms
        assert not monitor.body_geoms & monitor.left_finger_geoms
        assert not monitor.body_geoms & monitor.right_finger_geoms
        assert not monitor.left_finger_geoms & monitor.right_finger_geoms
        assert environment.scene.cube_body_id in monitor.graspable_body_ids

        environment.step(environment.zero_action())
        assert environment.get_contact_forces() == ContactForces()
    finally:
        environment.close()


def test_mujoco_contact_monitor_reads_body_and_bilateral_finger_forces() -> None:
    import mujoco

    model = mujoco.MjModel.from_xml_string(
        """
        <mujoco>
          <option gravity="0 0 0" timestep="0.002"/>
          <worldbody>
            <body name="robot">
              <geom type="sphere" size="0.05" pos="0 0 1"/>
              <body name="left" pos="-0.045 0 0">
                <geom type="box" size="0.02 0.05 0.05"/>
              </body>
              <body name="right" pos="0.045 0 0">
                <geom type="box" size="0.02 0.05 0.05"/>
              </body>
            </body>
            <body name="cube">
              <freejoint/>
              <geom type="box" size="0.03 0.03 0.03" mass="0.1"/>
            </body>
            <body name="obstacle" pos="0 0 1.08">
              <freejoint/>
              <geom type="sphere" size="0.05" mass="0.1"/>
            </body>
          </worldbody>
        </mujoco>
        """
    )
    data = mujoco.MjData(model)

    def body_id(name: str) -> int:
        return int(mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_BODY, name))

    cube_body_id = body_id("cube")
    monitor = MujocoContactMonitor(
        model=model,
        data=data,
        robot_base_body_id=body_id("robot"),
        left_finger_body_id=body_id("left"),
        right_finger_body_id=body_id("right"),
        graspable_body_ids={cube_body_id},
    )
    monitor.begin_control_step()
    for _ in range(10):
        mujoco.mj_step(model, data)
        monitor.observe_physics_step()
    forces = monitor.finish_control_step()

    assert forces.body_force_n > 0.0
    grasp = forces.contact_for_object(cube_body_id)
    assert grasp is not None
    assert grasp.left_force_n > 0.0
    assert grasp.right_force_n > 0.0


def test_mujoco_contact_monitor_treats_gripper_table_contact_as_collision() -> None:
    import mujoco

    model = mujoco.MjModel.from_xml_string(
        """
        <mujoco>
          <option gravity="0 0 0" timestep="0.002"/>
          <worldbody>
            <body name="robot">
              <geom type="sphere" size="0.02" pos="0 0 1"/>
              <body name="left">
                <joint type="slide" axis="1 0 0"/>
                <geom type="sphere" size="0.05"/>
              </body>
              <body name="right" pos="0 1 0">
                <joint type="slide" axis="1 0 0"/>
                <geom type="sphere" size="0.05"/>
              </body>
            </body>
            <body name="table" pos="0.08 0 0">
              <freejoint/>
              <geom type="sphere" size="0.05" mass="1"/>
            </body>
            <body name="cube" pos="0 2 0">
              <freejoint/>
              <geom type="sphere" size="0.05" mass="0.1"/>
            </body>
          </worldbody>
        </mujoco>
        """
    )
    data = mujoco.MjData(model)

    def body_id(name: str) -> int:
        return int(mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_BODY, name))

    monitor = MujocoContactMonitor(
        model=model,
        data=data,
        robot_base_body_id=body_id("robot"),
        left_finger_body_id=body_id("left"),
        right_finger_body_id=body_id("right"),
        graspable_body_ids={body_id("cube")},
    )
    monitor.begin_control_step()
    for _ in range(5):
        mujoco.mj_step(model, data)
        monitor.observe_physics_step()

    assert monitor.finish_control_step().body_force_n > 0.0


def test_lift_cube_monitor_detects_franka_self_collision_without_empty_gripper_false_positive() -> None:
    import mujoco
    import numpy as np

    from telephone.environment import make

    environment = make(
        environment="LiftCube-v0",
        robot="Franka-v0",
        observations=["state"],
    )
    try:
        environment.reset(seed=0, options={"cube_position": [0.52, 0.12, 0.431]})
        close = environment.zero_action()
        close[6] = 1.0
        for _ in range(50):
            environment.step(close)
        assert environment.get_contact_forces().body_force_n == 0.0

        self_collision_q = np.array([2.1826, -0.1185, 0.27635, -2.12336, 1.44577, 0.54517, -0.77987])
        environment.scene.data.qpos[environment.robot.arm_qpos_indices] = self_collision_q
        environment.scene.data.qvel[:] = 0.0
        mujoco.mj_forward(environment.scene.model, environment.scene.data)
        assert any(
            int(contact.geom1) in environment.contact_monitor.robot_geoms
            and int(contact.geom2) in environment.contact_monitor.robot_geoms
            for contact in environment.scene.data.contact[: environment.scene.data.ncon]
        )
        environment.contact_monitor.begin_control_step()
        environment.contact_monitor.observe_physics_step()
        forces = environment.contact_monitor.finish_control_step()
        assert forces.body_force_n > 0.0
    finally:
        environment.close()
