"""Helpers for accessing packaged assets without relying on the current directory."""

from __future__ import annotations

from importlib.resources import files


def read_text(package: str, name: str) -> str:
    return files(package).joinpath(name).read_text(encoding="utf-8")
