"""Asynchronous Kafka producer for AdAI."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time

from datetime import date, datetime
from enum import Enum
from typing import Any
from uuid import UUID

from aiokafka import AIOKafkaProducer
from aiokafka.errors import KafkaError

from app.core.config import settings
from app.schemas.kafka_events import AdRawEvent
from app.core.metrics import KAFKA_PRODUCER_MESSAGES_TOTAL


logger = logging.getLogger(__name__)

# Errors that mean "Kafka is unreachable / slow" (as opposed to a bad event).
_KAFKA_ERRORS = (KafkaError, asyncio.TimeoutError, OSError)


def _clean(value: Any) -> Any:
    """NumPy -> plain Python, and NaN/Infinity -> None (they are not valid JSON)."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    tolist = getattr(value, "tolist", None)  # NumPy scalars and arrays
    if callable(tolist) and not isinstance(value, (str, bytes)):
        try:
            return _clean(tolist())
        except Exception:
            return value
    return value


def json_serializer(value: dict[str, Any]) -> bytes:
    """Serialize an event dictionary into JSON bytes."""

    def json_default(obj: Any) -> Any:
        if isinstance(obj, (datetime, date)):
            return obj.isoformat()

        if isinstance(obj, UUID):
            return str(obj)

        if isinstance(obj, Enum):
            return obj.value

        # Support NumPy scalar values from ML inference
        if hasattr(obj, "item"):
            return obj.item()

        return str(obj)

    return json.dumps(
        _clean(value),
        default=json_default,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


class AdAIKafkaProducer:

    def __init__(self):
        self._producer: AIOKafkaProducer | None = None
        self._down_until = 0.0
        self.stats = {"queued": 0, "delivered": 0, "failed": 0}

    @property
    def started(self) -> bool:
        return self._producer is not None

    @property
    def available(self) -> bool:
        """True when started AND the circuit breaker is closed."""
        return self._producer is not None and time.monotonic() >= self._down_until

    def _trip(self, operation: str, exc: BaseException) -> None:
        """Open the circuit breaker (log once per cooldown, not once per event)."""
        now = time.monotonic()
        if now >= self._down_until:
            logger.warning(
                "Kafka %s failed (%s: %s). Pausing publishing for %.0fs.",
                operation, type(exc).__name__, exc,
                settings.kafka_failure_cooldown_seconds,
            )
        self._down_until = now + settings.kafka_failure_cooldown_seconds

    async def start(self):
        if not settings.kafka_enabled:
            logger.info("Kafka producer is disabled.")
            return

        if self._producer is not None:
            return

        producer = AIOKafkaProducer(
            bootstrap_servers=settings.kafka_bootstrap_servers,
            client_id=settings.kafka_client_id,

            value_serializer=json_serializer,
            key_serializer=lambda key: key.encode("utf-8"),

            # Reliable delivery settings
            enable_idempotence=True,
            acks="all",

            retry_backoff_ms=300,
            request_timeout_ms=settings.kafka_request_timeout_ms,

            # Batching and compression
            linger_ms=settings.kafka_linger_ms,
            max_batch_size=settings.kafka_max_batch_size,
            compression_type="gzip",
        )

        try:
            await asyncio.wait_for(
                producer.start(), timeout=settings.kafka_start_timeout_seconds
            )
        except Exception:
            try:
                await asyncio.wait_for(producer.stop(), timeout=2)
            except Exception:
                pass
            raise

        self._producer = producer

        logger.info(
            "Kafka producer started. Broker=%s Topic=%s",
            settings.kafka_bootstrap_servers,
            settings.kafka_raw_events_topic,
        )

    async def stop(self):
        producer = self._producer
        self._producer = None

        if producer is not None:
            try:
                await asyncio.wait_for(producer.flush(), timeout=10)
            except Exception as exc:
                logger.warning(
                    "Kafka flush on shutdown failed: %s: %s", type(exc).__name__, exc
                )
            await producer.stop()
            logger.info("Kafka producer stopped. stats=%s", self.stats)

    def _on_delivery(self, future) -> None:
        """asyncio calls this when the broker confirms (or rejects) a queued message."""
        if future.cancelled():
            return
        exc = future.exception()
        if exc is None:
            self.stats["delivered"] += 1
            KAFKA_PRODUCER_MESSAGES_TOTAL.labels(outcome="delivered").inc()
        else:
            self.stats["failed"] += 1
            KAFKA_PRODUCER_MESSAGES_TOTAL.labels(outcome="failed").inc()
            self._trip("delivery", exc)

    async def flush(self) -> None:
        if self._producer is not None:
            await asyncio.wait_for(
                self._producer.flush(), timeout=settings.kafka_send_timeout_seconds * 4
            )

    async def publish_raw_event_with_retry(
        self, event: Any, deadline: float
    ) -> dict[str, Any]:
        """
        Publish WITHOUT losing the event. While Kafka is unavailable, wait and retry
        the SAME event until ``deadline`` (a time.monotonic() value).
        Bad events (validation / serialisation errors) are raised immediately.
        """
        delay = 1.0
        while True:
            if self.available:
                try:
                    return await self.publish_raw_event(event, wait=False)
                except _KAFKA_ERRORS:
                    pass  # already counted; the breaker is open, so wait below
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    "Kafka stayed unavailable until the run deadline; event not published."
                )
            await asyncio.sleep(delay)
            delay = min(delay * 2, 10.0)

    async def publish_raw_event(self, event: Any, wait: bool = True) -> dict[str, Any]:

        if not settings.kafka_enabled:
            return {
                "status": "disabled",
                "event_id": getattr(event, "event_id", None),
            }

        if self._producer is None:
            raise RuntimeError(
                "Kafka producer has not been started."
            )

        # Convert the existing SyntheticEvent to our Kafka envelope
        kafka_event = AdRawEvent.from_synthetic_event(event)

        event_data = kafka_event.model_dump(mode="json")

        # event_id is the Kafka message key
        if not wait:
            # Fast path used by the runner: queue the message and return at once.
            # Delivery is confirmed later by _on_delivery (see self.stats).
            try:
                future = await asyncio.wait_for(
                    self._producer.send(
                        settings.kafka_raw_events_topic,
                        event_data,
                        key=event_data["event_id"],
                    ),
                    timeout=settings.kafka_send_timeout_seconds,
                )
            except _KAFKA_ERRORS as exc:
                self.stats["failed"] += 1
                KAFKA_PRODUCER_MESSAGES_TOTAL.labels(outcome="failed").inc()
                self._trip("send", exc)
                raise
            self.stats["queued"] += 1
            KAFKA_PRODUCER_MESSAGES_TOTAL.labels(outcome="queued").inc()
            future.add_done_callback(self._on_delivery)
            return {"status": "queued", "event_id": event_data["event_id"]}

        # event_id is the Kafka message key
        try:
            metadata = await self._producer.send_and_wait(
                settings.kafka_raw_events_topic,
                event_data,
                key=event_data["event_id"],
            )
        except _KAFKA_ERRORS as exc:
            self.stats["failed"] += 1
            KAFKA_PRODUCER_MESSAGES_TOTAL.labels(outcome="failed").inc()
            self._trip("send", exc)
            raise
        self.stats["delivered"] += 1
        KAFKA_PRODUCER_MESSAGES_TOTAL.labels(outcome="delivered").inc()

        logger.info(
            "Kafka event published: event_id=%s topic=%s partition=%s offset=%s",
            event_data["event_id"],
            metadata.topic,
            metadata.partition,
            metadata.offset,
        )

        return {
            "status": "published",
            "event_id": event_data["event_id"],
            "topic": metadata.topic,
            "partition": metadata.partition,
            "offset": metadata.offset,
        }


# Shared producer instance
kafka_event_producer = AdAIKafkaProducer()