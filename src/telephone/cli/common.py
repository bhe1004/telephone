"""Shared CLI output and lifecycle helpers."""

from __future__ import annotations

import sys
from threading import Event

from telephone.errors import TelephoneError


def wait_for_interrupt() -> None:
    event = Event()
    try:
        while not event.wait(3600.0):
            continue
    except KeyboardInterrupt:
        return


def print_error(error: TelephoneError) -> None:
    print(f"Error: {error.message}", file=sys.stderr)
    if error.hint:
        print(f"Fix: {error.hint}", file=sys.stderr)
