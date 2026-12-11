from __future__ import annotations

import json
from pathlib import Path

import pytest

from telephone.config import (
    apply_dashboard_settings,
    config_payload,
    dashboard_settings,
    default_paths,
    load_config,
    save_config,
)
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
    assert config.native_control_bind_host == "0.0.0.0"
    assert config.native_control_bind_port == 0
    assert config.native_control_advertised_host is None
    assert config.dataset_profile_ids == ("default",)
    assert config.dataset_root_for("default") == config.paths.dataset_root
    assert config.paths.config_dir == config_home / "telephone"
    assert not config_home.exists()


def test_load_config_accepts_supported_fields(tmp_path: Path) -> None:
    source = tmp_path / "telephone.json"
    source.write_text(
        json.dumps(
            {
                "config_version": 1,
                "dashboard": {"host": "localhost", "port": 0},
                "udp": {"bind_host": "127.0.0.1", "bind_port": 0, "packet_timeout_s": 0.15},
                "native_control": {
                    "bind_host": "127.0.0.1",
                    "bind_port": 9443,
                    "advertised_host": "192.168.10.20",
                },
                "teleop": {"control_rate_hz": 40},
                "log_level": "debug",
                "dataset_profiles": {
                    "default": {"dataset_root": "~/telephone-datasets"},
                    "lab-a": {"dataset_root": "/tmp/lab-a"},
                },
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
    assert config.native_control_bind_host == "127.0.0.1"
    assert config.native_control_bind_port == 9443
    assert config.native_control_advertised_host == "192.168.10.20"
    assert config.paths.dataset_root == Path("~/telephone-datasets").expanduser()
    assert config.dataset_profile_ids == ("default", "lab-a")
    assert config.dataset_root_for("default") == Path("~/telephone-datasets").expanduser()
    assert config.dataset_root_for("lab-a") == Path("/tmp/lab-a")


def test_legacy_dataset_root_migrates_to_versioned_profile_on_save(tmp_path: Path) -> None:
    source = tmp_path / "legacy.json"
    source.write_text(json.dumps({"dataset_root": "/tmp/legacy-datasets"}), encoding="utf-8")

    config = load_config(source, environment={"HOME": str(tmp_path)})
    destination = tmp_path / "saved" / "config.json"
    save_config(config, destination)
    saved = json.loads(destination.read_text(encoding="utf-8"))

    assert config.dataset_root_for("default") == Path("/tmp/legacy-datasets")
    assert saved["config_version"] == 1
    assert "dataset_root" not in saved
    assert saved["dataset_profiles"] == {
        "default": {"dataset_root": "/tmp/legacy-datasets"}
    }
    assert destination.stat().st_mode & 0o777 == 0o600
    assert config_payload(load_config(destination)) == saved


def test_dashboard_settings_persist_pc_values_without_exposing_hf_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HF_TOKEN", "hf_secret_must_not_leave_pc_admin_boundary")
    config = load_config(environment={"HOME": str(tmp_path)})

    updated = apply_dashboard_settings(
        config,
        {
            "native_control_advertised_host": "192.168.50.10",
            "default_dataset_root": "/tmp/telephone-lab",
        },
    )
    public = dashboard_settings(updated)

    assert updated.native_control_advertised_host == "192.168.50.10"
    assert updated.dataset_root_for("default") == Path("/tmp/telephone-lab")
    assert public["huggingface"] == {
        "credential_configured": True,
        "source": "HF_TOKEN environment",
    }
    assert "hf_secret_must_not_leave_pc_admin_boundary" not in json.dumps(public)


@pytest.mark.parametrize(
    "payload, expected",
    [
        ({"dashboard": {"host": "0.0.0.0"}}, "localhost"),
        ({"dashboard": {"host": "::1"}}, "localhost"),
        ({"dashboard": {"port": 70000}}, "0 to 65535"),
        ({"udp": {"bind_host": "public.example.com"}}, "udp.bind_host"),
        ({"udp": {"packet_timeout_s": 0}}, "positive number"),
        ({"teleop": {"control_rate_hz": False}}, "positive number"),
        ({"native_control": {"bind_host": "::"}}, "native_control.bind_host"),
        ({"native_control": {"advertised_host": "0.0.0.0"}}, "advertised_host"),
        ({"native_control": {"advertised_host": "https://pc"}}, "host, not a URL"),
        ({"native_control": {"extra": True}}, "Unknown native_control fields"),
        ({"config_version": 2}, "Unsupported config_version"),
        (
            {"config_version": 1, "dataset_root": "/tmp/old"},
            "uses dataset_profiles",
        ),
        ({"dataset_profiles": {"bad id": {"dataset_root": "/tmp"}}}, "profile IDs"),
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
