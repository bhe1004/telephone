from __future__ import annotations

import json
from urllib.request import urlopen

from telephone.dashboard import DashboardServer


def _read(url: str) -> tuple[int, str, str]:
    with urlopen(url, timeout=2) as response:  # noqa: S310 - local integration server
        return response.status, response.headers["Content-Type"], response.read().decode("utf-8")


def test_dashboard_serves_health_status_and_packaged_page() -> None:
    status = {"state": "READY", "session": {"state": "IDLE", "id": None}}
    dashboard = DashboardServer("127.0.0.1", 0, lambda: status)

    try:
        dashboard.start()
        dashboard.start()
        assert dashboard.running

        health = _read(dashboard.url + "healthz")
        api = _read(dashboard.url + "api/status")
        page = _read(dashboard.url)

        assert health == (200, "text/plain; charset=utf-8", "ok\n")
        assert api[0] == 200
        assert json.loads(api[2]) == status
        assert page[0] == 200
        assert "Telephone" in page[2]
    finally:
        dashboard.stop()
        dashboard.stop()

    assert not dashboard.running
