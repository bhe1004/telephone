from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path

from aiohttp import WSMsgType, web


class TeleopWebServer:
    def __init__(self, state, config):
        self.state = state
        self.config = config
        self._loop: asyncio.AbstractEventLoop | None = None
        self._runner: web.AppRunner | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._startup_error: BaseException | None = None

    @property
    def url(self) -> str:
        return f"http://{self.config.host}:{self.config.port}/"

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="teleop-websocket", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout=3.0):
            raise RuntimeError("Timed out while starting teleop WebSocket server.")
        if self._startup_error is not None:
            raise RuntimeError("Failed to start teleop WebSocket server.") from self._startup_error

    def stop(self) -> None:
        if self._loop is None:
            return
        self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def _run(self) -> None:
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._start_async())
            self._ready.set()
            self._loop.run_forever()
        except BaseException as exc:
            self._startup_error = exc
            self._ready.set()
        finally:
            if self._runner is not None:
                self._loop.run_until_complete(self._runner.cleanup())
            self._loop.close()

    async def _start_async(self) -> None:
        app = web.Application()
        app.router.add_get("/", self._handle_index)
        app.router.add_get("/ws", self._handle_ws)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, self.config.host, int(self.config.port))
        await site.start()

    async def _handle_index(self, request):
        index_path = Path(self.config.index_path)
        if not index_path.is_absolute():
            index_path = Path(__file__).resolve().parents[1] / index_path
        return web.FileResponse(index_path)

    async def _handle_ws(self, request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        print("iPhone connected")

        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            try:
                packet = json.loads(msg.data)
            except json.JSONDecodeError:
                continue
            if isinstance(packet, dict):
                self.state.ingest_packet(packet)

        print("iPhone disconnected")
        return ws
