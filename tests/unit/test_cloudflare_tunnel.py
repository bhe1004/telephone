from __future__ import annotations

import subprocess

import pytest

import telephone.transports.cloudflare as cloudflare_module
from telephone.errors import NetworkError
from telephone.transports.cloudflare import CloudflareTunnel


class FakeProcess:
    def __init__(self, lines: list[str]) -> None:
        self.stdout = iter(lines)
        self.return_code: int | None = None
        self.terminated = False
        self.killed = False

    def poll(self) -> int | None:
        return self.return_code

    def terminate(self) -> None:
        self.terminated = True
        self.return_code = -15

    def wait(self, timeout: float) -> int:
        del timeout
        if self.return_code is None:
            raise subprocess.TimeoutExpired("cloudflared", 3.0)
        return self.return_code

    def kill(self) -> None:
        self.killed = True
        self.return_code = -9


def test_cloudflare_tunnel_extracts_url_and_stops_process(monkeypatch) -> None:
    process = FakeProcess(
        [
            "starting quick tunnel\n",
            "https://telephone-test.trycloudflare.com is ready\n",
        ]
    )
    monkeypatch.setattr(cloudflare_module.shutil, "which", lambda _: "/usr/bin/cloudflared")
    monkeypatch.setattr(cloudflare_module.subprocess, "Popen", lambda *args, **kwargs: process)

    tunnel = CloudflareTunnel("http://127.0.0.1:12345")
    tunnel.start()
    assert tunnel.wait_for_url(timeout_s=1.0) == "https://telephone-test.trycloudflare.com"
    tunnel.stop()
    assert process.terminated is True
    assert process.killed is False


def test_cloudflare_tunnel_reports_missing_binary_and_missing_url(monkeypatch) -> None:
    monkeypatch.setattr(cloudflare_module.shutil, "which", lambda _: None)
    with pytest.raises(NetworkError, match="required"):
        CloudflareTunnel("http://127.0.0.1:12345").start()

    process = FakeProcess(["network error\n"])
    monkeypatch.setattr(cloudflare_module.shutil, "which", lambda _: "/usr/bin/cloudflared")
    monkeypatch.setattr(cloudflare_module.subprocess, "Popen", lambda *args, **kwargs: process)
    tunnel = CloudflareTunnel("http://127.0.0.1:12345")
    tunnel.start()
    with pytest.raises(NetworkError, match="public URL") as captured:
        tunnel.wait_for_url(timeout_s=1.0)
    assert "network error" in captured.value.hint
