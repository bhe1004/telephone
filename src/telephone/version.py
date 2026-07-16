"""Telephone package version."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("telephone")
except PackageNotFoundError:
    __version__ = "0.1.0.dev0"
