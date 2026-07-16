from __future__ import annotations

import json
import logging

from telephone.logging_config import StructuredFormatter, configure_logging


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
