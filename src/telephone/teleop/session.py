"""Coordinator-owned UDP teleoperation runtime composition."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from telephone.datasets.recorder import ActiveTimeRecorder
from telephone.envs.base.environment import TelephoneEnvironment
from telephone.teleop.action_adapter import PhoneActionAdapter, PhoneActionConfig
from telephone.teleop.runner import TeleopRunner, TeleopRunnerConfig
from telephone.transports.udp import UdpSessionConfig, UdpTeleopSession


@dataclass(frozen=True)
class UdpTeleopRuntimeConfig:
    session: UdpSessionConfig = UdpSessionConfig()
    runner: TeleopRunnerConfig = TeleopRunnerConfig()
    action: PhoneActionConfig = PhoneActionConfig()


class UdpTeleopRuntime:
    def __init__(
        self,
        *,
        environment: TelephoneEnvironment,
        session_id: str,
        credential: str,
        haptics_enabled: bool = False,
        recorder: ActiveTimeRecorder | None = None,
        config: UdpTeleopRuntimeConfig | None = None,
    ) -> None:
        self.config = UdpTeleopRuntimeConfig() if config is None else config
        self.session = UdpTeleopSession(
            session_id=session_id,
            credential=credential,
            config=self.config.session,
        )
        self.runner = TeleopRunner(
            environment=environment,
            session=self.session,
            adapter=PhoneActionAdapter(self.config.action),
            config=self.config.runner,
            haptics_enabled=haptics_enabled,
            recorder=recorder,
        )

    def start(self) -> None:
        self.runner.start()

    def stop(self) -> None:
        self.runner.stop()

    def clear_emergency_stop(self) -> None:
        self.runner.clear_emergency_stop()

    def submit_recording_command(self, command: str) -> None:
        self.runner.submit_recording_command(command)

    def raise_worker_error(self) -> None:
        self.runner.raise_worker_error()

    def is_running(self) -> bool:
        return self.runner.running

    def transport_descriptor(self) -> dict[str, Any]:
        _, port = self.session.bound_address
        return {"type": "udp", "port": port}

    def status(self) -> dict[str, Any]:
        runner = self.runner.metrics()
        udp = self.session.metrics()
        result = {
            "transport": self.transport_descriptor(),
            "runner": {
                "running": runner.running,
                "steps": runner.steps,
                "pose_applied_steps": runner.pose_applied_steps,
                "overruns": runner.overruns,
                "last_action": runner.last_action,
                "last_ee_position": runner.last_ee_position,
                "safety_state": runner.safety_state,
                "safety_reason": runner.safety_reason,
                "packet_age_s": runner.packet_age_s,
                "exit_reason": runner.exit_reason,
                "worker_error_type": runner.worker_error_type,
                "haptic_mode": runner.haptic_mode,
                "haptic_intensity": runner.haptic_intensity,
                "body_contact_force_n": runner.body_contact_force_n,
                "grasp_contact_force_n": runner.grasp_contact_force_n,
                "haptic_messages_sent": runner.haptic_messages_sent,
            },
            "udp": {
                "datagrams_received": udp.datagrams_received,
                "snapshots_published": udp.snapshots_published,
                "malformed_packets": udp.malformed_packets,
                "authentication_failures": udp.authentication_failures,
                "stale_packets": udp.stale_packets,
            },
        }
        if runner.recording_state is not None:
            result["recording"] = {
                "state": runner.recording_state,
                "frames": runner.recording_frames,
                "completed_episodes": runner.recording_completed_episodes,
                "target_episodes": runner.recording_target_episodes,
                "segment_index": runner.recording_segment_index,
                "success": runner.recording_success,
                "error": runner.recording_error,
            }
        return result
