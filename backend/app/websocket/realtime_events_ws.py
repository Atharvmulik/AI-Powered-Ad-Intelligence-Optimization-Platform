# app/websocket/realtime_events_ws.py
"""
app/websocket/realtime_events_ws.py

WebSocket module for the Real-Time Events live feed.

Endpoint : WS /ws/realtime-events

Pushes two kinds of frames to connected clients:
  * "event"        — a single CLICK / FRAUD BLOCKED / PRED MODEL_HIT / SHAP
                      EXPLAIN line, broadcast the instant EventSimulatorService
                      generates it.
  * "metrics_tick"  — a lightweight snapshot of the rolling counters, pushed
                      to every client individually every 2 seconds via each
                      client's own push loop (mirrors dashboard_ws.py's
                      per-client push loop, but reads from the simulator's
                      in-memory state instead of hitting the DB).

On connect, a raw RealtimeEventsLiveSnapshot dict is sent immediately (no
extra "type" envelope) so the console pane and stat cards don't render
blank while waiting for the first simulated event — this mirrors
dashboard_ws.py's `send_json(client_id, initial.model_dump())` exactly.

Architecture notes
------------------
* ConnectionManager is a singleton attached to the FastAPI lifespan, exactly
  as in dashboard_ws.py / audience_ws.py / system_health_ws.py.
* Each WebSocket connection runs its own async push loop via
  asyncio.create_task (start_push_loop / _push_loop), used here for the
  per-client metrics_tick cadence.
* Event broadcasting (CLICK / FRAUD / PRED / SHAP) is driven externally by
  EventSimulatorService calling manager.broadcast() — see
  app/services/event_simulator_service.py. This module only owns connection
  bookkeeping and fan-out, never event generation.
* Kafka-ready: once the real Kafka consumer group replaces
  EventSimulatorService, it will call this exact same manager.broadcast()
  — no change required here.
* All exceptions inside a push loop are caught so one bad client cannot
  crash the manager.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Dict, Set

from fastapi import WebSocket, WebSocketDisconnect

from app.db.session import AsyncSessionLocal
from app.schemas.realtime_events import MetricsTickStreamMessage
from app.services.realtime_events_service import RealtimeEventsService

logger = logging.getLogger(__name__)

# Per-client metrics_tick push interval in seconds
_PUSH_INTERVAL: float = 2.0


# ---------------------------------------------------------------------------
# ConnectionManager
# ---------------------------------------------------------------------------

class ConnectionManager:
    """
    Manages all active WebSocket connections for the Real-Time Events feed.

    Each connect() call returns a unique client_id.  The manager maintains
    a registry of {client_id -> WebSocket} and exposes broadcast / unicast
    helpers.  Disconnected sockets are removed automatically.

    This class is safe to use as a module-level singleton because all
    mutation happens on the event-loop thread via awaitable methods.
    """

    def __init__(self) -> None:
        self._connections: Dict[str, WebSocket] = {}
        self._tasks: Dict[str, asyncio.Task] = {}  # type: ignore[type-arg]

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def connect(self, websocket: WebSocket) -> str:
        """
        Accept a new WebSocket connection and register it.

        Parameters
        ----------
        websocket : WebSocket

        Returns
        -------
        str
            Unique client identifier derived from the connection object.
        """
        await websocket.accept()
        client_id = str(id(websocket))
        self._connections[client_id] = websocket
        logger.info("WS client connected: %s (total=%d)", client_id, len(self._connections))
        return client_id

    def disconnect(self, client_id: str) -> None:
        """
        Remove a client from the registry and cancel its push task.

        Parameters
        ----------
        client_id : str
        """
        self._connections.pop(client_id, None)

        task = self._tasks.pop(client_id, None)
        if task and not task.done():
            task.cancel()

        logger.info("WS client disconnected: %s (total=%d)", client_id, len(self._connections))

    # ------------------------------------------------------------------
    # Sending helpers
    # ------------------------------------------------------------------

    async def send_json(self, client_id: str, payload: dict) -> bool:
        """
        Send a JSON payload to a single client.

        Returns
        -------
        bool
            False if the send failed (connection dropped).
        """
        websocket = self._connections.get(client_id)
        if websocket is None:
            return False
        try:
            await websocket.send_text(json.dumps(payload, default=str))
            return True
        except Exception as exc:
            logger.warning("WS send failed for client %s: %s", client_id, exc)
            self.disconnect(client_id)
            return False

    async def broadcast(self, payload: dict) -> None:
        """
        Broadcast a JSON payload to all connected clients.

        Disconnected clients are pruned during the broadcast.
        """
        dead: Set[str] = set()
        for client_id, websocket in list(self._connections.items()):
            try:
                await websocket.send_text(json.dumps(payload, default=str))
            except Exception as exc:
                logger.warning("WS broadcast failed for client %s: %s", client_id, exc)
                dead.add(client_id)

        for client_id in dead:
            self.disconnect(client_id)

    # ------------------------------------------------------------------
    # Push loop management
    # ------------------------------------------------------------------

    def start_push_loop(self, client_id: str) -> None:
        """
        Spawn an async push task for a single client.

        The task pushes a fresh metrics_tick every _PUSH_INTERVAL seconds
        until the client disconnects or the task is cancelled.
        """
        task = asyncio.create_task(
            self._push_loop(client_id),
            name=f"realtime-events-push-{client_id}",
        )
        self._tasks[client_id] = task

    async def _push_loop(self, client_id: str) -> None:
        """
        Internal coroutine: repeatedly fetch the simulator's in-memory
        metrics snapshot and push it as a metrics_tick frame.

        Reads from EventSimulatorService's in-memory counters (not the DB)
        so this loop stays cheap even with many connected clients.
        """
        while client_id in self._connections:
            try:
                tick_message = _build_metrics_tick_message()
                success = await self.send_json(client_id, tick_message)
                if not success:
                    break  # client gone; task will be cancelled by disconnect()
            except asyncio.CancelledError:
                logger.debug("Push loop cancelled for client %s", client_id)
                break
            except Exception as exc:
                logger.exception("Push loop error for client %s: %s", client_id, exc)
                # Don't crash — wait and retry on next tick
            await asyncio.sleep(_PUSH_INTERVAL)


# Module-level singleton — import this in route handlers, the event
# simulator, and lifespan hooks.
manager = ConnectionManager()


# ---------------------------------------------------------------------------
# Simulator accessor  (lazy import mirrors the _models() pattern used
# throughout the service layer, avoiding a circular import at module load
# time between realtime_events_ws.py and event_simulator_service.py).
# ---------------------------------------------------------------------------

def _get_simulator():
    """Return the EventSimulatorService singleton at call time."""
    from app.services.event_simulator_service import simulator  # noqa: PLC0415
    return simulator


def _build_metrics_tick_message() -> dict:
    """
    Build a metrics_tick WS envelope from the simulator's current
    in-memory rolling counters.
    """
    tick_payload = _get_simulator().get_metrics_tick_payload()
    message = MetricsTickStreamMessage(data=tick_payload)
    return message.model_dump(mode="json")


# ---------------------------------------------------------------------------
# Snapshot helper  (initial payload on connect)
# ---------------------------------------------------------------------------

async def _fetch_live_snapshot() -> dict:
    """
    Open a fresh DB session, build a live snapshot, and close the session.

    Sent once immediately after connect so the console pane and stat cards
    don't render blank while waiting for the first simulated event.
    """
    async with AsyncSessionLocal() as session:
        service = RealtimeEventsService(db=session)
        snapshot = await service.get_live_snapshot()
        return snapshot.model_dump(mode="json")


# ---------------------------------------------------------------------------
# WebSocket endpoint handler
# ---------------------------------------------------------------------------

async def realtime_events_live_ws(websocket: WebSocket) -> None:
    """
    WebSocket endpoint handler for WS /ws/realtime-events.

    Connect → send initial snapshot → start per-client metrics_tick push
    loop → wait for disconnect / error → cleanup.

    Event broadcasting (CLICK / FRAUD / PRED / SHAP) is pushed to this same
    connection by EventSimulatorService calling manager.broadcast() from its
    own background task — it is not driven from within this handler.

    Usage in main.py
    -----------------
    from app.websocket.realtime_events_ws import realtime_events_live_ws
    app.add_api_websocket_route("/ws/realtime-events", realtime_events_live_ws)
    """
    client_id = await manager.connect(websocket)

    # Send an immediate snapshot so the UI doesn't show a blank state —
    # sent raw (no "type" wrapper), matching dashboard_ws.py's convention.
    try:
        initial = await _fetch_live_snapshot()
        await manager.send_json(client_id, initial)
    except Exception as exc:
        logger.exception("Failed to send initial WS payload to %s: %s", client_id, exc)

    # Start per-client metrics_tick push loop
    manager.start_push_loop(client_id)

    try:
        # Keep the connection open; the feed is read-only from the client's
        # perspective, so we just wait for disconnect.
        while True:
            data = await websocket.receive_text()
            # Future: parse client commands (e.g. filter by event_type)
            logger.debug("WS message from %s: %s", client_id, data)
    except WebSocketDisconnect as exc:
        logger.info(
            "WS client %s disconnected cleanly (code=%s reason=%s)",
            client_id,
            exc.code,
            exc.reason,
        )
    except Exception as exc:
        logger.warning("WS client %s dropped unexpectedly: %s", client_id, exc)
    finally:
        manager.disconnect(client_id)