from __future__ import annotations

import json
from pathlib import Path

import pytest

from telephone.config import default_paths, load_config
from telephone.errors import ConfigurationError


def test_default_paths_follow_xdg_environment() -> None:
    paths = default_paths(
        {
            "HOME": "/home/tester",
            "XDG_CONFIG_HOME": "/tmp/config",
            "XDG_DATA_HOME": "/tmp/data",
            "XDG_CACHE_HOME": "/tmp/cache",
        }
    )

    assert paths.config_dir == Path("/tmp/config/telephone")
    assert paths.data_dir == Path("/tmp/data/telephone")
    assert paths.cache_dir == Path("/tmp/cache/telephone")
    assert paths.log_dir == Path("/tmp/data/telephone/logs")
    assert paths.dataset_root == Path("/tmp/data/telephone/datasets")


def test_missing_config_uses_defaults_without_creating_files(tmp_path: Path) -> None:
    config_home = tmp_path / "config"

    config = load_config(environment={"HOME": str(tmp_path), "XDG_CONFIG_HOME": str(config_home)})

    assert config.dashboard_host == "127.0.0.1"
    assert config.dashboard_port == 8000
    assert config.teleop_control_rate_hz == 30.0
    assert config.paths.config_dir == config_home / "telephone"
    assert not config_home.exists()


def test_load_config_accepts_supported_fields(tmp_path: Path) -> None:
    source = tmp_path / "telephone.json"
    source.write_text(
        json.dumps(
            {
                "dashboard": {"host": "localhost", "port": 0},
                "udp": {"bind_host": "127.0.0.1", "bind_port": 0, "packet_timeout_s": 0.15},
                "teleop": {"control_rate_hz": 40},
                "log_level": "debug",
                "dataset_root": "~/telephone-datasets",
            }
        ),
        encoding="utf-8",
    )

    config = load_config(source, environment={"HOME": str(tmp_path)})

    assert config.dashboard_host == "localhost"
    assert config.dashboard_port == 0
    assert config.log_level == "DEBUG"
    assert config.udp_bind_host == "127.0.0.1"
    assert config.udp_bind_port == 0
    assert config.udp_packet_timeout_s == 0.15
    assert config.teleop_control_rate_hz == 40.0
    assert config.paths.dataset_root == Path("~/telephone-datasets").expanduser()


@pytest.mark.parametrize(
    "payload, expected",
    [
        ({"dashboard": {"host": "0.0.0.0"}}, "localhost"),
        ({"dashboard": {"host": "::1"}}, "localhost"),
        ({"dashboard": {"port": 70000}}, "0 to 65535"),
        ({"udp": {"bind_host": "public.example.com"}}, "udp.bind_host"),
        ({"udp": {"packet_timeout_s": 0}}, "positive number"),
        ({"teleop": {"control_rate_hz": False}}, "positive number"),
        ({"unknown": True}, "Unknown configuration fields"),
    ],
)
def test_load_config_rejects_unsafe_or_unknown_values(
    tmp_path: Path, payload: dict[str, object], expected: str
) -> None:
    source = tmp_path / "telephone.json"
    source.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ConfigurationError, match=expected):
        load_config(source, environment={"HOME": str(tmp_path)})
