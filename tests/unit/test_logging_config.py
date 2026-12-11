from __future__ import annotations

import json
import logging

import pytest

from telephone.logging_config import StructuredFormatter, configure_logging, get_logger


class _OrphaningLogger(logging.Logger):
    """Stands in for ROS 2's ``launch.logging.LaunchLogger``.

    That class sets ``propagate = False`` on every logger it constructs, so any
    Telephone logger created after ``launch`` is imported would silently drop
    its records if Telephone relied on propagation to a root handler.
    """

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.propagate = False


@pytest.fixture
def hostile_logger_class():
    """Install the orphaning logger class and undo every logger it creates."""
    root = logging.getLogger()
    original_handlers = root.handlers[:]
    original_level = root.level
    original_class = logging.getLoggerClass()
    registry = logging.Logger.manager.loggerDict
    original_names = set(registry)

    yield lambda: logging.setLoggerClass(_OrphaningLogger)

    logging.setLoggerClass(original_class)
    for name in set(registry) - original_names:
        del registry[name]
    package_logger = logging.getLogger("telephone")
    package_logger.handlers = []
    package_logger.propagate = True
    package_logger.setLevel(logging.NOTSET)
    root.handlers = original_handlers
    root.setLevel(original_level)


def test_structured_formatter_emits_context_as_json() -> None:
    record = logging.LogRecord(
        name="telephone.coordinator",
        level=logging.INFO,
        pathname=__file__,
        lineno=10,
        msg="runtime ready",
        args=(),
        exc_info=None,
    )
    record.event = "coordinator.ready"
    record.component = "coordinator"
    record.session_id = "session-1"

    payload = json.loads(StructuredFormatter().format(record))

    assert payload["level"] == "INFO"
    assert payload["logger"] == "telephone.coordinator"
    assert payload["message"] == "runtime ready"
    assert payload["event"] == "coordinator.ready"
    assert payload["component"] == "coordinator"
    assert payload["session_id"] == "session-1"
    assert payload["timestamp"].endswith("Z")


def test_configure_logging_installs_json_handler(capsys) -> None:
    root = logging.getLogger()
    original_handlers = root.handlers[:]
    original_level = root.level
    try:
        configure_logging("WARNING", verbose=True)
        logging.getLogger("telephone.test").debug(
            "debug enabled",
            extra={"event": "test.debug", "error_code": "E_TEST"},
        )
        payload = json.loads(capsys.readouterr().err)
    finally:
        root.handlers = original_handlers
        root.setLevel(original_level)

    assert payload["level"] == "DEBUG"
    assert payload["event"] == "test.debug"
    assert payload["error_code"] == "E_TEST"


def test_records_survive_a_logger_class_that_blocks_propagation(capsys, hostile_logger_class) -> None:
    hostile_logger_class()
    # The module logger is created before configure_logging, which is the real
    # ordering: modules bind their logger at import, the CLI configures later.
    orphaned = logging.getLogger("telephone.orphaned")
    assert orphaned.propagate is False

    configure_logging("INFO")
    orphaned.warning("still audible", extra={"event": "test.orphaned"})

    payload = json.loads(capsys.readouterr().err)
    assert payload["logger"] == "telephone.orphaned"
    assert payload["event"] == "test.orphaned"


def test_get_logger_reaches_the_handler_when_created_after_configuration(
    capsys, hostile_logger_class
) -> None:
    configure_logging("INFO")
    hostile_logger_class()

    late = get_logger("telephone.late")
    late.warning("late binding", extra={"event": "test.late"})

    payload = json.loads(capsys.readouterr().err)
    assert payload["logger"] == "telephone.late"
    assert payload["event"] == "test.late"


def test_plain_get_logger_still_works_once_configured(capsys, hostile_logger_class) -> None:
    # Callers outside Telephone reach for logging.getLogger, so configuration
    # has to hold the namespace open rather than rely on every call site.
    hostile_logger_class()
    configure_logging("INFO")

    logging.getLogger("telephone.plain").warning("plain call site", extra={"event": "test.plain"})

    payload = json.loads(capsys.readouterr().err)
    assert payload["logger"] == "telephone.plain"
    assert payload["event"] == "test.plain"


def test_the_guard_leaves_other_namespaces_to_their_owner(hostile_logger_class) -> None:
    hostile_logger_class()
    configure_logging("INFO")

    assert logging.getLogger("some_other_package.child").propagate is False


def test_the_package_logger_emits_each_record_once(capsys, hostile_logger_class) -> None:
    configure_logging("INFO")

    get_logger("telephone.single").warning("once", extra={"event": "test.single"})

    # Owning the package logger while root keeps the same handler would double
    # every line if propagation were left on.
    assert len(capsys.readouterr().err.strip().splitlines()) == 1
