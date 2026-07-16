from __future__ import annotations

import json
from pathlib import Path
from urllib.request import urlopen

from telephone.config import RuntimeConfig, RuntimePaths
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

    coordinator.sessions.begin("session-before-shutdown")
    coordinator.sessions.mark_running("session-before-shutdown")
    coordinator.stop()
    coordinator.stop()
    assert coordinator.state is CoordinatorState.STOPPED

    coordinator.start()
    assert coordinator.status()["session"] == {"state": "IDLE", "id": None}
    coordinator.stop()
