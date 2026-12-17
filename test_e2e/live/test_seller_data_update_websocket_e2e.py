"""E2E: el endpoint WebSocket entrega actualizaciones del vendedor a sus sesiones."""

from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import WebSocketDisconnect

from app.live.hub import hub, publish_seller_data_update
from app.live.routes.events import seller_events


class FakeWebSocket:
    """Simula el ciclo de vida de una conexión para probar la ruta y el hub juntos."""

    def __init__(self) -> None:
        self.events: list[dict] = []
        self.receive_started = asyncio.Event()
        self.release_connection = asyncio.Event()

    async def accept(self) -> None:
        return None

    async def send_json(self, payload: dict) -> None:
        self.events.append(payload)

    async def receive_text(self) -> str:
        self.receive_started.set()
        await self.release_connection.wait()
        raise WebSocketDisconnect(code=1000)


class SellerDataUpdateWebSocketE2ETests(unittest.TestCase):
    def test_section_update_reaches_every_connected_seller_device(self) -> None:
        # La prueba recorre el endpoint, la conexión del hub y la publicación del cambio.
        asyncio.run(self._exercise_websocket_flow())

    async def _exercise_websocket_flow(self) -> None:
        seller_id = "0123456789abcdef01234567"
        websocket = FakeWebSocket()
        orders = SimpleNamespace(count_documents=AsyncMock(return_value=4))
        notifications = SimpleNamespace(count_documents=AsyncMock(return_value=2))

        with (
            patch("app.live.routes.events.seller_id_from_access_token", new=AsyncMock(return_value=seller_id)),
            patch("app.database.get_orders_collection", return_value=orders),
            patch("app.database.get_notifications_collection", return_value=notifications),
        ):
            endpoint_task = asyncio.create_task(seller_events(websocket, token="test-token"))
            try:
                await asyncio.wait_for(websocket.receive_started.wait(), timeout=2)
                await publish_seller_data_update(seller_id, "orders", "mensajeros")
                self.assertEqual(
                    websocket.events,
                    [
                        {
                            "type": "seller_data_update",
                            "resources": [],
                            "pending_order_count": 4,
                            "unread_count": 2,
                        },
                        {
                            "type": "seller_data_update",
                            "resources": ["orders", "mensajeros"],
                            "pending_order_count": 4,
                            "unread_count": 2,
                        },
                    ],
                )
            finally:
                websocket.release_connection.set()
                await asyncio.wait_for(endpoint_task, timeout=2)

        self.assertNotIn(seller_id, hub._sockets)


if __name__ == "__main__":
    unittest.main()
