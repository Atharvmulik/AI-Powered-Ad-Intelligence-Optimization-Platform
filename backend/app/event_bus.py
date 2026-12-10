from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Dict

logger = logging.getLogger(__name__)
AIINSIGHT_PREDICTION_CHANNEL = "aiinsight:predictions"
REALTIME_UPDATES_CHANNEL = "adai:realtime:updates"


def _shared_redis_client():
    try:
        from app.core.config import settings
        if not settings.redis_enabled:
            return None
        from app.db.session import redis_client
        return redis_client
    except Exception as exc:  # pragma: no cover - runtime configuration
        logger.warning("Redis unavailable for event bus: %s", exc)
        return None


class AIInsightPredictionBus:
    """Channel-aware Redis Pub/Sub bus, retaining the original AI Insight API.

    Pub/Sub is transient notification delivery, never durable event storage.
    Each subscriber owns a queue so multiple WebSocket clients all receive
    the same publication. Redis reconnect failures do not crash WebSockets.
    """

    def __init__(self, redis_client=None) -> None:
        self._redis_client = redis_client if redis_client is not None else _shared_redis_client()
        self._local_queues: Dict[asyncio.Queue[str], str] = {}
        self._local_tasks: Dict[asyncio.Queue[str], asyncio.Task[None]] = {}

    def subscribe(self, channel: str = AIINSIGHT_PREDICTION_CHANNEL) -> asyncio.Queue[str]:
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=1000)
        self._local_queues[queue] = channel
        if self._redis_client is not None:
            self._local_tasks[queue] = asyncio.create_task(
                self._redis_listener(queue, channel),
                name=f"redis-pubsub-{channel}",
            )
        return queue

    def unsubscribe(self, queue: asyncio.Queue[str]) -> None:
        self._local_queues.pop(queue, None)
        task = self._local_tasks.pop(queue, None)
        if task and not task.done():
            task.cancel()

    async def publish(
        self,
        payload: Dict[str, Any],
        channel: str = AIINSIGHT_PREDICTION_CHANNEL,
        require_redis: bool = False,
    ) -> int:
        encoded = json.dumps(payload, default=str)
        if self._redis_client is not None:
            try:
                return int(await self._redis_client.publish(channel, encoded))
            except Exception as exc:
                logger.warning("Redis Pub/Sub publish failed on %s: %s", channel, exc)
                if require_redis:
                    raise
        elif require_redis:
            raise RuntimeError("Redis is required for cross-process event delivery but is unavailable")

        # Backwards-compatible local fallback for AI Insight same-process flows.
        # It is not considered durable or cross-process delivery.
        for queue, subscribed_channel in list(self._local_queues.items()):
            if subscribed_channel == channel:
                try:
                    if queue.full():
                        queue.get_nowait()  # drop oldest notification; Kafka remains durable
                    queue.put_nowait(encoded)
                except Exception:
                    self.unsubscribe(queue)
        return 0

    async def _redis_listener(self, queue: asyncio.Queue[str], channel: str) -> None:
        if self._redis_client is None:
            return
        while queue in self._local_queues:
            pubsub = self._redis_client.pubsub()
            try:
                await pubsub.subscribe(channel)
                while queue in self._local_queues:
                    message = await pubsub.get_message(
                        ignore_subscribe_messages=True,
                        timeout=0.5,
                    )
                    if message is None:
                        continue
                    data = message.get("data")
                    if isinstance(data, bytes):
                        data = data.decode("utf-8", errors="replace")
                    if isinstance(data, str) and data:
                        if queue.full():
                            try:
                                queue.get_nowait()
                            except asyncio.QueueEmpty:
                                pass
                        try:
                            queue.put_nowait(data)
                        except asyncio.QueueFull:
                            pass
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Redis subscriber for %s disconnected: %s", channel, exc)
                await asyncio.sleep(1.0)
            finally:
                try:
                    await pubsub.aclose()
                except Exception:
                    try:
                        await pubsub.close()
                    except Exception:
                        pass


aiinsight_event_bus = AIInsightPredictionBus()
