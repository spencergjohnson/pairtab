# No lease check: anyone who can reach the API can drive VNC.

from __future__ import annotations

import asyncio
import contextlib
import logging

import websockets
from fastapi import APIRouter, WebSocket
from websockets.typing import Subprotocol

from pairtab_api.pool import BrowserPool

_LOG = logging.getLogger(__name__)


def build_router(pool: BrowserPool) -> APIRouter:
    r = APIRouter()

    @r.websocket("/v1/browsers/{browser_id}/vnc/websockify")
    async def vnc_ws_proxy(websocket: WebSocket, browser_id: int) -> None:
        b = pool.get(browser_id)
        if not b:
            await websocket.close(code=1008)
            return
        # noVNC negotiates the "binary" subprotocol.
        subprotos = websocket.headers.get("sec-websocket-protocol", "")
        chosen: str | None = None
        if subprotos:
            chosen = subprotos.split(",")[0].strip()
        await websocket.accept(subprotocol=chosen)

        upstream_url = f"ws://127.0.0.1:{b.vnc_port}/websockify"
        try:
            async with websockets.connect(
                upstream_url,
                subprotocols=[Subprotocol(chosen)] if chosen else None,
                max_size=None,
                ping_interval=None,
            ) as upstream:

                async def client_to_upstream() -> None:
                    with contextlib.suppress(Exception):
                        while True:
                            msg = await websocket.receive_bytes()
                            await upstream.send(msg)

                async def upstream_to_client() -> None:
                    with contextlib.suppress(Exception):
                        async for msg in upstream:
                            if isinstance(msg, bytes):
                                await websocket.send_bytes(msg)
                            else:
                                await websocket.send_text(msg)

                _done, pending = await asyncio.wait(
                    [
                        asyncio.create_task(client_to_upstream()),
                        asyncio.create_task(upstream_to_client()),
                    ],
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for t in pending:
                    t.cancel()
        except Exception as e:  # noqa: BLE001
            _LOG.warning("VNC ws proxy error for browser %d: %s", browser_id, e)
        finally:
            with contextlib.suppress(Exception):
                await websocket.close()

    return r
