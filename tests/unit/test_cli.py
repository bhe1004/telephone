from __future__ import annotations

from argparse import Namespace
from pathlib import Path

from telephone.cli.main import build_parser, dispatch
from telephone.config import RuntimeConfig, RuntimePaths


def _config(tmp_path: Path) -> RuntimeConfig:
    return RuntimeConfig(
        paths=RuntimePaths(
            config_dir=tmp_path,
            data_dir=tmp_path,
            cache_dir=tmp_path,
            log_dir=tmp_path,
            dataset_root=tmp_path,
        ),
        dashboard_port=0,
    )


def test_cli_keeps_user_facing_commands_minimal() -> None:
    parser = build_parser()

    doctor = parser.parse_args(["doctor", "--json"])
    dashboard = parser.parse_args(["dashboard"])
    webxr = parser.parse_args(["webxr"])
    webxr_record = parser.parse_args(["webxr", "--record"])
    replay = parser.parse_args(["dev", "replay", "/tmp/dataset", "--episode", "2"])
    recover = parser.parse_args(["dev", "recover", "/tmp/dataset"])

    assert doctor.command == "doctor"
    assert doctor.json is True
    assert dashboard.command == "dashboard"
    assert webxr.command == "webxr"
    assert webxr.no_tunnel is False
    assert webxr.record is False
    assert webxr.environment == "LiftCube-v0"
    assert webxr.haptic_mode == "contact_force"
    assert webxr_record.record is True
    assert replay.command == "dev"
    assert replay.dev_command == "replay"
    assert replay.episode == 2
    assert recover.command == "dev"
    assert recover.dev_command == "recover"


def test_doctor_dispatch_returns_report(tmp_path: Path, capsys) -> None:
    exit_code = dispatch(Namespace(command="doctor", json=True), _config(tmp_path))

    output = capsys.readouterr().out
    assert '"checks"' in output
    assert exit_code in {0, 1}


def test_webxr_takes_an_environment_name() -> None:
    parser = build_parser()

    selected = parser.parse_args(["webxr", "--environment", "LiftCube-v0"])

    assert selected.environment == "LiftCube-v0"


def test_webxr_takes_a_robot_name() -> None:
    parser = build_parser()

    assert parser.parse_args(["webxr"]).robot is None
    assert parser.parse_args(["webxr", "--robot", "OpenArm-v0"]).robot == "OpenArm-v0"


def test_every_registered_environment_can_be_named_on_the_command_line() -> None:
    """A task in the catalog is a task the CLI can start, or the flag is a trap."""
    import telephone

    parser = build_parser()
    for environment_id in telephone.list_environments():
        assert parser.parse_args(["webxr", "--environment", environment_id]).environment == (
            environment_id
        )


def test_every_haptic_feedback_mode_can_be_named_on_the_command_line() -> None:
    """The study conditions are selected here, so none may be unreachable."""
    from telephone.haptics.mapper import HapticFeedbackMode

    parser = build_parser()
    for mode in HapticFeedbackMode:
        parsed = parser.parse_args(["webxr", "--haptic-mode", mode.value])
        assert parsed.haptic_mode == mode.value


def test_force_plot_is_opt_in() -> None:
    parser = build_parser()
    assert parser.parse_args(["webxr"]).force_plot is False
    assert parser.parse_args(["webxr", "--force-plot"]).force_plot is True


def test_finalization_ignores_interrupt_hangup_and_terminate() -> None:
    import signal

    from telephone.cli.main import _ignoring_termination_signals

    watched = [signal.SIGINT, signal.SIGHUP, signal.SIGTERM]
    before = {signum: signal.getsignal(signum) for signum in watched}
    with _ignoring_termination_signals():
        assert all(signal.getsignal(signum) is signal.SIG_IGN for signum in watched)
    assert {signum: signal.getsignal(signum) for signum in watched} == before
