"""Public Telephone CLI."""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import secrets
import signal
import sys
import time
from datetime import datetime

from telephone.cli.common import print_error, wait_for_interrupt
from telephone.config import (
    TELEOP_MOTION_FIELDS,
    RuntimeConfig,
    apply_dashboard_settings,
    dashboard_settings,
    load_config,
    save_config,
    validate_teleop_motion,
)
from telephone.control.selection import CONTROLLER_IDS
from telephone.coordinator import Coordinator
from telephone.dashboard import DashboardServer
from telephone.diagnostics import run_doctor
from telephone.errors import ConfigurationError, TelephoneError
from telephone.haptics.mapper import HapticFeedbackMode, HapticMapperConfig
from telephone.logging_config import configure_logging
from telephone.runtime_bootstrap import prefer_active_python_environment
from telephone.version import __version__


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="telephone",
        description="Phone-first robot teleoperation and LeRobot data collection runtime.",
    )
    parser.add_argument("--version", action="version", version=f"telephone {__version__}")
    parser.add_argument("--verbose", action="store_true", help="Show debug logs and unexpected tracebacks.")
    subcommands = parser.add_subparsers(dest="command")

    subcommands.add_parser("dashboard", help="Start the localhost PC settings dashboard.")
    webxr = subcommands.add_parser(
        "webxr",
        help="Start a task with the Galaxy QR/WebXR test client.",
    )
    webxr.add_argument(
        "--force-plot",
        action="store_true",
        help="Show a live plot of the measured contact force, for tuning the vibration levels.",
    )
    webxr.add_argument(
        "--haptic-mode",
        default=HapticFeedbackMode.CONTACT_FORCE.value,
        choices=[mode.value for mode in HapticFeedbackMode],
        help=(
            "How contact is rendered as vibration: off, binary (contact only), "
            "graded (contact force magnitude), or contact_force (default)."
        ),
    )
    webxr.add_argument(
        "--environment",
        default="LiftCube-v0",
        help="Environment to teleoperate (default: LiftCube-v0).",
    )
    webxr.add_argument(
        "--robot",
        default=None,
        help=(
            "Robot to teleoperate, e.g. Franka-v0, UR5e-v0, SO101-v0 or OpenArm-v0 "
            "(default: the environment's first robot). A two-arm robot shows one QR code per arm."
        ),
    )
    webxr.add_argument(
        "--no-tunnel",
        action="store_true",
        help="Serve locally without Cloudflare HTTPS (PC-only diagnostics).",
    )
    webxr.add_argument(
        "--record",
        action="store_true",
        help="Run the Galaxy WebXR Phase 6 LeRobot recording test flow.",
    )
    webxr.add_argument(
        "--controller",
        choices=list(CONTROLLER_IDS),
        default=None,
        help=(
            "Arm controller for this run: ik_pd (IK + joint PD, default) or "
            "cartesian_impedance (compliant in contact). Overrides teleop.controller."
        ),
    )
    webxr.add_argument(
        "--motion",
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help=(
            "Override one phone motion setting for this run, e.g. translation_scale=0.5 "
            "or filter_enabled=false. Repeatable. Overrides teleop.motion. "
            f"Settings: {', '.join(TELEOP_MOTION_FIELDS)}."
        ),
    )
    doctor = subcommands.add_parser("doctor", help="Run read-only installation diagnostics.")
    doctor.add_argument("--json", action="store_true", help="Print a machine-readable support report.")
    dev = subcommands.add_parser("dev", help="Developer tools not used for normal onboarding.")
    dev_commands = dev.add_subparsers(dest="dev_command", required=True)
    replay = dev_commands.add_parser("replay", help="Replay one Telephone LeRobot episode.")
    replay.add_argument("dataset", help="Path to a Telephone LeRobot dataset directory.")
    replay.add_argument("--episode", type=int, default=0, help="Zero-based episode index.")
    replay.add_argument("--no-realtime", action="store_true", help="Replay without 30 Hz wall pacing.")
    recover = dev_commands.add_parser(
        "recover",
        help="Recover Telephone metadata for an already committed LeRobot episode.",
    )
    recover.add_argument("dataset", help="Path to a Telephone LeRobot dataset directory.")
    return parser


def _run_coordinator(config: RuntimeConfig) -> int:
    from telephone.cli.qr import print_terminal_qr

    coordinator = Coordinator(config)
    try:
        coordinator.start()
        print(f"Telephone {__version__} is ready.")
        print(f"Dashboard: {coordinator.dashboard.url}")
        print_terminal_qr(coordinator.native_pairing_uri(), label="the Telephone Android app")
        print("Waiting for the Telephone app. Press Ctrl+C to stop.")
        try:
            while True:
                coordinator.process_gui_events()
                if coordinator.native_control is not None:
                    coordinator.native_control.raise_worker_error()
                time.sleep(1.0 / 60.0)
        except KeyboardInterrupt:
            pass
    finally:
        coordinator.stop()
    return 0


def _run_dashboard(config: RuntimeConfig) -> int:
    status = {
        "version": __version__,
        "state": "DASHBOARD_ONLY",
        "session": {"state": "IDLE", "id": None},
        "capabilities": {"pairing": False, "teleoperation": False, "recording": False},
    }
    saved = {"config": config}

    def settings_provider():
        return {
            **dashboard_settings(saved["config"]),
            "restart_required": saved["config"] != config,
        }

    def settings_updater(payload):
        updated = apply_dashboard_settings(saved["config"], payload)
        save_config(updated)
        saved["config"] = updated
        return {**dashboard_settings(updated), "restart_required": updated != config}

    dashboard = DashboardServer(
        host=config.dashboard_host,
        port=config.dashboard_port,
        status_provider=lambda: status,
        settings_provider=settings_provider,
        settings_updater=settings_updater,
    )
    try:
        dashboard.start()
        print(f"Telephone dashboard: {dashboard.url}")
        print("Press Ctrl+C to stop.")
        wait_for_interrupt()
    finally:
        dashboard.stop()
    return 0


def _run_doctor(config: RuntimeConfig, *, as_json: bool) -> int:
    report = run_doctor(config)
    print(report.to_json() if as_json else report.to_text())
    return 1 if report.has_failures else 0


def _run_replay(dataset: str, *, episode: int, realtime: bool) -> int:
    from pathlib import Path

    from telephone.datasets.replay import replay_episode

    result = replay_episode(
        Path(dataset),
        episode_index=episode,
        render_mode="human",
        realtime=realtime,
    )
    print(
        f"Replayed episode {result.episode_index}: "
        f"frames={result.frames}, success={result.success}, "
        f"state_rmse={result.state_rmse:.6g}, "
        f"state_max_abs_error={result.state_max_abs_error:.6g}, "
        f"dataset={result.dataset_root}"
    )
    return 0


def _run_recover(dataset: str) -> int:
    from pathlib import Path

    from telephone.datasets.lerobot_writer import recover_pending_episode

    recovered = recover_pending_episode(Path(dataset))
    print("Recovered one pending episode." if recovered else "No pending episode recovery was needed.")
    return 0


def _run_webxr(
    config: RuntimeConfig,
    *,
    environment_id: str,
    haptic_mode: HapticFeedbackMode,
    force_plot: bool,
    no_tunnel: bool,
    record: bool,
    robot_id: str | None = None,
) -> int:
    from telephone.cli.qr import print_terminal_qr
    from telephone.protocol.constants import PROTOCOL_VERSION, SESSION_CONFIG_VERSION
    from telephone.teleop.operator_settings import OperatorSettings
    from telephone.teleop.runner import TeleopRunnerConfig
    from telephone.teleop.webxr_session import WebXRTeleopRuntime, WebXRTeleopRuntimeConfig
    from telephone.transports.cloudflare import CloudflareTunnel
    from telephone.transports.webxr import WebXRSessionConfig

    token = secrets.token_urlsafe(32)
    runtime_holder: dict[str, WebXRTeleopRuntime] = {}
    slug = environment_id.split("-")[0].lower()
    dataset_name = f"{slug}_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}"

    def create_webxr_runtime(*, environment, session_id, credential, config):
        from telephone.datasets.factory import create_session_recorder

        del credential
        labels = {item.id: item.label for item in coordinator.catalog.robots}
        environment_labels = {item.id: item.label for item in coordinator.catalog.environments}
        operator_settings = OperatorSettings(
            robot_id=config.robot,
            robot_name=labels.get(config.robot),
            store=coordinator.robot_profiles,
            shared=config_runtime.teleop_motion,
            run=config_runtime.teleop_motion_run,
            base=WebXRTeleopRuntimeConfig().action,
        )
        action_config = operator_settings.config
        recording_enabled = config.mode.value == "record"

        def recorder_factory():
            return create_session_recorder(
                environment=environment,
                session_config=config,
                dataset_root=config_runtime.dataset_root_for(config.dataset_profile),
                transport="webxr",
                # The phone may have changed settings since this factory was built.
                action_config=operator_settings.config,
            )

        runtime_config = WebXRTeleopRuntimeConfig(
            session=WebXRSessionConfig(bind_host="127.0.0.1", bind_port=0),
            runner=TeleopRunnerConfig(
                control_rate_hz=(
                    30.0 if recording_enabled else config_runtime.teleop_control_rate_hz
                )
            ),
            action=action_config,
            haptic=HapticMapperConfig(feedback_mode=haptic_mode),
        )
        arms = tuple(getattr(environment, "arm_names", lambda: ())())
        runtime = WebXRTeleopRuntime(
            environment=environment,
            session_id=session_id,
            access_token=token,
            # A two-arm robot gets one phone per arm, each with its own QR token.
            arm_tokens=(
                {arm: secrets.token_urlsafe(32) for arm in arms} if len(arms) > 1 else None
            ),
            haptics_enabled=config.haptics_enabled,
            recorder_factory=recorder_factory if recording_enabled else None,
            require_camera_configuration=True,
            camera_preview_enabled=True,
            force_plot_enabled=force_plot,
            gui_on_main_thread=True,
            config=runtime_config,
            operator_settings=operator_settings,
            session_info={
                "environment": config.environment,
                "environment_name": environment_labels.get(config.environment, config.environment),
                "robot": config.robot,
                "robot_name": labels.get(config.robot, config.robot),
                "mode": config.mode.value,
                "target_episodes": config.episodes,
            },
        )
        runtime_holder["active"] = runtime
        return runtime

    config_runtime = config
    coordinator = Coordinator(
        config,
        session_runtime_factory=create_webxr_runtime,
        catalog_transports=("webxr",),
        environment_render_mode="human",
        native_control_enabled=False,
    )
    tunnel: CloudflareTunnel | None = None
    coordinator.start()
    try:
        offer = coordinator.pairing_offer()
        credential = coordinator.pair_app(
            pairing_session_id=offer.pairing_session_id,
            secret=offer.secret,
            client_id="galaxy-webxr-test-client",
        )
        catalog = coordinator.runtime_catalog(credential.token)
        pairs = catalog["compatible_pairs"]
        if not pairs:
            raise RuntimeError("Telephone catalog has no environment/robot pair.")
        selected = next((p for p in pairs if p["environment"] == environment_id), None)
        if selected is None:
            available = ", ".join(sorted({p["environment"] for p in pairs}))
            raise ConfigurationError(
                f"Unknown environment {environment_id!r}.",
                hint=f"Available environments: {available}.",
            )
        if robot_id is not None:
            selected = next(
                (p for p in pairs if p["environment"] == environment_id and p["robot"] == robot_id),
                None,
            )
            if selected is None:
                available = ", ".join(
                    sorted(p["robot"] for p in pairs if p["environment"] == environment_id)
                )
                raise ConfigurationError(
                    f"{environment_id} has no robot {robot_id!r}.",
                    hint=f"Robots for {environment_id}: {available}.",
                )
        request = {
            "type": "start_session",
            "protocol_version": PROTOCOL_VERSION,
            "session_config_version": SESSION_CONFIG_VERSION,
            "request_id": "webxr-test-session",
            "environment": selected["environment"],
            "robot": selected["robot"],
            "mode": "record" if record else "teleop",
            "haptics_enabled": True,
            "observations": ["state"],
        }
        if record:
            request.update(
                {
                    "task": "Lift the cube from the table.",
                    "episodes": 20,
                    "dataset_profile": "default",
                    "dataset_name": dataset_name,
                }
            )
        started = coordinator.start_app_session(
            credential.token,
            request,
        )
        runtime = runtime_holder["active"]
        if no_tunnel:
            phone_urls = runtime.phone_urls()
            print("Local diagnostic URL (ordinary HTTP is not a Galaxy WebXR secure context):")
        else:
            host, port = runtime.session.bound_address
            tunnel = CloudflareTunnel(f"http://{host}:{port}")
            tunnel.start()
            phone_urls = runtime.phone_urls(tunnel.wait_for_url())
        if len(phone_urls) == 1:
            print_terminal_qr(next(iter(phone_urls.values())), label="the Galaxy Camera app")
        else:
            for arm, phone_url in phone_urls.items():
                print_terminal_qr(phone_url, label=f"the {arm.upper()} arm's phone (Galaxy Camera app)")
        print(f"Environment: {started.environment} + {started.robot}")
        if record:
            print(
                "LeRobot dataset: "
                f"{config.dataset_root_for('default') / dataset_name}"
            )
            print("Recording: 30 Hz active-time frames, 20 target episodes")
        print("MuJoCo starts after PC camera setup and uses the same Telephone runner.")
        print("Press Ctrl+C, or tap 'End session' on the phone, to stop and save.")
        try:
            while True:
                runtime.process_gui_events()
                runtime.raise_worker_error()
                if runtime.stop_requested():
                    print("End session requested from the phone.")
                    break
                time.sleep(1.0 / 60.0)
        except KeyboardInterrupt:
            pass
    finally:
        if tunnel is not None:
            tunnel.stop()
        # Dataset finalization writes the parquet footers; interrupting it
        # (a second Ctrl+C, closing the terminal) leaves both the frame data
        # and episode metadata unreadable, losing the whole session. Ignore
        # SIGINT while the coordinator stops so finalization always completes.
        if record:
            _print_safely(
                "Finalizing dataset (writing parquet footers)… please wait. "
                "Ctrl+C and closing the terminal are ignored until it finishes."
            )
        with _ignoring_termination_signals():
            coordinator.stop()
        if record:
            _print_safely("Dataset finalized.")
    return 0


# Ctrl+C, closing the terminal (SIGHUP) and a plain `kill` (SIGTERM) would all
# cut dataset finalization short. SIGKILL cannot be caught and is not covered.
_FINALIZATION_SIGNALS = tuple(
    getattr(signal, name) for name in ("SIGINT", "SIGHUP", "SIGTERM") if hasattr(signal, name)
)


@contextlib.contextmanager
def _ignoring_termination_signals():
    previous = {}
    for signum in _FINALIZATION_SIGNALS:
        try:
            previous[signum] = signal.signal(signum, signal.SIG_IGN)
        except ValueError:
            # Handlers only install on the main thread; nothing to shield then.
            break
    try:
        yield
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def _print_safely(message: str) -> None:
    """Print, tolerating a terminal that was closed while finalization ran."""
    try:
        print(message, flush=True)
    except OSError:
        pass


def _parse_motion_value(name: str, text: str) -> float | bool:
    if TELEOP_MOTION_FIELDS.get(name) is bool:
        lowered = text.strip().lower()
        if lowered in {"true", "1", "yes", "on"}:
            return True
        if lowered in {"false", "0", "no", "off"}:
            return False
        raise ConfigurationError(f"--motion {name} must be true or false, got {text!r}")
    try:
        return float(text)
    except ValueError as error:
        raise ConfigurationError(f"--motion {name} must be a number, got {text!r}") from error


def _with_teleop_overrides(
    config: RuntimeConfig,
    *,
    controller: str | None,
    motion: list[str],
) -> RuntimeConfig:
    """Layer per-run CLI settings over the saved configuration.

    ``--motion`` goes to its own layer so it beats the robot profile and is
    never saved back by the dashboard.
    """
    overrides: dict[str, float | bool] = dict(config.teleop_motion_run)
    for item in motion:
        name, separator, value = item.partition("=")
        name = name.strip()
        if not separator or not name:
            raise ConfigurationError(f"--motion expects NAME=VALUE, got {item!r}")
        if name not in TELEOP_MOTION_FIELDS:
            raise ConfigurationError(
                f"Unknown --motion setting {name!r}.",
                hint=f"Settings: {', '.join(TELEOP_MOTION_FIELDS)}.",
            )
        overrides[name] = _parse_motion_value(name, value)
    return dataclasses.replace(
        config,
        teleop_controller=config.teleop_controller if controller is None else controller,
        teleop_motion_run=validate_teleop_motion(overrides, field_name="--motion"),
    )


def dispatch(args: argparse.Namespace, config: RuntimeConfig) -> int:
    if args.command == "doctor":
        return _run_doctor(config, as_json=args.json)
    if args.command == "dashboard":
        return _run_dashboard(config)
    if args.command == "webxr":
        return _run_webxr(
            _with_teleop_overrides(config, controller=args.controller, motion=args.motion),
            environment_id=args.environment,
            robot_id=args.robot,
            haptic_mode=HapticFeedbackMode(args.haptic_mode),
            force_plot=args.force_plot,
            no_tunnel=args.no_tunnel,
            record=args.record,
        )
    if args.command == "dev" and args.dev_command == "replay":
        return _run_replay(args.dataset, episode=args.episode, realtime=not args.no_realtime)
    if args.command == "dev" and args.dev_command == "recover":
        return _run_recover(args.dataset)
    return _run_coordinator(config)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command != "doctor":
            prefer_active_python_environment()
        config = load_config()
        configure_logging(config.log_level, verbose=args.verbose)
        return dispatch(args, config)
    except TelephoneError as error:
        if args.verbose:
            raise
        print_error(error)
        return 2
    except KeyboardInterrupt:
        return 130
    except Exception as error:
        if args.verbose:
            raise
        print(f"Unexpected error: {error}", file=sys.stderr)
        print("Run again with --verbose for the traceback.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
