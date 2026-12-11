from __future__ import annotations

import asyncio
import json
from dataclasses import replace

from telephone.config import load_config
from telephone.conformance import NativeMockClient
from telephone.coordinator import Coordinator


def test_clean_profile_pairs_with_one_coordinator_start_without_app_admin_leaks(
    tmp_path,
    monkeypatch,
) -> None:
    hf_secret = "hf_pc_admin_secret_must_not_reach_app"
    monkeypatch.setenv("HF_TOKEN", hf_secret)
    config = load_config(
        environment={
            "HOME": str(tmp_path),
            "XDG_CONFIG_HOME": str(tmp_path / "config"),
            "XDG_DATA_HOME": str(tmp_path / "data"),
            "XDG_CACHE_HOME": str(tmp_path / "cache"),
        }
    )
    config = replace(
        config,
        dashboard_port=0,
        udp_bind_port=0,
        native_control_bind_port=0,
        native_control_advertised_host="127.0.0.1",
    )
    assert not config.paths.config_dir.exists()
    coordinator = Coordinator(config)
    coordinator.start()
    admin_token = coordinator.dashboard._admin_token
    assert isinstance(admin_token, str)

    async def scenario() -> None:
        client = NativeMockClient(coordinator.native_pairing_uri())
        try:
            accepted = await client.pair()
            catalog = await client.get_catalog()
            assert accepted["type"] == "native_pairing_accepted"
            assert catalog["dataset_profiles"] == ["default"]
            assert client.latest_status is not None
            app_visible = json.dumps(
                {"catalog": catalog, "status": client.latest_status},
                sort_keys=True,
            )
            assert str(tmp_path) not in app_visible
            assert hf_secret not in app_visible
            assert admin_token not in app_visible
            assert "dataset_root" not in app_visible
        finally:
            await client.close()

    try:
        asyncio.run(scenario())
    finally:
        coordinator.stop()

    assert not config.paths.config_dir.exists()
    assert not config.paths.dataset_root.exists()
