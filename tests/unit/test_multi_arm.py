"""Multi-arm action layout, validation and the combined phone adapter state."""

from __future__ import annotations

import time

import numpy as np
import pytest

from telephone.envs.base.specs import ActionSpec
from telephone.envs.base.validation import validate_action
from telephone.errors import ActionValidationError
from telephone.protocol.snapshot import TeleopEvent, TeleopSnapshot, TrackingState
from telephone.teleop.multi_arm import MultiArmActionAdapter, MultiArmSnapshot
from telephone.teleop.safety import SafetyState


def test_multi_arm_action_spec_lays_out_one_block_per_arm() -> None:
    spec = ActionSpec.for_arms(("left", "right"))
    assert spec.shape == (14,)
    assert spec.id == "telephone.cartesian_corrective.multi_arm.v1"
    assert spec.gripper_indices == (6, 13)
    assert spec.arm_slice("right") == slice(7, 14)
    assert spec.fields[0] == "left.translation_error_base_x"
    assert spec.fields[-1] == "right.gripper_target"
    assert ActionSpec.for_arms(("arm",)) == ActionSpec()


def test_multi_arm_validation_clips_each_block_and_prefixes_its_info() -> None:
    spec = ActionSpec.for_arms(("left", "right"))
    action = np.zeros(14, dtype=np.float32)
    action[0] = 0.2
    action[13] = 1.0
    validated = validate_action(action, spec)

    assert validated.value[0] == pytest.approx(spec.max_translation_norm_m)
    assert validated.info["action_clipped"] is True
    assert validated.info["left.action_translation_clipped"] is True
    assert validated.info["right.action_translation_clipped"] is False
    left, right = validated.arm_actions()
    assert left.gripper_target == 0.0
    assert right.gripper_target == 1.0
    with pytest.raises(ActionValidationError, match=r"\(14,\)"):
        validate_action(np.zeros(7, dtype=np.float32), spec)


class _TwoArmEnvironment:
    action_spec = ActionSpec.for_arms(("left", "right"))

    def zero_action(self) -> np.ndarray:
        return np.zeros(14, dtype=np.float32)

    def get_arm_ee_pose(self, arm: str) -> dict[str, np.ndarray]:
        del arm
        return {
            "position": np.zeros(3, dtype=np.float32),
            "quaternion_xyzw": np.array([0.0, 0.0, 0.0, 1.0], dtype=np.float32),
        }


def _snapshot(sequence: int, *, clutch: bool, emergency_stop: bool = False) -> TeleopSnapshot:
    now = time.monotonic_ns()
    return TeleopSnapshot(
        packet_seq=sequence,
        pose_seq=sequence,
        received_timestamp_ns=now,
        source_timestamp_ns=now,
        session_id="session",
        session_active=True,
        clutch=clutch,
        emergency_stop=emergency_stop,
        position_m=np.zeros(3),
        orientation_xyzw=np.array([0.0, 0.0, 0.0, 1.0]),
        gripper=0.0,
        tracking_state=TrackingState.TRACKING,
        event=TeleopEvent.EMERGENCY_STOP if emergency_stop else TeleopEvent.POSE,
    )


def _step(adapter, environment, left, right, *, right_timed_out=False):
    return adapter.action(
        MultiArmSnapshot(
            arms={"left": left, "right": right},
            timed_out={"left": False, "right": right_timed_out},
        ),
        environment,
        timed_out=False,
        dt_s=1 / 30,
    )


def test_combined_state_is_the_most_serious_arm_state() -> None:
    environment = _TwoArmEnvironment()
    adapter = MultiArmActionAdapter(("left", "right"))
    adapter.reset(environment)

    _step(adapter, environment, None, None)
    assert adapter.state is SafetyState.DISCONNECTED

    _step(adapter, environment, _snapshot(1, clutch=False), _snapshot(1, clutch=False))
    assert adapter.state is SafetyState.READY

    _step(adapter, environment, _snapshot(2, clutch=True), _snapshot(2, clutch=False))
    assert adapter.state is SafetyState.CONTROLLING
    assert adapter.reason == "left.clutch_reference_captured"
    assert adapter.adapters["right"].state is SafetyState.READY

    # One phone timing out is reported even while the other one is controlling.
    _step(adapter, environment, _snapshot(3, clutch=True), _snapshot(3, clutch=False), right_timed_out=True)
    assert adapter.state is SafetyState.TIMEOUT
    assert adapter.reason == "right.packet_timeout"


def test_one_phones_emergency_stop_latches_both_arms_until_cleared() -> None:
    environment = _TwoArmEnvironment()
    adapter = MultiArmActionAdapter(("left", "right"))
    adapter.reset(environment)
    _step(adapter, environment, _snapshot(1, clutch=True), _snapshot(1, clutch=False))

    action = _step(
        adapter, environment, _snapshot(2, clutch=True), _snapshot(2, clutch=False, emergency_stop=True)
    )
    assert all(item.state is SafetyState.E_STOPPED for item in adapter.adapters.values())
    assert np.all(action[:6] == 0.0) and np.all(action[7:13] == 0.0)

    # The stop stays latched after the button is released ...
    _step(adapter, environment, _snapshot(3, clutch=True), _snapshot(3, clutch=False))
    assert adapter.state is SafetyState.E_STOPPED
    # ... until it is cleared, and then each clutch must be released first.
    adapter.clear_emergency_stop()
    _step(adapter, environment, _snapshot(4, clutch=True), _snapshot(4, clutch=False))
    assert adapter.adapters["left"].state is SafetyState.PAUSED
    assert adapter.adapters["right"].state is SafetyState.READY
