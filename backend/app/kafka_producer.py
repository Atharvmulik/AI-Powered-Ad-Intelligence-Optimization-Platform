"""Asynchronous Kafka producer for AdAI."""

from __future__ import annotations

import json
import logging

from datetime import date, datetime
from enum import Enum
from typing import Any
from uuid import UUID

from aiokafka import AIOKafkaProducer

from app.core.config import settings
from app.schemas.kafka_events import AdRawEvent


logger = logging.getLogger(__name__)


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
        value,
        default=json_default,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


class AdAIKafkaProducer:

    def __init__(self):
        self._producer: AIOKafkaProducer | None = None

    @property
    def started(self) -> bool:
        return self._producer is not None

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

        await producer.start()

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
            await producer.stop()
            logger.info("Kafka producer stopped.")

    async def publish_raw_event(self, event: Any) -> dict[str, Any]:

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
        metadata = await self._producer.send_and_wait(
            settings.kafka_raw_events_topic,
            event_data,
            key=event_data["event_id"],
        )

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