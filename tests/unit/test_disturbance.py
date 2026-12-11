from __future__ import annotations

import numpy as np
import pytest

from telephone.control.disturbance import (
    DisturbanceEstimate,
    DisturbanceEstimator,
    DisturbanceEstimatorConfig,
    DisturbanceQuantizer,
    DisturbanceQuantizerConfig,
)
from telephone.haptics.mapper import HapticFeedbackMode, HapticMapper, HapticMapperConfig
from telephone.haptics.state import RobotContactState


class _Data:
    def __init__(self, *, bias: np.ndarray, ctrl: np.ndarray) -> None:
        self.qfrc_bias = bias
        self.ctrl = ctrl


class _Model:
    nv = 7


class _Robot:
    """A stand-in exposing only what the estimator reads off the runtime."""

    def __init__(
        self,
        *,
        bias: np.ndarray,
        ctrl: np.ndarray,
        velocity: np.ndarray | None = None,
        jacobian: np.ndarray | None = None,
    ) -> None:
        self.model = _Model()
        self.data = _Data(bias=bias, ctrl=ctrl)
        self.arm_dof_indices = np.arange(7, dtype=np.int32)
        self.arm_actuator_ids = np.arange(7, dtype=np.int32)
        self.ee_body_id = 1
        self.torque_limits = np.array([87.0, 87.0, 87.0, 87.0, 12.0, 12.0, 12.0])
        self._velocity = np.zeros(7) if velocity is None else velocity
        # A unit lever on x for joint 0 and on y for joint 1 keeps the expected
        # wrench readable by hand.
        self._jacobian = np.zeros((6, 7)) if jacobian is None else jacobian

    def arm_velocity(self) -> np.ndarray:
        return self._velocity.copy()

    def ee_jacobian(self, data=None) -> np.ndarray:
        import mujoco

        jacobian_position = np.zeros((3, self.model.nv))
        jacobian_rotation = np.zeros((3, self.model.nv))
        mujoco.mj_jacBody(self.model, self.data, jacobian_position, jacobian_rotation, self.ee_body_id)
        return np.vstack((jacobian_position, jacobian_rotation))


class _FakeMujoco:
    def __init__(self, jacobian: np.ndarray) -> None:
        self._jacobian = jacobian

    def mj_jacBody(self, model, data, jacp, jacr, body_id):  # noqa: N802 - MuJoCo spelling
        jacp[:, :7] = self._jacobian[:3]
        jacr[:, :7] = self._jacobian[3:]


@pytest.fixture(autouse=True)
def _stub_mujoco(monkeypatch):
    """Serve the estimator's in-method ``import mujoco`` without the real engine."""
    import sys

    holder: dict[str, np.ndarray] = {"jacobian": np.zeros((6, 7))}

    class _Module(_FakeMujoco):
        def __init__(self) -> None:
            super().__init__(holder["jacobian"])

        def mj_jacBody(self, model, data, jacp, jacr, body_id):  # noqa: N802
            self._jacobian = holder["jacobian"]
            super().mj_jacBody(model, data, jacp, jacr, body_id)

    monkeypatch.setitem(sys.modules, "mujoco", _Module())
    return holder


def _identity_translation_jacobian() -> np.ndarray:
    jacobian = np.zeros((6, 7))
    jacobian[0, 0] = 1.0
    jacobian[1, 1] = 1.0
    jacobian[2, 2] = 1.0
    return jacobian


class TestDisturbanceEstimator:
    def test_residual_uses_the_clipped_command_so_saturation_does_not_inflate_force(
        self, _stub_mujoco
    ) -> None:
        _stub_mujoco["jacobian"] = _identity_translation_jacobian()
        # The command is pinned at joint 0's limit while gravity compensation
        # would have asked for far more, which is exactly the state a blocked arm
        # reaches. The estimate must follow the torque that was actually applied.
        bias = np.zeros(7)
        ctrl = np.array([87.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
        estimator = DisturbanceEstimator(_Robot(bias=bias, ctrl=ctrl))

        estimate = estimator.sample(ik_converged=True)

        assert estimate.valid is True
        assert estimate.saturated is True
        assert estimate.force_n == pytest.approx(87.0, rel=1e-3)

    def test_bias_is_subtracted_so_gravity_alone_reads_as_no_disturbance(self, _stub_mujoco) -> None:
        _stub_mujoco["jacobian"] = _identity_translation_jacobian()
        holding = np.array([3.0, -2.0, 1.0, 0.0, 0.0, 0.0, 0.0])
        estimator = DisturbanceEstimator(_Robot(bias=holding, ctrl=holding))

        estimate = estimator.sample(ik_converged=True)

        assert estimate.valid is True
        assert estimate.force_n == 0.0
        assert estimate.saturated is False

    def test_non_converged_ik_is_rejected_rather_than_read_as_contact(self, _stub_mujoco) -> None:
        _stub_mujoco["jacobian"] = _identity_translation_jacobian()
        robot = _Robot(bias=np.zeros(7), ctrl=np.array([40.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]))
        estimator = DisturbanceEstimator(robot)

        estimate = estimator.sample(ik_converged=False)

        assert estimate.valid is False
        assert estimate.reason == "ik_not_converged"
        assert estimate.force_n == 0.0
        assert estimate.joint_torque_nm == pytest.approx(40.0)

    def test_fast_motion_is_rejected_because_the_inertial_term_is_not_negligible(
        self, _stub_mujoco
    ) -> None:
        _stub_mujoco["jacobian"] = _identity_translation_jacobian()
        robot = _Robot(
            bias=np.zeros(7),
            ctrl=np.array([40.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]),
            velocity=np.array([2.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]),
        )
        estimator = DisturbanceEstimator(robot)

        estimate = estimator.sample(ik_converged=True)

        assert estimate.valid is False
        assert estimate.reason == "not_quasi_static"

    def test_projection_removes_the_posture_dependence_of_joint_space_stiffness(
        self, _stub_mujoco
    ) -> None:
        # The same 10 N end-effector force seen through two lever arms produces
        # different joint residuals but must report the same Cartesian force.
        # Damping is relaxed here because it deliberately attenuates low-gain
        # directions, which would otherwise blur an exact algebraic claim.
        config = DisturbanceEstimatorConfig(jacobian_damping=1e-9)
        short_lever = _identity_translation_jacobian()
        long_lever = _identity_translation_jacobian()
        long_lever[0, 0] = 0.25

        _stub_mujoco["jacobian"] = short_lever
        near = DisturbanceEstimator(
            _Robot(bias=np.zeros(7), ctrl=np.array([-10.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0])),
            config,
        ).sample(ik_converged=True)

        _stub_mujoco["jacobian"] = long_lever
        far = DisturbanceEstimator(
            _Robot(bias=np.zeros(7), ctrl=np.array([-2.5, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0])),
            config,
        ).sample(ik_converged=True)

        assert near.joint_torque_nm != pytest.approx(far.joint_torque_nm)
        assert near.force_n == pytest.approx(far.force_n, rel=1e-2)

    def test_deadband_suppresses_residual_noise(self, _stub_mujoco) -> None:
        _stub_mujoco["jacobian"] = _identity_translation_jacobian()
        robot = _Robot(bias=np.zeros(7), ctrl=np.array([0.4, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]))
        estimator = DisturbanceEstimator(robot, DisturbanceEstimatorConfig(deadband_n=1.0))

        estimate = estimator.sample(ik_converged=True)

        assert estimate.valid is True
        assert estimate.force_n == 0.0


class TestDisturbanceEstimate:
    def test_unavailable_is_not_reported_as_zero_disturbance(self) -> None:
        estimate = DisturbanceEstimate.unavailable()

        assert estimate.valid is False
        assert estimate.reason == "unavailable"

    def test_valid_estimates_must_not_carry_a_rejection_reason(self) -> None:
        with pytest.raises(ValueError, match="reason 'ok'"):
            DisturbanceEstimate(force_n=1.0, valid=True, reason="not_quasi_static")


class TestDisturbanceQuantizer:
    def test_levels_follow_the_configured_edges(self) -> None:
        quantizer = DisturbanceQuantizer(DisturbanceQuantizerConfig(level_edges_n=(5.0, 15.0, 35.0)))

        assert quantizer.update(0.0) == 0
        assert quantizer.update(6.0) == 1
        assert quantizer.update(20.0) == 2
        assert quantizer.update(60.0) == 3

    def test_hysteresis_holds_a_level_across_a_boundary(self) -> None:
        quantizer = DisturbanceQuantizer(
            DisturbanceQuantizerConfig(level_edges_n=(10.0,), release_fraction=0.8)
        )
        assert quantizer.update(11.0) == 1

        # Dipping just under the rising edge must not drop the level, or the
        # vibration would chatter on and off at the threshold.
        assert quantizer.update(9.0) == 1
        assert quantizer.update(7.0) == 0

    def test_more_than_four_levels_is_refused(self) -> None:
        with pytest.raises(ValueError, match="four distinguishable levels"):
            DisturbanceQuantizerConfig(level_edges_n=(1.0, 2.0, 3.0, 4.0))

    def test_top_level_maps_to_full_intensity(self) -> None:
        quantizer = DisturbanceQuantizer(DisturbanceQuantizerConfig(level_edges_n=(5.0, 15.0, 35.0)))

        assert quantizer.intensity(0) == 0.0
        assert quantizer.intensity(3) == pytest.approx(1.0)
        assert quantizer.intensity(1) < quantizer.intensity(2) < quantizer.intensity(3)


class TestHapticFeedbackModes:
    """The three study conditions are a mapper configuration, not three code paths."""

    @staticmethod
    def _contact() -> RobotContactState:
        return RobotContactState(body_collision=False, grasp_hold=False)

    def test_off_mode_emits_nothing(self) -> None:
        mapper = HapticMapper(HapticMapperConfig(feedback_mode=HapticFeedbackMode.OFF))

        command = mapper.update(
            self._contact(),
            now=0.0,
            disturbance=DisturbanceEstimate(force_n=40.0, valid=True, reason="ok"),
        )

        assert command is None

    def test_binary_and_graded_activate_together_but_only_graded_carries_magnitude(self) -> None:
        light = DisturbanceEstimate(force_n=6.0, valid=True, reason="ok")
        heavy = DisturbanceEstimate(force_n=40.0, valid=True, reason="ok")

        binary = HapticMapper(HapticMapperConfig(feedback_mode=HapticFeedbackMode.BINARY))
        graded = HapticMapper(HapticMapperConfig(feedback_mode=HapticFeedbackMode.GRADED))

        binary_light = binary.update(self._contact(), now=0.0, disturbance=light)
        graded_light = graded.update(self._contact(), now=0.0, disturbance=light)
        binary_heavy = HapticMapper(
            HapticMapperConfig(feedback_mode=HapticFeedbackMode.BINARY)
        ).update(self._contact(), now=0.0, disturbance=heavy)
        graded_heavy = HapticMapper(
            HapticMapperConfig(feedback_mode=HapticFeedbackMode.GRADED)
        ).update(self._contact(), now=0.0, disturbance=heavy)

        assert binary_light is not None and binary_heavy is not None
        assert graded_light is not None and graded_heavy is not None
        assert binary_light.mode == graded_light.mode == "BODY_COLLISION"
        assert binary_light.intensity == pytest.approx(binary_heavy.intensity)
        assert graded_heavy.intensity > graded_light.intensity

    def test_a_rejected_estimate_holds_the_level_instead_of_releasing_it(self) -> None:
        mapper = HapticMapper(HapticMapperConfig(feedback_mode=HapticFeedbackMode.GRADED))
        mapper.update(
            self._contact(),
            now=0.0,
            disturbance=DisturbanceEstimate(force_n=40.0, valid=True, reason="ok"),
        )
        assert mapper.disturbance_level == 3

        mapper.update(
            self._contact(),
            now=0.2,
            disturbance=DisturbanceEstimate(joint_torque_nm=5.0, reason="not_quasi_static"),
        )

        assert mapper.disturbance_level == 3

    @pytest.mark.parametrize(
        "mode", [HapticFeedbackMode.BINARY, HapticFeedbackMode.GRADED]
    )
    def test_a_grasp_alone_produces_no_vibration(self, mode) -> None:
        # Grasp magnitude is invisible to the arm's compliance and would need
        # fingertip sensing a commodity gripper does not have, so these modes
        # must stay silent on a grasp that disturbs nothing.
        mapper = HapticMapper(HapticMapperConfig(feedback_mode=mode))

        command = mapper.update(
            RobotContactState(body_collision=False, grasp_hold=True, grasp_object_body_id=3),
            now=0.0,
            disturbance=DisturbanceEstimate(force_n=0.0, valid=True, reason="ok"),
        )

        assert command is not None
        assert command.mode == "NONE"
        assert command.intensity == 0.0

    def test_contact_force_mode_still_reads_simulator_forces(self) -> None:
        mapper = HapticMapper(HapticMapperConfig(feedback_mode=HapticFeedbackMode.CONTACT_FORCE))

        command = mapper.update(
            RobotContactState(body_collision=True, grasp_hold=False, body_force_n=40.0),
            now=0.0,
            disturbance=DisturbanceEstimate.unavailable(),
        )

        assert command is not None
        assert command.mode == "BODY_COLLISION"
        assert command.intensity > 0.0
