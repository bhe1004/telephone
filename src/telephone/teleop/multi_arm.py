"""One phone per arm: the pieces that let a bimanual robot reuse single-arm teleop.

Each arm keeps an ordinary :class:`PhoneActionAdapter` and an ordinary
:class:`WebXRTeleopSession`, so clutch, filtering, speed limits and haptics
behave exactly as with one arm. What is shared is decided here:

- an emergency stop on either phone stops both arms;
- recording, settings and camera commands from either phone apply to the
  whole robot, and their status goes to both phones;
- the combined safety state is the most serious of the arms' states, so Record
  mode pauses when either phone drops out.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import numpy as np

from telephone.protocol.camera import CameraConfigurationRequest
from telephone.protocol.haptic import HapticState
from telephone.protocol.snapshot import TeleopEvent, TeleopSnapshot
from telephone.teleop.action_adapter import PhoneActionAdapter, PhoneActionConfig
from telephone.teleop.safety import SafetyDecision, SafetyState
from telephone.transports.webxr import (
    SettingsRequest,
    WebXRSessionMetrics,
    WebXRTeleopSession,
)

#: Most serious first: the combined state is the first one any arm is in.
_STATE_PRIORITY = (
    SafetyState.E_STOPPED,
    SafetyState.DISCONNECTED,
    SafetyState.TIMEOUT,
    SafetyState.CONTROLLING,
    SafetyState.PAUSED,
    SafetyState.CONNECTED,
    SafetyState.READY,
)


@dataclass(frozen=True)
class MultiArmSnapshot:
    """The latest command of every arm's phone, read at the same moment."""

    arms: Mapping[str, TeleopSnapshot | None]
    timed_out: Mapping[str, bool]


class ArmEnvironmentView:
    """What one arm's adapter sees: its own action block and tool pose."""

    def __init__(self, environment: Any, arm: str) -> None:
        self.environment = environment
        self.arm = arm

    def zero_action(self) -> np.ndarray:
        action = np.asarray(self.environment.zero_action(), dtype=np.float32)
        return action[self.environment.action_spec.arm_slice(self.arm)].copy()

    def get_ee_pose(self) -> dict[str, np.ndarray]:
        return self.environment.get_arm_ee_pose(self.arm)


class MultiArmActionAdapter:
    """Per-arm phone adapters presented as one adapter to the runner and recorder."""

    def __init__(self, arms: tuple[str, ...], config: PhoneActionConfig | None = None) -> None:
        if len(arms) < 2:
            raise ValueError("A multi-arm adapter needs at least two arms.")
        self.config = PhoneActionConfig() if config is None else config
        self.adapters = {arm: PhoneActionAdapter(self.config) for arm in arms}
        self.state = SafetyState.DISCONNECTED
        self.reason = "no_snapshot"
        self.last_decision: SafetyDecision | None = None
        self._combine()

    @property
    def arms(self) -> tuple[str, ...]:
        return tuple(self.adapters)

    def reconfigure(self, config: PhoneActionConfig) -> None:
        if self.state is SafetyState.CONTROLLING:
            raise RuntimeError("Release the clutch before changing motion settings.")
        self.config = config
        for adapter in self.adapters.values():
            adapter.reconfigure(config)

    def reset(self, environment: Any, *, preserve_emergency_stop: bool = True) -> None:
        for arm, adapter in self.adapters.items():
            adapter.reset(
                ArmEnvironmentView(environment, arm), preserve_emergency_stop=preserve_emergency_stop
            )
        self.last_decision = None
        self._combine()

    def clear_emergency_stop(self) -> None:
        for adapter in self.adapters.values():
            adapter.clear_emergency_stop()
        self._combine()

    def action(
        self,
        snapshot: MultiArmSnapshot | None,
        environment: Any,
        *,
        timed_out: bool,
        dt_s: float | None = None,
    ) -> np.ndarray:
        snapshots = {} if snapshot is None else dict(snapshot.arms)
        arm_timed_out = {} if snapshot is None else dict(snapshot.timed_out)
        # Either phone's stop button stops the whole robot.
        if any(_requests_emergency_stop(item) for item in snapshots.values()):
            for adapter in self.adapters.values():
                adapter.latch_emergency_stop()

        action = np.asarray(environment.zero_action(), dtype=np.float32).copy()
        pose_applied = False
        for arm, adapter in self.adapters.items():
            block = adapter.action(
                snapshots.get(arm),
                ArmEnvironmentView(environment, arm),
                timed_out=arm_timed_out.get(arm, timed_out),
                dt_s=dt_s,
            )
            action[environment.action_spec.arm_slice(arm)] = block
            decision = adapter.last_decision
            pose_applied = pose_applied or (decision is not None and decision.pose_applied)
        self._combine()
        result = action.copy()
        result.setflags(write=False)
        self.last_decision = SafetyDecision(self.state, self.reason, result, pose_applied)
        return result

    def annotate_controller_warning(self, warning: object) -> None:
        for adapter in self.adapters.values():
            adapter.annotate_controller_warning(warning)
        self._combine()

    def annotate_step_info(self, info: Mapping[str, Any]) -> None:
        """Give each arm the controller warning of its own arm."""
        for arm, adapter in self.adapters.items():
            adapter.annotate_controller_warning(info.get(f"{arm}.controller_warning"))
        self._combine()

    def _combine(self) -> None:
        for state in _STATE_PRIORITY:
            for arm, adapter in self.adapters.items():
                if adapter.state is state:
                    self.state = state
                    self.reason = f"{arm}.{adapter.reason}"
                    return


def _requests_emergency_stop(snapshot: TeleopSnapshot | None) -> bool:
    return snapshot is not None and (
        snapshot.emergency_stop or snapshot.event is TeleopEvent.EMERGENCY_STOP
    )


class MultiArmTeleopSession:
    """Several phones, one per arm, served by one WebXR server.

    The runner talks to this like to one session. It finds the per-arm
    sessions in ``arm_sessions`` for what belongs to one arm: haptic feedback
    and the teleop status line.
    """

    def __init__(self, sessions: Mapping[str, WebXRTeleopSession]) -> None:
        if len(sessions) < 2:
            raise ValueError("A multi-arm session needs at least two phones.")
        self.arm_sessions = dict(sessions)
        host, *peers = self.arm_sessions.values()
        for peer in peers:
            host.attach_peer(peer)
        self.host = host
        self.session_id = host.session_id
        self.recording_enabled = host.recording_enabled
        self.config = host.config

    def _all(self) -> tuple[WebXRTeleopSession, ...]:
        return tuple(self.arm_sessions.values())

    # -- lifecycle -------------------------------------------------------
    def start(self) -> None:
        self.host.start()

    def stop(self) -> None:
        self.host.stop()

    @property
    def running(self) -> bool:
        return self.host.running

    @property
    def bound_address(self) -> tuple[str, int]:
        return self.host.bound_address

    def raise_worker_error(self) -> None:
        self.host.raise_worker_error()

    @property
    def stop_requested(self) -> bool:
        return any(session.stop_requested for session in self._all())

    # -- control ---------------------------------------------------------
    def latest_command(self) -> MultiArmSnapshot:
        return MultiArmSnapshot(
            arms={arm: session.latest_command() for arm, session in self.arm_sessions.items()},
            timed_out={arm: session.is_timed_out() for arm, session in self.arm_sessions.items()},
        )

    def is_timed_out(self) -> bool:
        return all(session.is_timed_out() for session in self._all())

    def packet_age_s(self) -> float | None:
        ages = [age for age in (session.packet_age_s() for session in self._all()) if age is not None]
        return max(ages) if ages else None

    def clear_emergency_stop(self) -> None:
        for session in self._all():
            session.clear_emergency_stop()

    # -- feedback --------------------------------------------------------
    def send_haptic(self, state: HapticState) -> None:
        # Robot-wide feedback (the final "stop vibrating" on shutdown) goes to every phone.
        for session in self._all():
            session.send_haptic(
                HapticState(
                    session_id=session.session_id,
                    feedback_seq=session.next_feedback_sequence(),
                    source_timestamp_ns=state.source_timestamp_ns,
                    mode=state.mode,
                    intensity=state.intensity,
                    ttl_ms=state.ttl_ms,
                )
            )

    def next_feedback_sequence(self) -> int:
        return self.host.next_feedback_sequence()

    def send_recording_status(self, payload: dict[str, Any]) -> None:
        for session in self._all():
            session.send_recording_status(payload)

    def send_teleop_status(self, payload: dict[str, Any]) -> None:
        for session in self._all():
            session.send_teleop_status(payload)

    def send_settings_status(self, payload: dict[str, Any]) -> None:
        for session in self._all():
            session.send_settings_status(payload)

    def send_camera_setup_status(
        self,
        state: str,
        *,
        camera_ids: tuple[str, ...] = (),
        error: str | None = None,
    ) -> None:
        for session in self._all():
            session.send_camera_setup_status(state, camera_ids=camera_ids, error=error)

    def send_session_info(self, payload: dict[str, Any]) -> None:
        for arm, session in self.arm_sessions.items():
            session.send_session_info({**payload, "arm": arm})

    # -- commands from either phone -------------------------------------
    def drain_recording_commands(self) -> tuple[Any, ...]:
        return tuple(command for session in self._all() for command in session.drain_recording_commands())

    def drain_settings_requests(self) -> tuple[SettingsRequest, ...]:
        return tuple(request for session in self._all() for request in session.drain_settings_requests())

    def drain_camera_configurations(self) -> tuple[CameraConfigurationRequest, ...]:
        return tuple(
            configuration
            for session in self._all()
            for configuration in session.drain_camera_configurations()
        )

    def metrics(self) -> WebXRSessionMetrics:
        parts = [session.metrics() for session in self._all()]
        ages = [item.packet_age_s for item in parts if item.packet_age_s is not None]
        return WebXRSessionMetrics(
            connected=all(item.connected for item in parts),
            messages_received=sum(item.messages_received for item in parts),
            snapshots_published=sum(item.snapshots_published for item in parts),
            malformed_messages=sum(item.malformed_messages for item in parts),
            feedback_sent=sum(item.feedback_sent for item in parts),
            packet_age_s=max(ages) if ages else None,
        )

    def authorized_url(self, arm: str, base_url: str) -> str:
        return self.arm_sessions[arm].authorized_url(base_url)
