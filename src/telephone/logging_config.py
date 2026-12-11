"""Telephone logging configuration."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any

CONTEXT_FIELDS = ("event", "component", "session_id", "error_code")
PACKAGE_LOGGER_NAME = "telephone"


class StructuredFormatter(logging.Formatter):
    """Emit one stable JSON object per log record."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, timezone.utc)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for field in CONTEXT_FIELDS:
            value = getattr(record, field, None)
            if value is not None:
                payload[field] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def get_logger(name: str) -> logging.Logger:
    """Return a Telephone logger whose records can reach the package handler.

    Modules must use this instead of :func:`logging.getLogger` because the
    active logger class is process-global state that another package can own.
    ROS 2's ``launch.logging`` installs a class whose ``__init__`` sets
    ``propagate = False``, so a logger created after that import is born
    orphaned and drops every record it is given without raising anything.
    """
    logger = logging.getLogger(name)
    if name != PACKAGE_LOGGER_NAME:
        logger.propagate = True
    return logger


def _install_propagation_guard() -> None:
    """Keep future ``telephone.*`` loggers connected, whoever owns the class.

    The logger class is process-global, so a package imported at any point can
    decide how every later logger is born. ROS 2's ``launch.logging`` uses that
    to set ``propagate = False``. Subclassing whatever class is currently
    installed keeps that package's behaviour intact for its own loggers while
    guaranteeing propagation inside Telephone's namespace.
    """
    current = logging.getLoggerClass()
    if getattr(current, "_telephone_propagation_guard", False):
        return

    prefix = f"{PACKAGE_LOGGER_NAME}."

    class _PropagatingLogger(current):  # type: ignore[valid-type, misc]
        _telephone_propagation_guard = True

        def __init__(self, name: str, level: int = logging.NOTSET) -> None:
            super().__init__(name, level)
            if name == PACKAGE_LOGGER_NAME or name.startswith(prefix):
                # The package logger is flipped back off once it owns a
                # handler; until then it must not swallow its descendants.
                self.propagate = True

    logging.setLoggerClass(_PropagatingLogger)


def _claim_package_logger(handler: logging.Handler, level: str) -> None:
    """Attach the handler to the package logger instead of trusting root.

    A handler on the root logger is only reached by propagation, which any
    third-party logger class can switch off for loggers it happens to create.
    Owning ``telephone`` directly makes Telephone's own output independent of
    that, and existing descendants are re-linked because they may already have
    been created under such a class.
    """
    package_logger = logging.getLogger(PACKAGE_LOGGER_NAME)
    package_logger.handlers = [handler]
    package_logger.propagate = False
    # setLevel also clears the manager's cached effective levels, which the
    # re-linked descendants below depend on.
    package_logger.setLevel(level)

    prefix = f"{PACKAGE_LOGGER_NAME}."
    for name, logger in list(logging.Logger.manager.loggerDict.items()):
        if name.startswith(prefix) and isinstance(logger, logging.Logger):
            logger.propagate = True


def configure_logging(level: str = "INFO", *, verbose: bool = False) -> None:
    effective_level = "DEBUG" if verbose else level.upper()
    handler = logging.StreamHandler()
    handler.setFormatter(StructuredFormatter())
    logging.basicConfig(level=effective_level, handlers=[handler], force=True)
    _install_propagation_guard()
    _claim_package_logger(handler, effective_level)
