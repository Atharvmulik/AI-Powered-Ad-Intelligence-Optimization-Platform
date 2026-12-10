"""Dashboard WebSocket backed by Redis Pub/Sub (no per-client DB polling).

Endpoint remains WS /ws/dashboard/live. Each connected client receives one
initial Neon-backed snapshot, one Redis projection snapshot, then live Kafka
prediction updates forwarded through the existing Redis event bus.
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Dict

from fastapi import WebSocket, WebSocketDisconnect

from app.db.session import AsyncSessionLocal
from app.core.metrics import WEBSOCKET_CONNECTIONS
from app.event_bus import REALTIME_UPDATES_CHANNEL, aiinsight_event_bus
from app.schemas.dashboard import DashboardLiveUpdate
from app.services.dashboard_service import DashboardService
from app.services.realtime_updates_service import realtime_updates_service

logger = logging.getLogger(__name__)


class DashboardConnectionManager:
    def __init__(self) -> None:
        self._connections: Dict[str, WebSocket] = {}
        self._event_tasks: Dict[str, asyncio.Task] = {}
        self._queues: Dict[str, asyncio.Queue[str]] = {}

    async def connect(self, websocket: WebSocket) -> str:
        await websocket.accept()
        client_id = str(id(websocket))
        self._connections[client_id] = websocket
        WEBSOCKET_CONNECTIONS.labels(endpoint="dashboard").inc()
        logger.info("Dashboard WS connected: %s (clients=%d)", client_id, len(self._connections))
        return client_id

    def disconnect(self, client_id: str) -> None:
        was_connected = self._connections.pop(client_id, None) is not None
        if was_connected:
            WEBSOCKET_CONNECTIONS.labels(endpoint="dashboard").dec()
        queue = self._queues.pop(client_id, None)
        if queue is not None:
            aiinsight_event_bus.unsubscribe(queue)
        task = self._event_tasks.pop(client_id, None)
        if task is not None and not task.done():
            task.cancel()
        logger.info("Dashboard WS disconnected: %s (clients=%d)", client_id, len(self._connections))

    async def send_json(self, client_id: str, payload: dict) -> bool:
        websocket = self._connections.get(client_id)
        if websocket is None:
            return False
        try:
            await websocket.send_text(json.dumps(payload, default=str))
            return True
        except Exception as exc:
            logger.info("Dashboard WS send failed for %s: %s", client_id, exc)
            self.disconnect(client_id)
            return False

    def start_event_listener(self, client_id: str) -> None:
        if client_id in self._event_tasks:
            return
        queue = aiinsight_event_bus.subscribe(REALTIME_UPDATES_CHANNEL)
        self._queues[client_id] = queue
        self._event_tasks[client_id] = asyncio.create_task(
            self._event_loop(client_id, queue),
            name=f"dashboard-redis-events-{client_id}",
        )

    async def _event_loop(self, client_id: str, queue: asyncio.Queue[str]) -> None:
        while client_id in self._connections:
            try:
                encoded = await asyncio.wait_for(queue.get(), timeout=1.0)
                payload = json.loads(encoded)
                if isinstance(payload, dict) and not await self.send_json(client_id, payload):
                    break
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Dashboard Redis event forwarding failed for %s", client_id)
                await asyncio.sleep(0.25)


manager = DashboardConnectionManager()


async def _fetch_live_snapshot() -> DashboardLiveUpdate:
    async with AsyncSessionLocal() as session:
        return await DashboardService(db=session).get_live_snapshot()


async def dashboard_live_ws(websocket: WebSocket) -> None:
    client_id = await manager.connect(websocket)
    manager.start_event_listener(client_id)
    try:
        # Initial historical/aggregate snapshot: one DB read per connection,
        # not a repeating query per client every few seconds.
        try:
            initial = await _fetch_live_snapshot()
            await manager.send_json(client_id, initial.model_dump(mode="json"))
        except Exception:
            logger.exception("Could not load initial dashboard snapshot")

        # Redis snapshot is optional and ephemeral; a Redis outage must not
        # prevent the dashboard WebSocket from staying connected.
        try:
            projection = await realtime_updates_service.get_snapshot()
            await manager.send_json(client_id, {
                "type": "realtime_snapshot",
                "metrics": {k: v for k, v in projection.items() if k != "recent_events"},
                "recent_events": projection.get("recent_events", []),
                "source": projection.get("source"),
            })
        except Exception as exc:
            logger.warning("Redis real-time snapshot unavailable: %s", exc)
            await manager.send_json(client_id, {
                "type": "realtime_status",
                "status": "degraded",
                "message": "Live counters are temporarily unavailable; historical dashboard data remains available.",
            })

        while True:
            # Read-only socket. Receiving is required to detect client closure.
            await websocket.receive_text()
    except WebSocketDisconnect:
        logger.debug("Dashboard WebSocket client %s disconnected", client_id)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.info("Dashboard WebSocket client %s ended: %s", client_id, exc)
    finally:
        manager.disconnect(client_id)
