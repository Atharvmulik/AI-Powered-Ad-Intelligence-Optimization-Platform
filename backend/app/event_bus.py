from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Dict, Set

logger = logging.getLogger(__name__)

AIINSIGHT_PREDICTION_CHANNEL = "aiinsight:predictions"


def _shared_redis_client():
    """
    Return the single shared Redis client from app/db/session.py, or None when
    Redis is switched off (REDIS_ENABLED is not true) or cannot be imported.
    The bus no longer builds a Redis client of its own.
    """
    try:
        from app.core.config import settings  # noqa: PLC0415
        if not settings.redis_enabled:
            return None
        from app.db.session import redis_client  # noqa: PLC0415
        return redis_client
    except Exception as exc:  # pragma: no cover - depends on runtime config
        logger.warning("Redis unavailable for AI Insight event bus: %s", exc)
        return None


class AIInsightPredictionBus:
    """Shared bus for AI Insight prediction events.

    Uses Redis Pub/Sub when REDIS_ENABLED=true (through the shared client).
    When Redis is unavailable or unreachable, it falls back to an in-process
    asyncio queue bus so the same-process synthetic writer and WebSocket server
    can still exchange events.
    """

    def __init__(self, redis_client=None) -> None:
        # An explicit client can be injected (useful for tests); otherwise reuse
        # the shared one.
        self._redis_client = redis_client if redis_client is not None else _shared_redis_client()

        self._local_queues: Set[asyncio.Queue[str]] = set()
        self._local_tasks: Dict[asyncio.Queue[str], asyncio.Task[None]] = {}

    def subscribe(self) -> asyncio.Queue[str]:
        queue: asyncio.Queue[str] = asyncio.Queue()
        self._local_queues.add(queue)

        if self._redis_client is not None:
            task = asyncio.create_task(self._redis_listener(queue))
            self._local_tasks[queue] = task

        return queue

    def unsubscribe(self, queue: asyncio.Queue[str]) -> None:
        self._local_queues.discard(queue)
        task = self._local_tasks.pop(queue, None)
        if task and not task.done():
            task.cancel()

    async def publish(self, payload: Dict[str, Any]) -> None:
        encoded = json.dumps(payload, default=str)

        if self._redis_client is not None:
            try:
                await self._redis_client.publish(AIINSIGHT_PREDICTION_CHANNEL, encoded)
                return
            except Exception as exc:  # pragma: no cover - fallback below keeps runtime resilient
                logger.warning("Failed to publish AI Insight event to Redis: %s", exc)

        for queue in list(self._local_queues):
            try:
                await queue.put(encoded)
            except Exception:
                self.unsubscribe(queue)

    async def _redis_listener(self, queue: asyncio.Queue[str]) -> None:
        if self._redis_client is None:
            return

        pubsub = self._redis_client.pubsub()
        try:
            await pubsub.subscribe(AIINSIGHT_PREDICTION_CHANNEL)
            while True:
                try:
                    message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.5)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # pragma: no cover - defensive handling
                    logger.warning("Redis AI Insight subscriber error: %s", exc)
                    await asyncio.sleep(0.5)
                    continue

                if message is not None:
                    data = message.get("data")
                    if isinstance(data, bytes):
                        data = data.decode("utf-8")
                    if isinstance(data, str) and data:
                        await queue.put(data)
        finally:
            try:
                await pubsub.close()
            except Exception:  # pragma: no cover
                pass
            self.unsubscribe(queue)


aiinsight_event_bus = AIInsightPredictionBus()