from __future__ import annotations

import asyncio

from telephone.conformance import NativeMockUdpPump


class _FakeUdpClient:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    def send(self, **payload) -> None:
        self.sent.append(payload)


def test_50hz_ten_minute_equivalent_keeps_one_pending_state() -> None:
    client = _FakeUdpClient()
    pump = NativeMockUdpPump(client)  # type: ignore[arg-type]

    for tick in range(50 * 60 * 10):
        pump.update(position_m=[tick / 1_000_000.0, 0.0, 0.0])

    metrics = pump.metrics()
    assert metrics.updates_received == 30000
    assert metrics.pending_replacements == 29999
    assert metrics.pending_depth == 1
    assert metrics.max_pending_depth == 1
    assert metrics.datagrams_sent == 0


def test_50hz_sender_flushes_the_latest_state_not_the_old_queue() -> None:
    async def scenario() -> tuple[_FakeUdpClient, NativeMockUdpPump]:
        client = _FakeUdpClient()
        pump = NativeMockUdpPump(client)  # type: ignore[arg-type]
        await pump.start()
        for tick in range(100):
            pump.update(position_m=[tick / 1000.0, 0.0, 0.0])
        await asyncio.sleep(0.03)
        await pump.stop()
        return client, pump

    client, pump = asyncio.run(scenario())

    assert client.sent[0]["event"] == "SESSION_STARTED"
    assert client.sent[-1]["position_m"] == [0.099, 0.0, 0.0]
    assert pump.metrics().max_pending_depth == 1
    assert pump.metrics().pending_replacements == 99
