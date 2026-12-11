from __future__ import annotations

import json
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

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


def test_dashboard_settings_are_local_csrf_protected_and_never_enter_status() -> None:
    status = {"state": "READY", "pairing": {"state": "OFFERED"}}
    settings = {
        "native_control_advertised_host": None,
        "dataset_profiles": {"default": {"dataset_root": "/tmp/datasets"}},
        "huggingface": {"credential_configured": True, "source": "HF_TOKEN environment"},
        "restart_required": False,
    }
    updates: list[object] = []

    def update(payload: object) -> dict:
        updates.append(payload)
        return {**settings, "restart_required": True}

    dashboard = DashboardServer(
        "127.0.0.1",
        0,
        lambda: status,
        settings_provider=lambda: settings,
        settings_updater=update,
    )
    try:
        dashboard.start()
        admin_token = dashboard._admin_token
        assert isinstance(admin_token, str)
        assert admin_token not in _read(dashboard.url + "api/status")[2]
        assert json.loads(_read(dashboard.url + "api/settings")[2]) == settings

        body = json.dumps(
            {
                "native_control_advertised_host": "192.168.1.20",
                "default_dataset_root": "/tmp/new-datasets",
            }
        ).encode("utf-8")
        missing_csrf = Request(
            dashboard.url + "api/settings",
            data=body,
            method="PUT",
            headers={"Content-Type": "application/json"},
        )
        with pytest.raises(HTTPError) as forbidden:
            urlopen(missing_csrf, timeout=2)  # noqa: S310
        assert forbidden.value.code == 403

        authorized = Request(
            dashboard.url + "api/settings",
            data=body,
            method="PUT",
            headers={
                "Content-Type": "application/json",
                "X-Telephone-CSRF": admin_token,
            },
        )
        with urlopen(authorized, timeout=2) as response:  # noqa: S310
            result = json.load(response)
        assert result["restart_required"] is True
        assert updates == [json.loads(body)]
    finally:
        dashboard.stop()
