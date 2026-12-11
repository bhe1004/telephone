"""Load third-party environments and robots from installed packages.

A package adds a robot or an environment by declaring an entry point whose
target is a ``register(registry)`` function, the same shape the built-ins use::

    [project.entry-points."telephone.robots"]
    my_arm = "my_package.telephone_plugin:register_robot"

    [project.entry-points."telephone.environments"]
    my_task = "my_package.telephone_plugin:register_environment"

A plugin that fails to import or register is logged and skipped, so one broken
package cannot stop Telephone from starting with the built-ins. Set
``TELEPHONE_DISABLE_PLUGINS=1`` to load only the built-ins.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Iterable
from importlib.metadata import EntryPoint, entry_points
from typing import Any

ROBOT_ENTRY_POINT_GROUP = "telephone.robots"
ENVIRONMENT_ENTRY_POINT_GROUP = "telephone.environments"
DISABLE_PLUGINS_ENV = "TELEPHONE_DISABLE_PLUGINS"

logger = logging.getLogger(__name__)


def plugins_disabled() -> bool:
    return os.environ.get(DISABLE_PLUGINS_ENV, "").strip().lower() in {"1", "true", "yes", "on"}


def _entry_points(group: str) -> Iterable[EntryPoint]:
    return entry_points(group=group)


def load_plugins(
    group: str,
    registry: Any,
    *,
    discover: Callable[[str], Iterable[EntryPoint]] = _entry_points,
) -> tuple[str, ...]:
    """Run every ``register`` hook in ``group`` against ``registry``.

    Returns the names of the entry points that registered successfully.
    """
    if plugins_disabled():
        return ()
    loaded: list[str] = []
    for entry_point in sorted(discover(group), key=lambda item: item.name):
        try:
            register = entry_point.load()
            if not callable(register):
                raise TypeError(f"{entry_point.value} is not callable")
            register(registry)
        except Exception as error:  # noqa: BLE001 - a broken plugin must not stop startup
            logger.warning(
                "Skipping Telephone plugin %r from group %s: %s",
                entry_point.name,
                group,
                error,
            )
            continue
        loaded.append(entry_point.name)
    return tuple(loaded)
