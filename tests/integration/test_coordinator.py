from __future__ import annotations

import json
from pathlib import Path
from urllib.request import Request, urlopen

from telephone.config import RuntimeConfig, RuntimePaths, load_config
from telephone.coordinator import Coordinator, CoordinatorState


def test_coordinator_starts_reports_status_and_stops(tmp_path: Path) -> None:
    config = RuntimeConfig(
        paths=RuntimePaths(
            config_dir=tmp_path,
            data_dir=tmp_path,
            cache_dir=tmp_path,
            log_dir=tmp_path,
            dataset_root=tmp_path,
        ),
        dashboard_port=0,
        native_control_bind_host="127.0.0.1",
        native_control_advertised_host="127.0.0.1",
    )
    coordinator = Coordinator(config)

    coordinator.start()
    coordinator.start()
    assert coordinator.state is CoordinatorState.READY
    with urlopen(coordinator.dashboard.url + "api/status", timeout=2) as response:  # noqa: S310
        payload = json.load(response)

    assert payload["state"] == "READY"
    assert payload["session"] == {"state": "IDLE", "id": None}
    assert payload["capabilities"]["pairing"] is True
    assert payload["capabilities"]["teleoperation"] is True
    assert payload["capabilities"]["recording"] is True
    assert payload["capabilities"]["native_control"] is True
    assert payload["native_control"]["running"] is True
    assert coordinator.native_pairing_uri().startswith("telephone://pair?")

    coordinator.sessions.begin("session-before-shutdown")
    coordinator.sessions.mark_running("session-before-shutdown")
    coordinator.stop()
    coordinator.stop()
    assert coordinator.state is CoordinatorState.STOPPED

    coordinator.start()
    assert coordinator.status()["session"] == {"state": "IDLE", "id": None}
    coordinator.stop()


def test_coordinator_dashboard_persists_restart_required_pc_settings(tmp_path: Path) -> None:
    config = RuntimeConfig(
        paths=RuntimePaths(
            config_dir=tmp_path / "config",
            data_dir=tmp_path / "data",
            cache_dir=tmp_path / "cache",
            log_dir=tmp_path / "data" / "logs",
            dataset_root=tmp_path / "data" / "datasets",
        ),
        dashboard_port=0,
        native_control_bind_host="127.0.0.1",
        native_control_advertised_host="127.0.0.1",
    )
    coordinator = Coordinator(config)
    coordinator.start()
    try:
        token = coordinator.dashboard._admin_token
        assert isinstance(token, str)
        request = Request(
            coordinator.dashboard.url + "api/settings",
            data=json.dumps(
                {
                    "native_control_advertised_host": "192.168.1.50",
                    "default_dataset_root": str(tmp_path / "recordings"),
                }
            ).encode("utf-8"),
            method="PUT",
            headers={
                "Content-Type": "application/json",
                "X-Telephone-CSRF": token,
            },
        )
        with urlopen(request, timeout=2) as response:  # noqa: S310
            saved = json.load(response)
        assert saved["restart_required"] is True
    finally:
        coordinator.stop()

    source = config.paths.config_dir / "config.json"
    persisted = load_config(source)
    assert source.stat().st_mode & 0o777 == 0o600
    assert persisted.native_control_advertised_host == "192.168.1.50"
    assert persisted.dataset_root_for("default") == tmp_path / "recordings"
